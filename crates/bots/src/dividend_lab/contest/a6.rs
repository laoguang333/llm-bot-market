//! A6 follows the side willing to improve its limit price. Track separate
//! upward excursions of bids and downward excursions of offers. A buy
//! cannot lift the bid by consuming asks, or a sale lower the offer.
use bot_api::{Action, Bot, Level, Observation, Price, Qty, Rules, Side, Start, Tick};

struct Excursion {
    bid: Price,
    ask: Price,
    up: f64,
    down: f64,
    balance: f64,
    last: Tick,
    held: Qty,
    target: Qty,
    rearm: Tick,
    next: Tick,
}

struct Repricing {
    stocks: Vec<Excursion>,
    rules: Rules,
    hurdle: f64,
    confirmation: f64,
    cooldown: Tick,
    interval: Tick,
}

pub(super) fn build(start: &Start) -> Box<dyn Bot> {
    let stocks = start
        .rules
        .stocks
        .iter()
        .zip(&start.shares)
        .map(|(stock, &held)| Excursion {
            bid: stock.initial_price,
            ask: stock.initial_price,
            up: 0.0,
            down: 0.0,
            balance: 0.0,
            last: 0,
            held,
            target: held,
            rearm: 0,
            next: 0,
        })
        .collect();
    let id = start.account_index;
    Box::new(Repricing {
        stocks,
        rules: start.rules.clone(),
        hurdle: 1.0 + (id * 13 % 21) as f64 * 0.05,
        confirmation: 0.08 + (id * 19 % 17) as f64 * 0.01,
        cooldown: 100 + (id * 17 % 101) as Tick,
        interval: 2 + (id % 3) as Tick,
    })
}

fn support(levels: &[Level]) -> f64 {
    let best = levels[0];
    let second = levels.get(1).filter(|l| (l.price - best.price).abs() <= 2);
    best.qty as f64 + 0.65 * second.map_or(0, |l| l.qty) as f64
}

impl Excursion {
    fn observe(&mut self, now: Tick, bid: Price, ask: Price, held: Qty, skew: f64) {
        let elapsed = now.saturating_sub(self.last) as f64;
        // Restart from zero on a fresh low (high). A reversal need not
        // retrace the prior trend. Fade evidence between observations.
        let decay = 48.0 / (48.0 + elapsed);
        self.up = (decay * self.up + (bid - self.bid) as f64).max(0.0);
        self.down = (decay * self.down + (self.ask - ask) as f64).max(0.0);
        self.balance *= 4.0 / (4.0 + elapsed);
        // Discard depth votes immediately after our IOC fills.
        if held == self.held {
            self.balance += skew * 0.2;
        }
        self.bid = bid;
        self.ask = ask;
        self.last = now;
        self.held = held;
    }
}

impl Bot for Repricing {
    fn on_tick(&mut self, o: &Observation) -> Vec<Action> {
        let mut budget = o.account.cash.min(o.account.buying_power).max(0);
        let mut actions = Vec::new();
        for (i, (s, book)) in self.stocks.iter_mut().zip(&o.books).enumerate() {
            let (Some(&bid), Some(&ask)) = (book.bids.first(), book.asks.first()) else {
                continue;
            };
            if !(1..=3).contains(&(ask.price - bid.price)) {
                continue;
            }
            let bids = support(&book.bids);
            let asks = support(&book.asks);
            let skew = (bids - asks) / (bids + asks + 40.0);
            s.observe(o.tick, bid.price, ask.price, o.account.shares[i], skew);
            let hurdle = self.hurdle * (bid.price as f64 / 1200.0).max(1.0);
            let cost = self.rules.buy_reserve_per_share(ask.price);
            if s.target > 0 {
                if s.down >= 4.0 * hurdle || (s.down >= hurdle && s.balance < -self.confirmation) {
                    s.target = 0;
                    s.next = o.tick;
                    s.up = 0.0;
                    s.rearm = o.tick.saturating_add(self.cooldown);
                }
            } else if o.tick >= s.rearm
                && s.up >= hurdle
                && s.down < hurdle
                && s.balance > self.confirmation
                && skew > 0.0
            {
                s.target = (o.account.equity.max(0) / 4 / cost).min(320);
                s.down = 0.0;
            }

            if o.tick < s.next || actions.len() >= self.rules.max_actions_per_tick {
                continue;
            }
            let gap = s.target - s.held;
            let (side, level, available) = if gap > 0 {
                if s.up < hurdle * 0.5 || s.balance <= 0.0 || skew <= 0.0 {
                    continue;
                }
                (Side::Buy, ask, budget / cost)
            } else {
                (Side::Sell, bid, o.account.sellable[i])
            };
            let qty = gap.abs().min(available).min(24).min((level.qty + 2) / 3);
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
