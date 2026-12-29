//! Accumulate evidence of queue replenishment on a persistent strong side.
//! Require the price to be moving that way too, but wait for opposing
//! evidence before unwinding a successful trade.
use bot_api::{Action, Bot, Level, Observation, Qty, Rules, Side, Start, Tick};

struct Turn {
    queues: Option<(Level, Level)>,
    held: Qty,
    seen: Tick,
    evidence: f64,
    previous: f64,
    trend: f64,
    target: Qty,
    rearm: Tick,
    next: Tick,
}

struct Replenishment {
    stocks: Vec<Turn>,
    rules: Rules,
    threshold: f64,
    memory: f64,
    pause: Tick,
    interval: Tick,
}

pub(super) fn build(start: &Start) -> Box<dyn Bot> {
    let stocks = start
        .rules
        .stocks
        .iter()
        .zip(&start.shares)
        .map(|(stock, &held)| Turn {
            queues: None,
            held,
            seen: 0,
            evidence: 0.0,
            previous: stock.initial_price as f64,
            trend: 0.0,
            target: held,
            rearm: 0,
            next: 0,
        })
        .collect();
    let id = start.account_index;
    Box::new(Replenishment {
        stocks,
        rules: start.rules.clone(),
        threshold: 0.7 + (id * 7 % 19) as f64 * 0.05,
        memory: 45.0 + (id * 17 % 43) as f64,
        pause: 80 + (id * 13 % 100) as Tick,
        interval: 3 + (id % 3) as Tick,
    })
}

// When the quote moves, the old and new queues aren't directly comparable.
// Count only the new inside liquidity or the old queue that disappeared.
fn change(old: Level, new: Level, side: Side) -> Qty {
    if new.price == old.price {
        new.qty - old.qty
    } else if (new.price > old.price) == (side == Side::Buy) {
        new.qty
    } else {
        -old.qty
    }
}

fn nearby(levels: &[Level]) -> f64 {
    let top = levels[0];
    let extra = levels.get(1).map_or(0.0, |l| {
        l.qty as f64 / (1 + (l.price - top.price).abs()) as f64
    });
    top.qty as f64 + extra
}

impl Turn {
    fn observe(&mut self, tick: Tick, bid: Level, ask: Level, held: Qty, skew: f64, memory: f64) {
        let elapsed = tick.saturating_sub(self.seen);
        let mid = (ask.price + bid.price) as f64 * 0.5;
        self.trend = self.trend * memory / (memory + elapsed as f64) + mid - self.previous;
        self.previous = mid;
        self.evidence *= 9.0 / (9.0 + elapsed as f64);
        // Only IOC orders. A change of inventory means our own order may
        // have depleted a queue. Ignore the whole transition in that case.
        if held == self.held {
            let mut signal = skew;
            if let Some((b, a)) = self.queues.filter(|_| elapsed <= 5) {
                let net = change(b, bid, Side::Buy) - change(a, ask, Side::Sell);
                let scale = (b.qty + bid.qty + a.qty + ask.qty) as f64 * 0.5 + 30.0;
                signal += 0.6 * (net as f64 / scale).clamp(-1.0, 1.0);
            }
            // Small alternating changes cannot accumulate. Cap the vote
            // per observation so a single large quote never suffices.
            self.evidence += (signal - signal.clamp(-0.08, 0.08)).clamp(-0.55, 0.55);
        }
        self.queues = Some((bid, ask));
        self.seen = tick;
        self.held = held;
    }
}

impl Bot for Replenishment {
    fn on_tick(&mut self, o: &Observation) -> Vec<Action> {
        let mut budget = o.account.cash.min(o.account.buying_power).max(0);
        let mut actions = Vec::new();
        for (i, (s, book)) in self.stocks.iter_mut().zip(&o.books).enumerate() {
            let (Some(&bid), Some(&ask)) = (book.bids.first(), book.asks.first()) else {
                s.queues = None;
                continue;
            };
            if !(1..=3).contains(&(ask.price - bid.price)) {
                s.queues = None;
                continue;
            }
            let bids = nearby(&book.bids);
            let asks = nearby(&book.asks);
            let skew = (bids - asks) / (bids + asks + 40.0);
            s.observe(o.tick, bid, ask, o.account.shares[i], skew, self.memory);
            let mid = (ask.price + bid.price) as f64 * 0.5;
            let band = (mid * 0.0016).max(1.5);
            let cost = self.rules.buy_reserve_per_share(ask.price);
            if s.target > 0 {
                if s.trend <= -3.0 * band || (s.trend <= -band && s.evidence < -self.threshold) {
                    s.target = 0;
                    s.next = o.tick;
                    s.rearm = o.tick.saturating_add(self.pause);
                }
            } else if o.tick >= s.rearm
                && s.trend >= band
                && s.evidence > self.threshold
                && skew > 0.0
            {
                s.target = (o.account.equity.max(0) / 4 / cost).min(270);
            }
            if o.tick < s.next || actions.len() >= self.rules.max_actions_per_tick {
                continue;
            }
            let gap = s.target - s.held;
            let (side, level, available) = if gap > 0 {
                if s.evidence <= 0.0 || s.trend <= 0.0 || skew < 0.0 {
                    continue;
                }
                (Side::Buy, ask, budget / cost)
            } else {
                (Side::Sell, bid, o.account.sellable[i])
            };
            let qty = gap.abs().min(available).min(16).min((level.qty + 3) / 4);
            if qty > 0 {
                if side == Side::Buy {
                    budget -= qty * cost;
                }
                actions.push(Action::ioc(i, side, level.price, qty));
                s.next = o.tick.saturating_add(self.interval);
            }
        }
        actions
    }
}
