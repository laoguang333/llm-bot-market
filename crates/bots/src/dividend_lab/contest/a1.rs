//! A1 protects the opening basket against sustained declines. A stock may
//! regain its initial allocation after a recovery, never borrow another's.
use bot_api::{Action, Bot, Observation, Qty, Rules, Side, Start, Tick};

struct Exposure {
    anchor: f64,
    observed: Tick,
    next_slice: Tick,
    invested: bool,
    cap: Qty,
}

struct Basket {
    stocks: Vec<Exposure>,
    memory: f64,
    rules: Rules,
}

pub(super) fn build(start: &Start) -> Box<dyn Bot> {
    let stocks = start
        .rules
        .stocks
        .iter()
        .zip(&start.shares)
        .map(|(stock, &cap)| Exposure {
            anchor: stock.initial_price as f64,
            observed: 0,
            next_slice: 0,
            invested: true,
            cap,
        })
        .collect();
    Box::new(Basket {
        stocks,
        // Stagger the smoothing periods using only this account's own index.
        memory: 220.0 + 10.0 * (start.account_index % 21) as f64,
        rules: start.rules.clone(),
    })
}

impl Bot for Basket {
    fn on_tick(&mut self, o: &Observation) -> Vec<Action> {
        let mut budget = o.account.buying_power.min(o.account.cash);
        let mut actions = Vec::new();
        for (i, (state, book)) in self.stocks.iter_mut().zip(&o.books).enumerate() {
            let (Some(bid), Some(ask)) = (book.bids.first(), book.asks.first()) else {
                continue;
            };
            if !(1..=3).contains(&(ask.price - bid.price)) {
                continue;
            }
            let mid = (bid.price + ask.price) as f64 / 2.0;
            // A two-sided band avoids repeatedly crossing the spread on noise.
            let band = (state.anchor * 0.01).max(5.0);
            if mid < state.anchor - band {
                state.invested = false;
            } else if mid > state.anchor + band {
                state.invested = true;
            }
            let elapsed = o.tick.saturating_sub(state.observed) as f64;
            state.anchor += (mid - state.anchor) * elapsed / (self.memory + elapsed);
            state.observed = o.tick;

            if o.tick < state.next_slice {
                continue;
            }
            let target = if state.invested { state.cap } else { 0 };
            let gap = target - o.account.shares[i];
            let (side, price, qty) = if gap > 0 {
                let cost = self.rules.buy_reserve_per_share(ask.price);
                let qty = gap.min(5).min(ask.qty).min(budget / cost);
                budget -= qty.max(0) * cost;
                (Side::Buy, ask.price, qty)
            } else {
                let qty = (-gap).min(5).min(bid.qty).min(o.account.sellable[i]);
                (Side::Sell, bid.price, qty)
            };
            if qty > 0 {
                actions.push(Action::ioc(i, side, price, qty));
                state.next_slice = o.tick.saturating_add(10);
                if actions.len() == self.rules.max_actions_per_tick {
                    break;
                }
            }
        }
        actions
    }
}
