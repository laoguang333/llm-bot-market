//! Top-of-book order flow imbalance. Track queue replacement as well as
//! additions and depletion at an unchanged best price.
use super::Public;
use bot_api::{Action, Level, Observation, Side, Tick};

#[derive(Default)]
struct Pressure {
    previous: Option<(Level, Level)>,
    score: f64,
    sampled: Tick,
    target: Option<i64>,
    unlocked: Tick,
}

// Count the new queue on an improvement, the vanished queue on a retreat.
// Comparing quantities alone would miss price changes at identical depth.
fn change(now: Level, old: Level, side: Side) -> i64 {
    if now.price == old.price {
        now.qty - old.qty
    } else if (now.price > old.price) == (side == Side::Buy) {
        now.qty
    } else {
        -old.qty
    }
}

impl Pressure {
    fn observe(&mut self, tick: Tick, bid: Level, ask: Level, equity: i64) -> Option<i64> {
        let elapsed = tick - self.sampled;
        self.sampled = tick;
        let (old_bid, old_ask) = self.previous.replace((bid, ask))?;
        let net = change(bid, old_bid, Side::Buy) - change(ask, old_ask, Side::Sell);
        let depth = old_bid.qty + old_ask.qty + ask.qty + bid.qty;
        // Discard flow across long gaps, and damp very thin quotes.
        self.score = if elapsed > 35 {
            0.
        } else {
            0.88 * self.score + net as f64 / (depth + 10) as f64
        };
        // Keep working existing targets while a direction change is locked.
        if tick >= self.unlocked {
            if self.score > 0.65 && self.target.unwrap_or(0) == 0 {
                self.target = Some((equity / (4 * ask.price)).min(350));
                self.unlocked = tick + 30;
            } else if self.score < -0.65 && self.target != Some(0) {
                self.target = Some(0);
                self.unlocked = tick + 30;
            }
        }
        self.target
    }
}

#[derive(Default)]
pub(super) struct Queue {
    books: [Pressure; 5],
}

impl Public for Queue {
    fn decide(&mut self, o: &Observation) -> Vec<Action> {
        let mut orders = Vec::new();
        let mut cash = o.account.buying_power;
        for (i, b) in o.books.iter().enumerate() {
            let (Some(bid), Some(ask)) = (b.bids.first(), b.asks.first()) else {
                continue;
            };
            if ask.price - bid.price > 4 || (b.last - b.mark).abs() > b.mark / 40 {
                continue;
            }
            let Some(target) = self.books[i].observe(o.tick, *bid, *ask, o.account.equity) else {
                continue;
            };
            let gap = target - o.account.shares[i];
            // One slice per instrument. Reserve cash, including fees, for
            // the entire batch without counting proceeds from pending sells.
            let reserve = ask.price + 1 + ask.price * 2 / 10_000;
            let (side, level, available) = if gap > 0 {
                (Side::Buy, ask, cash / reserve)
            } else {
                (Side::Sell, bid, o.account.sellable[i])
            };
            let qty = gap.abs().min(12).min(available).min(level.qty);
            if qty > 0 {
                if side == Side::Buy {
                    cash -= qty * reserve;
                }
                orders.push(Action::ioc(i, side, level.price, qty));
            }
        }
        orders
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_support::observation;
    use bot_api::Level;
    fn snapshot(tick: Tick, bid: i64) -> Observation {
        let mut o = observation(tick, true);
        o.account.equity = 1_200_000;
        o.account.shares = vec![100; 5];
        o.account.sellable = o.account.shares.clone();
        o.books.resize(5, o.books[0].clone());
        o.trades.resize_with(5, Vec::new);
        for b in &mut o.books {
            b.bids = vec![Level {
                price: bid,
                qty: 30,
            }];
            b.asks = vec![Level {
                price: bid + 2,
                qty: 30,
            }];
            b.mark = 1000;
            b.last = 1000;
        }
        o
    }

    #[test]
    fn share_one_budget_across_simultaneous_orders() {
        let mut bot = Queue::default();
        assert!(bot.decide(&snapshot(1, 999)).is_empty());
        assert!(bot.decide(&snapshot(3, 1004)).is_empty());
        let mut o = snapshot(6, 1009);
        o.account.buying_power = 1012 * 15;
        assert_eq!(
            bot.decide(&o),
            [
                Action::ioc(0, Side::Buy, 1011, 12),
                Action::ioc(1, Side::Buy, 1011, 3)
            ]
        );
        o.tick = 7;
        o.account.buying_power = 1011;
        assert!(bot.decide(&o).is_empty());
    }

    #[test]
    fn identical_books_ignore_horizon_and_respect_sellable_depth() {
        for horizon in [7, 60000] {
            let mut bot = Queue::default();
            bot.decide(&snapshot(1, 999));
            assert!(bot.decide(&snapshot(3, 994)).is_empty());
            let mut o = snapshot(6, 989);
            o.ticks_total = horizon;
            o.books[0].bids.clear();
            o.books[1].asks[0].price += 6;
            o.books[2].bids[0].qty = 4;
            o.account.sellable[3] = 2;
            assert_eq!(
                bot.decide(&o),
                [
                    Action::ioc(2, Side::Sell, 989, 4),
                    Action::ioc(3, Side::Sell, 989, 2),
                    Action::ioc(4, Side::Sell, 989, 12)
                ]
            );
        }
    }

    #[test]
    fn queue_depletion_and_replacement_have_different_weights() {
        let old = Level {
            price: 1000,
            qty: 20,
        };
        let up = Level {
            price: 1001,
            qty: 14,
        };
        assert_eq!(change(up, old, Side::Buy), 14);
        assert_eq!(change(up, old, Side::Sell), -20);
        assert_eq!(change(old, up, Side::Buy), -14);
        assert_eq!(change(old, up, Side::Sell), 20);
        assert_eq!(change(Level { qty: 10, ..old }, old, Side::Sell), -10);
    }

    #[test]
    fn flat_prices_can_trigger_but_stale_quotes_cannot() {
        let mut p = Pressure::default();
        let observe = |p: &mut Pressure, tick, b, a| {
            p.observe(
                tick,
                Level { price: 999, qty: b },
                Level {
                    price: 1001,
                    qty: a,
                },
                2_400_000,
            )
        };
        assert_eq!(observe(&mut p, 0, 1, 100), None);
        assert_eq!(observe(&mut p, 40, 100, 1), None);
        assert_eq!(observe(&mut p, 41, 1, 100), Some(0));
        assert_eq!(observe(&mut p, 42, 100, 1), Some(0));
        assert_eq!(observe(&mut p, 80, 1, 100), Some(0));
        assert_eq!(observe(&mut p, 81, 100, 1), Some(350));
    }
}
