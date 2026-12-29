//! Trade a displacement of the last print from the public volume-weighted
//! mark. Quotes constrain execution but do not set the direction.
use super::Public;
use bot_api::{Action, Observation, Side, Tick};

#[derive(Default)]
struct Exposure {
    target: Option<i64>,
    unlocked: Tick,
}

impl Exposure {
    fn observe(&mut self, tick: Tick, last: i64, mark: i64, equity: i64) -> Option<i64> {
        // Whole basis points, truncated toward zero. Ignore extreme prints.
        let displacement = (last - mark) * 10_000 / mark;
        if tick >= self.unlocked && displacement.abs() < 300 {
            if displacement > 25 && self.target.unwrap_or(0) == 0 {
                self.target = Some((equity / (4 * last)).min(350));
                self.unlocked = tick + 40;
            } else if displacement < -25 && self.target != Some(0) {
                self.target = Some(0);
                self.unlocked = tick + 40;
            }
        }
        self.target
    }
}

#[derive(Default)]
pub(super) struct Displacement {
    risk: [Exposure; 5],
}

impl Public for Displacement {
    fn decide(&mut self, o: &Observation) -> Vec<Action> {
        let mut orders = Vec::new();
        let mut cash = o.account.buying_power;
        for (i, b) in o.books.iter().enumerate() {
            // A print can set a target even while the quote is one-sided.
            let Some(target) = self.risk[i].observe(o.tick, b.last, b.mark, o.account.equity)
            else {
                continue;
            };
            let gap = target - o.account.shares[i];
            let (Some(bid), Some(ask)) = (b.bids.first(), b.asks.first()) else {
                continue;
            };
            let (side, level) = if gap > 0 {
                (Side::Buy, ask)
            } else {
                (Side::Sell, bid)
            };
            if gap == 0
                || ask.price - bid.price > 8
                || (level.price - b.mark).abs() * 100 > 3 * b.mark
            {
                continue;
            }
            // Budget all buys before seeing fills. Do not spend proceeds
            // from sales in this batch or sweep beyond the observed touch.
            let reserve = level.price + 1 + level.price * 2 / 10_000;
            let available = if gap > 0 {
                cash / reserve
            } else {
                o.account.sellable[i]
            };
            let size = gap.abs().min(15).min(available).min(level.qty);
            if size > 0 {
                if gap > 0 {
                    cash -= size * reserve;
                }
                orders.push(Action::ioc(i, side, level.price, size));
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

    fn snapshot(last: i64) -> Observation {
        let mut o = observation(50, true);
        o.account.equity = 1_200_000;
        o.account.shares = vec![100; 5];
        o.account.sellable = o.account.shares.clone();
        o.books.resize(5, o.books[0].clone());
        o.trades.resize_with(5, Vec::new);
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
            b.last = last;
        }
        o
    }

    #[test]
    fn print_thresholds_lock_and_same_direction_sizing() {
        let mut s = Exposure::default();
        assert_eq!(s.observe(0, 10025, 10000, 1_200_000), None);
        assert_eq!(s.observe(1, 9700, 10000, 1_200_000), None);
        assert_eq!(s.observe(2, 10026, 10000, 1_200_000), Some(29));
        assert_eq!(s.observe(41, 9960, 10000, 1_200_000), Some(29));
        assert_eq!(s.observe(42, 10100, 10000, 2_400_000), Some(29));
        assert_eq!(s.observe(43, 9974, 10000, 2_400_000), Some(0));
        assert_eq!(s.observe(82, 1005, 1000, 2_400_000), Some(0));
        assert_eq!(s.observe(83, 1005, 1000, 2_400_000), Some(350));
    }

    #[test]
    fn changing_queue_depth_or_quotes_alone_does_not_trigger() {
        let mut bot = Displacement::default();
        let mut o = snapshot(1000);
        for i in 0..80 {
            o.tick += 1;
            o.books[2].bids[0].qty = 100 + i;
            o.books[2].bids[0].price = 1000 + i % 12;
            o.books[2].asks[0].price = 1001 + i % 12;
            assert!(bot.decide(&o).is_empty());
        }
    }

    #[test]
    fn price_and_depth_guards_use_current_quotes_on_all_five_stocks() {
        for horizon in [51, 60000] {
            let mut bot = Displacement::default();
            let mut o = snapshot(996);
            o.ticks_total = horizon;
            o.books[0].asks.clear();
            o.books[1].asks[0].price = 1008;
            o.books[2].bids[0].qty = 4;
            o.account.sellable[3] = 2;
            assert_eq!(
                bot.decide(&o),
                [
                    Action::ioc(2, Side::Sell, 999, 4),
                    Action::ioc(3, Side::Sell, 999, 2),
                    Action::ioc(4, Side::Sell, 999, 15)
                ]
            );
        }
    }

    #[test]
    fn share_cash_and_reserve_fees_across_orders() {
        let mut bot = Displacement::default();
        let mut o = snapshot(1004);
        o.account.buying_power = 1002 * 19;
        o.books[0].bids[0].price = 1040;
        o.books[0].asks[0].price = 1041;
        assert_eq!(
            bot.decide(&o),
            [
                Action::ioc(1, Side::Buy, 1001, 15),
                Action::ioc(2, Side::Buy, 1001, 4)
            ]
        );
        o.account.buying_power = 1001;
        o.tick += 1;
        assert!(bot.decide(&o).is_empty());
    }
}
