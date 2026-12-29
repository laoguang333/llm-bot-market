//! Trade short bursts of directional pressure. Give price changes more
//! weight when the bid/ask queue imbalance supports the move. Each burst
//! decays on the personal clock, including time away from the book.
use bot_api::{Action, Bot, Observation, Qty, Rules, Side, Start, Tick};

struct Pulse {
    previous: f64,
    observed: Tick,
    impulse: f64,
    target: Qty,
    next_slice: Tick,
}

struct Pressure {
    stocks: Vec<Pulse>,
    memory: f64,
    rules: Rules,
}

pub(super) fn build(start: &Start) -> Box<dyn Bot> {
    let stocks = start
        .rules
        .stocks
        .iter()
        .zip(&start.shares)
        .map(|(stock, &target)| Pulse {
            previous: stock.initial_price as f64,
            observed: 0,
            impulse: 0.0,
            target,
            next_slice: 0,
        })
        .collect();
    Box::new(Pressure {
        stocks,
        memory: 60.0 + (start.account_index % 61) as f64,
        rules: start.rules.clone(),
    })
}

impl Bot for Pressure {
    fn on_tick(&mut self, o: &Observation) -> Vec<Action> {
        let mut budget = o.account.buying_power.min(o.account.cash).max(0);
        let mut actions = Vec::new();
        for (i, (pulse, book)) in self.stocks.iter_mut().zip(&o.books).enumerate() {
            let (Some(bid), Some(ask)) = (book.bids.first(), book.asks.first()) else {
                continue;
            };
            let spread = ask.price - bid.price;
            if !(1..=3).contains(&spread) {
                continue;
            }
            let skew = (bid.qty - ask.qty) as f64 / (bid.qty + ask.qty) as f64;
            let mid = (ask.price + bid.price) as f64 * 0.5;
            let movement = mid - pulse.previous;
            let elapsed = o.tick.saturating_sub(pulse.observed) as f64;
            pulse.impulse *= self.memory / (self.memory + elapsed);
            pulse.impulse += movement + 0.5 * movement.abs() * skew;
            pulse.previous = mid;
            pulse.observed = o.tick;

            let cost = self.rules.buy_reserve_per_share(ask.price);
            let threshold = (mid * 0.006).max(6.0);
            if pulse.impulse <= -0.7 * threshold {
                pulse.target = 0;
            } else if pulse.impulse >= threshold && skew > 0.0 {
                // Allocate from current wealth. Keep the share cap even
                // when a falling market makes the same cash go further.
                pulse.target = (o.account.equity.max(0) / 5 / cost).min(250);
            }

            if o.tick < pulse.next_slice || actions.len() >= self.rules.max_actions_per_tick {
                continue;
            }
            let gap = pulse.target - o.account.shares[i];
            let (side, level, available) = if gap > 0 {
                // Don't finish an old buy program into a fading move.
                if pulse.impulse < 0.5 * threshold || skew < -0.2 {
                    continue;
                }
                (Side::Buy, ask, budget / cost)
            } else {
                (Side::Sell, bid, o.account.sellable[i])
            };
            let qty = gap.abs().min(available).min(16).min((level.qty + 2) / 3);
            if qty > 0 {
                if side == Side::Buy {
                    budget -= qty * cost;
                }
                actions.push(Action::ioc(i, side, level.price, qty));
                pulse.next_slice = o.tick.saturating_add(4);
            }
        }
        actions
    }
}
