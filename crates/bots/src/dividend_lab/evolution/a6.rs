//! Use the nearest edge of a two-sided book to confirm a move past the mark.
//! Keep exposure small and execute only at the visible opposite touch.
use super::Public;
use bot_api::{Action, Observation, Side, Tick};

#[derive(Default)]
struct Inventory {
    target: Option<i64>,
    unlocked: Tick,
}

impl Inventory {
    fn observe(&mut self, tick: Tick, bid: i64, ask: i64, mark: i64, equity: i64) -> Option<i64> {
        let edge = mark.clamp(bid, ask) - mark;
        let signal = edge * 10_000 / mark;
        if tick >= self.unlocked || signal.abs() >= 40 {
            if signal >= 14 && self.target.unwrap_or(0) == 0 {
                self.target = Some((equity / (11 * ask)).min(140));
                self.unlocked = tick + 28;
            } else if signal <= -14 && self.target != Some(0) {
                self.target = Some(0);
                self.unlocked = tick + 28;
            }
        }
        self.target
    }
}

#[derive(Default)]
pub(super) struct Band {
    stocks: [Inventory; 5],
}

impl Public for Band {
    fn decide(&mut self, o: &Observation) -> Vec<Action> {
        let mut cash = o.account.buying_power;
        let mut orders = Vec::new();
        for (i, b) in o.books.iter().enumerate() {
            let (Some(bid), Some(ask)) = (b.bids.first(), b.asks.first()) else {
                continue;
            };
            let Some(target) =
                self.stocks[i].observe(o.tick, bid.price, ask.price, b.mark, o.account.equity)
            else {
                continue;
            };
            let gap = target - o.account.shares[i];
            let spread = ask.price - bid.price;
            let (side, level) = if gap > 0 {
                (Side::Buy, ask)
            } else {
                (Side::Sell, bid)
            };
            let price = level.price;
            if gap == 0 || spread > 10 || (price - b.mark).abs() * 100 > 2 * b.mark {
                continue;
            }
            // Reserve the entire buy before fills, with no credit for pending sales.
            let reserve = price + 1 + price * 2 / 10_000;
            let available = if gap > 0 {
                cash / reserve
            } else {
                o.account.sellable[i]
            };
            let size = gap.abs().min(available).min(25).min(level.qty);
            if size > 0 {
                if gap > 0 {
                    cash -= size * reserve;
                }
                orders.push(Action::ioc(i, side, price, size));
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

    fn snapshot(tick: Tick) -> Observation {
        let mut o = observation(tick, true);
        o.account.shares = vec![100; 5];
        o.account.sellable = o.account.shares.clone();
        o.account.equity = 1_200_000;
        o.books.resize(5, o.books[0].clone());
        o.trades = vec![vec![]; 5];
        for b in &mut o.books {
            b.bids = vec![Level {
                price: 999,
                qty: 30,
            }];
            b.asks = vec![Level {
                price: 1001,
                qty: 30,
            }];
            b.mark = 1000;
            b.last = 1000;
        }
        o
    }

    #[test]
    fn both_quotes_must_clear_the_mark_and_last_cannot_override_them() {
        let mut bot = Band::default();
        let mut o = snapshot(50);
        for b in &mut o.books {
            b.last = 1030;
        }
        o.books[0].bids[0].price = 1001;
        o.books[0].asks[0].price = 1006;
        o.books[1].bids[0].price = 1002;
        o.books[1].asks[0].price = 1006;
        o.books[2].bids[0].price = 994;
        o.books[2].asks[0].price = 998;
        o.books[3].bids.clear();
        assert_eq!(
            bot.decide(&o),
            [
                Action::ioc(1, Side::Buy, 1006, 8),
                Action::ioc(2, Side::Sell, 994, 25)
            ]
        );
    }

    #[test]
    fn target_is_stable_until_timeout_or_large_reversal() {
        let mut state = Inventory::default();
        assert_eq!(state.observe(0, 10013, 10015, 10000, 1_200_000), None);
        assert_eq!(state.observe(1, 10014, 10016, 10000, 1_200_000), Some(10));
        assert_eq!(state.observe(2, 10050, 10052, 10000, 2_400_000), Some(10));
        assert_eq!(state.observe(28, 9960, 9961, 10000, 1_200_000), Some(10));
        assert_eq!(state.observe(29, 9970, 9986, 10000, 1_200_000), Some(0));
        assert_eq!(state.observe(30, 1004, 1006, 1000, 2_400_000), Some(140));
    }

    #[test]
    fn paused_on_missing_side_and_resume_only_up_to_visible_size() {
        let mut bot = Band::default();
        let mut o = snapshot(50);
        o.books[0].mark = 1004;
        o.books[0].bids[0].qty = 4;
        assert_eq!(bot.decide(&o), [Action::ioc(0, Side::Sell, 999, 4)]);
        o.tick += 1;
        o.books[0].asks.clear();
        assert!(bot.decide(&o).is_empty());
        o.books[0].asks.push(Level {
            price: 1001,
            qty: 20,
        });
        o.account.shares[0] = 1;
        assert_eq!(bot.decide(&o), [Action::ioc(0, Side::Sell, 999, 1)]);
    }

    #[test]
    fn spread_and_cash_guards_do_not_spend_unconfirmed_proceeds() {
        for horizon in [51, 60_000] {
            let mut bot = Band::default();
            let mut o = snapshot(50);
            o.ticks_total = horizon;
            o.books[0].mark = 1004;
            o.account.sellable[0] = 3;
            for b in &mut o.books[1..] {
                b.mark = 997;
                b.asks[0].price = 1000;
            }
            o.books[1].asks[0].price = 1010;
            o.books[2].mark = 960;
            o.account.buying_power = 1001 * 14;
            o.account.shares[3] = 0;
            o.account.shares[4] = 0;
            o.books[3].asks[0].qty = 12;
            assert_eq!(
                bot.decide(&o),
                [
                    Action::ioc(0, Side::Sell, 999, 3),
                    Action::ioc(3, Side::Buy, 1000, 12),
                    Action::ioc(4, Side::Buy, 1000, 2)
                ]
            );
        }
    }
}
