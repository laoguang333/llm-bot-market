//! Rebuild exposure only after observing a second leg of a recovery.
//! Scale in gradually, but allow an immediate exit on a trailing stop.
use bot_api::{Action, Bot, Observation, Price, Qty, Rules, Side, Start, Tick};

struct Recovery {
    breakout: Price,
    observations: u32,
}

struct Swing {
    extreme: Price,
    recovery: Option<Recovery>,
    rearm: Tick,
    target: Qty,
    next_order: Tick,
}

struct Rotation {
    stocks: Vec<Swing>,
    entry_bps: Price,
    rules: Rules,
}

pub(super) fn build(start: &Start) -> Box<dyn Bot> {
    let stocks = start
        .rules
        .stocks
        .iter()
        .zip(&start.shares)
        .map(|(stock, &shares)| Swing {
            extreme: stock.initial_price,
            recovery: None,
            rearm: 0,
            target: shares,
            next_order: 0,
        })
        .collect();
    Box::new(Rotation {
        stocks,
        entry_bps: 105 + 3 * (start.account_index % 21) as Price,
        rules: start.rules.clone(),
    })
}

impl Swing {
    fn observe(&mut self, now: Tick, price: Price, band: Price, allocation: Qty) {
        if self.target > 0 {
            self.extreme = self.extreme.max(price);
            if self.extreme - price >= band {
                self.target = 0;
                self.next_order = now;
                self.extreme = price;
                self.rearm = now.saturating_add(180);
            }
            return;
        }
        self.extreme = self.extreme.min(price);
        if now < self.rearm || price - self.extreme < band {
            self.recovery = None;
            return;
        }
        let trial = self.recovery.get_or_insert(Recovery {
            breakout: price,
            observations: 0,
        });
        // An overnight gap alone cannot confirm the recovery. Require
        // another advance and count only actual two-sided observations.
        trial.observations += 1;
        if trial.observations >= 25 && price >= trial.breakout + band / 3 {
            self.target = allocation;
            self.extreme = price;
            self.next_order = now;
            self.recovery = None;
        }
    }
}

impl Bot for Rotation {
    fn on_tick(&mut self, o: &Observation) -> Vec<Action> {
        let mut budget = o.account.cash.min(o.account.buying_power).max(0);
        let mut actions = Vec::new();
        for (i, (swing, book)) in self.stocks.iter_mut().zip(&o.books).enumerate() {
            let (Some(bid), Some(ask)) = (book.bids.first(), book.asks.first()) else {
                continue;
            };
            if !(1..=4).contains(&(ask.price - bid.price)) {
                continue;
            }
            // Clamp stale prints to the current spread. Demand enough room
            // for the round-trip spread and fees even at low prices.
            let price = book.last.clamp(bid.price, ask.price);
            let band = (price * self.entry_bps / 10_000).max(12);
            let cost = self.rules.buy_reserve_per_share(ask.price);
            let allocation = (o.account.equity.max(0) / 6 / cost).min(180);
            swing.observe(o.tick, price, band, allocation);
            if o.tick < swing.next_order || actions.len() >= self.rules.max_actions_per_tick {
                continue;
            }
            let gap = swing.target - o.account.shares[i];
            let (side, level, available) = if gap > 0 {
                if swing.extreme - price > band / 3 || bid.qty * 2 < ask.qty {
                    continue;
                }
                (Side::Buy, ask, budget / cost)
            } else {
                (Side::Sell, bid, o.account.sellable[i])
            };
            // Take only a fraction of displayed depth, with faster exits.
            let slice = if side == Side::Buy { 7 } else { 13 };
            let qty = gap.abs().min(available).min(slice).min((level.qty + 3) / 4);
            if qty > 0 {
                if side == Side::Buy {
                    budget -= qty * cost;
                }
                actions.push(Action::ioc(i, side, level.price, qty));
                swing.next_order = o.tick.saturating_add(if side == Side::Buy { 9 } else { 6 });
            }
        }
        actions
    }
}
