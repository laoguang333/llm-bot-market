//! Track persistent depth on both visible levels. A sustained bid queue
//! can signal a recovery before much of the price move has happened.
use bot_api::{Action, Bot, Level, Observation, Qty, Rules, Side, Start, Tick};

struct Balance {
    baseline: f64,
    support: f64,
    seen: Tick,
    target: Qty,
    rearm: Tick,
    next_slice: Tick,
}

struct Queues {
    stocks: Vec<Balance>,
    memory: f64,
    trigger: f64,
    cooldown: Tick,
    interval: Tick,
    rules: Rules,
}

pub(super) fn build(start: &Start) -> Box<dyn Bot> {
    let stocks = start
        .rules
        .stocks
        .iter()
        .zip(&start.shares)
        .map(|(stock, &target)| Balance {
            baseline: stock.initial_price as f64,
            support: 0.0,
            seen: 0,
            target,
            rearm: 0,
            next_slice: 0,
        })
        .collect();
    // Stagger entry, execution and the pause after a sale independently.
    let id = start.account_index;
    Box::new(Queues {
        stocks,
        memory: 48.0 + (id * 13 % 59) as f64,
        trigger: 0.08 + 0.01 * (id * 7 % 17) as f64,
        cooldown: 70 + (id * 23 % 101) as Tick,
        interval: 3 + (id % 3) as Tick,
        rules: start.rules.clone(),
    })
}

fn depth(levels: &[Level]) -> f64 {
    let best = levels[0];
    let second = levels.get(1).filter(|l| (l.price - best.price).abs() <= 2);
    best.qty as f64 + 0.5 * second.map_or(0, |l| l.qty) as f64
}

impl Bot for Queues {
    fn on_tick(&mut self, o: &Observation) -> Vec<Action> {
        let mut budget = o.account.cash.min(o.account.buying_power).max(0);
        let mut actions = Vec::new();
        for (i, (state, book)) in self.stocks.iter_mut().zip(&o.books).enumerate() {
            let (Some(bid), Some(ask)) = (book.bids.first(), book.asks.first()) else {
                continue;
            };
            if !(1..=3).contains(&(ask.price - bid.price)) {
                continue;
            }
            let bids = depth(&book.bids);
            let asks = depth(&book.asks);
            let skew = (bids - asks) / (bids + asks + 40.0);
            let elapsed = o.tick.saturating_sub(state.seen) as f64;
            // A gap erases old evidence, but the first snapshot after
            // a gap still counts as only a single observation.
            state.support = 7.0 / (7.0 + elapsed) * state.support + skew / 8.0;
            state.seen = o.tick;
            let mid = (bid.price + ask.price) as f64 * 0.5;
            let rise = mid - state.baseline;
            state.baseline += rise * elapsed / (self.memory + elapsed);
            let band = (mid * 0.004).max(4.0);
            let cost = self.rules.buy_reserve_per_share(ask.price);
            if state.target > 0 {
                if rise <= -1.5 * band || (rise <= -0.5 * band && state.support < -self.trigger) {
                    state.target = 0;
                    state.rearm = o.tick.saturating_add(self.cooldown);
                }
            } else if o.tick >= state.rearm && state.support > self.trigger && rise >= 0.6 * band {
                state.target = (o.account.equity.max(0) / 5 / cost).min(230);
            }

            if o.tick < state.next_slice || actions.len() >= self.rules.max_actions_per_tick {
                continue;
            }
            let gap = state.target - o.account.shares[i];
            let (side, level, available) = if gap > 0 {
                if rise < 0.0 || state.support <= 0.0 || skew < 0.0 {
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
                state.next_slice = o.tick.saturating_add(self.interval);
            }
        }
        actions
    }
}
