//! A8 estimates how many recent batches of prints each queue could absorb.
//! A persistent shortage of offers (bids) initiates a purchase (sale).
//! A missing queue is informative, but executions require both sides.
use bot_api::{Action, Bot, Level, Observation, Qty, Rules, Side, Start, Tick, Trade};

struct Scarcity {
    stocks: Vec<Inventory>,
    rules: Rules,
    persistence: i32,
    cooldown: Tick,
    interval: Tick,
}

struct Inventory {
    batch: Qty,
    pressure: i32,
    seen: Tick,
    held: Qty,
    target: Qty,
    next: Tick,
    reenter: Tick,
}

pub(super) fn build(start: &Start) -> Box<dyn Bot> {
    let id = start.account_index;
    Box::new(Scarcity {
        stocks: start
            .shares
            .iter()
            .map(|&held| Inventory {
                batch: 32,
                pressure: 0,
                seen: 0,
                held,
                target: held,
                next: 0,
                reenter: 0,
            })
            .collect(),
        rules: start.rules.clone(),
        persistence: 3 + (id * 7 % 4) as i32,
        cooldown: 145 + (id * 19 % 131) as Tick,
        interval: 2 + (id % 3) as Tick,
    })
}

fn near(levels: &[Level]) -> Qty {
    levels
        .iter()
        .take_while(|l| (l.price - levels[0].price).abs() <= 2)
        .map(|l| l.qty)
        .sum()
}

impl Inventory {
    fn observe(&mut self, tick: Tick, held: Qty, trades: &[Trade], bids: Qty, asks: Qty) {
        // Do not bridge a break in observation or count the immediate
        // aftermath of our own IOC as fresh evidence of scarcity.
        if tick.saturating_sub(self.seen) > 4 {
            self.pressure = 0;
        }
        self.seen = tick;
        if self.held != held {
            self.held = held;
            return;
        }
        // Tape is capped. Treat the visible batch as a unit of consumption,
        // not as a measure of total traded volume over the interval.
        let volume = trades.iter().map(|t| t.qty).sum::<Qty>();
        if volume > 0 {
            self.batch = ((7 * self.batch + volume + 4) / 8).clamp(16, 80);
        }
        let deep = bids.max(asks);
        let thin = bids.min(asks);
        let direction = (bids - asks).signum() as i32;
        if deep >= 2 * self.batch && thin < self.batch && deep >= 3 * thin {
            // A genuinely empty side carries more weight. Require prints
            // to count it twice, so a static book cannot accelerate a turn.
            let weight = if thin == 0 && volume > 0 { 2 } else { 1 };
            self.pressure = direction * ((self.pressure * direction).max(0) + weight).min(8);
        } else {
            self.pressure -= self.pressure.signum();
        }
    }
}

impl Bot for Scarcity {
    fn on_tick(&mut self, o: &Observation) -> Vec<Action> {
        let mut cash = o.account.cash.min(o.account.buying_power).max(0);
        let mut actions = Vec::new();
        for (i, (s, book)) in self.stocks.iter_mut().zip(&o.books).enumerate() {
            let bids = near(&book.bids);
            let asks = near(&book.asks);
            s.observe(o.tick, o.account.shares[i], &o.trades[i], bids, asks);
            if s.target > 0 && s.pressure <= -self.persistence {
                s.target = 0;
                s.next = o.tick;
                s.reenter = o.tick.saturating_add(self.cooldown);
            }
            let (Some(&bid), Some(&ask)) = (book.bids.first(), book.asks.first()) else {
                continue;
            };
            if !(1..=3).contains(&(ask.price - bid.price)) || o.tick < s.next {
                continue;
            }
            let cost = self.rules.buy_reserve_per_share(ask.price);
            if s.target == 0 && s.pressure >= self.persistence && o.tick >= s.reenter && bids > asks
            {
                s.target = (o.account.equity.max(0) / 4 / cost).min(340);
            }
            if actions.len() >= self.rules.max_actions_per_tick {
                continue;
            }
            let gap = s.target - s.held;
            let (side, level, available) = if gap > 0 {
                if s.pressure <= 0 || bids <= asks {
                    continue;
                }
                (Side::Buy, ask, cash / cost)
            } else {
                (Side::Sell, bid, o.account.sellable[i])
            };
            let qty = gap.abs().min(available).min(30).min((level.qty + 1) / 2);
            if qty > 0 {
                if side == Side::Buy {
                    cash -= qty * cost;
                }
                actions.push(Action::ioc(i, side, level.price, qty));
                s.next = o.tick.saturating_add(self.interval);
            }
        }
        actions
    }
}
