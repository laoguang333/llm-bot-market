//! Compare each batch of public prints with a personal history of batches.
//! Each stock has its own history on this account's decision clock.
use super::Public;
use bot_api::{Action, Observation, Side, Tick, Trade};

fn batch_price(trades: &[Trade], now: Tick, last: i64) -> i64 {
    let mut volume = 0;
    let mut value = 0;
    for trade in trades {
        if now - trade.tick <= 3 {
            volume += trade.qty;
            value += trade.price * trade.qty;
        }
    }
    if volume > 0 {
        (value + volume / 2) / volume
    } else {
        last
    }
}

#[derive(Default)]
struct History {
    prices: [i64; 12],
    last: Tick,
    target: Option<i64>,
    unlocked: Tick,
}

impl History {
    fn observe(&mut self, tick: Tick, price: i64, mark: i64, equity: i64) -> Option<i64> {
        // Do not extrapolate stale history across a break. Keep actual exposure.
        if tick - self.last > 30 || self.prices[0] == 0 {
            self.prices = [price; 12];
        }
        // Compare against completed observations only. The public mark
        // supplies the scale, not the direction.
        let total = self.prices.iter().sum::<i64>();
        let drift = (12 * price - total) * 10_000 / (12 * mark);
        self.prices.rotate_right(1);
        self.prices[0] = price;
        self.last = tick;
        // A sharp reversal can invalidate a target even inside the hold period.
        if tick >= self.unlocked || drift.abs() >= 45 {
            if drift >= 25 && self.target.unwrap_or(0) == 0 {
                self.target = Some((equity / (4 * price)).min(350));
                self.unlocked = tick + 45;
            } else if drift <= -25 && self.target != Some(0) {
                self.target = Some(0);
                self.unlocked = tick + 45;
            }
        }
        self.target
    }
}

#[derive(Default)]
pub(super) struct Reversal {
    stocks: [History; 5],
}

impl Public for Reversal {
    fn decide(&mut self, o: &Observation) -> Vec<Action> {
        let mut orders = Vec::new();
        let mut cash = o.account.buying_power;
        for (i, b) in o.books.iter().enumerate() {
            let price = batch_price(&o.trades[i], o.tick, b.last);
            let Some(target) = self.stocks[i].observe(o.tick, price, b.mark, o.account.equity)
            else {
                continue;
            };
            let (Some(bid), Some(ask)) = (b.bids.first(), b.asks.first()) else {
                continue;
            };
            let gap = target - o.account.shares[i];
            let (side, level) = if gap > 0 {
                (Side::Buy, ask)
            } else {
                (Side::Sell, bid)
            };
            if gap == 0
                || ask.price - bid.price > 10
                || (level.price - b.mark).abs() * 100 > 2 * b.mark
                || (level.price - price).abs() > 14
            {
                continue;
            }
            // Reserve the full cost even if the displayed size may disappear.
            let reserve = level.price + 1 + level.price * 2 / 10_000;
            let available = if gap > 0 {
                cash / reserve
            } else {
                o.account.sellable[i]
            };
            let size = gap.abs().min(100).min(available).min(level.qty);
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
    fn only_recent_prints_count_and_volume_weights_are_rounded() {
        let tape = [
            Trade {
                tick: 9,
                price: 600,
                qty: 99,
                aggressor: Side::Sell,
            },
            Trade {
                tick: 10,
                price: 990,
                qty: 1,
                aggressor: Side::Buy,
            },
            Trade {
                tick: 12,
                price: 1004,
                qty: 3,
                aggressor: Side::Sell,
            },
        ];
        assert_eq!(batch_price(&tape, 13, 1010), 1001);
        assert_eq!(batch_price(&tape, 16, 1010), 1010);
    }

    #[test]
    fn same_current_book_can_trigger_opposite_trades_from_different_batches() {
        let mut cheap_history = Reversal::default();
        let mut dear_history = Reversal::default();
        let mut o = snapshot(49);
        o.books[4].last = 996;
        assert!(cheap_history.decide(&o).is_empty());
        o.books[4].last = 1004;
        assert!(dear_history.decide(&o).is_empty());
        let mut now = snapshot(50);
        now.books[4].asks[0].qty = 120;
        assert_eq!(
            cheap_history.decide(&now),
            [Action::ioc(4, Side::Buy, 1001, 100)]
        );
        assert_eq!(
            dear_history.decide(&now),
            [Action::ioc(4, Side::Sell, 999, 30)]
        );
    }

    #[test]
    fn inventory_targets_persist_across_lock_and_history_reset() {
        let mut history = History::default();
        assert_eq!(history.observe(0, 1000, 1000, 1_200_000), None);
        assert_eq!(history.observe(1, 1005, 1000, 1_200_000), Some(298));
        assert_eq!(history.observe(25, 997, 1000, 2_400_000), Some(298));
        assert_eq!(history.observe(45, 997, 1000, 2_400_000), Some(298));
        assert_eq!(history.observe(46, 997, 1000, 2_400_000), Some(0));
        assert_eq!(history.observe(91, 1000, 1000, 2_400_000), Some(0));
        assert_eq!(history.observe(92, 1010, 1000, 2_400_000), Some(350));
    }

    #[test]
    fn sharp_reversal_can_exit_early_without_an_equity_resize() {
        let mut history = History::default();
        assert_eq!(history.observe(0, 1000, 1000, 1_200_000), None);
        assert_eq!(history.observe(1, 1005, 1000, 1_200_000), Some(298));
        assert_eq!(history.observe(2, 1007, 1000, 2_400_000), Some(298));
        // The first reversal is -40 bp. The next is -47 bp against the new mean.
        assert_eq!(history.observe(3, 997, 1000, 2_400_000), Some(298));
        assert_eq!(history.observe(4, 996, 1000, 2_400_000), Some(0));
    }

    #[test]
    fn no_last_mark_trigger_and_no_spending_of_unfilled_sales() {
        for horizon in [52, 60_000] {
            let mut bot = Reversal::default();
            let mut o = snapshot(50);
            o.ticks_total = horizon;
            for b in &mut o.books {
                b.last = 1006;
            }
            assert!(bot.decide(&o).is_empty());
            o.tick += 1;
            for b in &mut o.books {
                b.last = 1011;
            }
            o.books[0].last = 1000;
            o.account.sellable[0] = 3;
            o.account.buying_power = 1002 * 32;
            assert_eq!(
                bot.decide(&o),
                [
                    Action::ioc(0, Side::Sell, 999, 3),
                    Action::ioc(1, Side::Buy, 1001, 30),
                    Action::ioc(2, Side::Buy, 1001, 2)
                ]
            );
        }
    }

    #[test]
    fn require_two_sides_and_limit_execution_price_and_size() {
        let mut bot = Reversal::default();
        let mut o = snapshot(50);
        assert!(bot.decide(&o).is_empty());
        o.tick += 1;
        for b in &mut o.books {
            b.last = 995;
        }
        o.books[0].asks.clear();
        o.books[1].bids[0].price = 990;
        o.books[2].last = 984;
        o.books[3].mark = 1020;
        o.books[4].bids[0].qty = 4;
        assert_eq!(bot.decide(&o), [Action::ioc(4, Side::Sell, 999, 4)]);
    }
}
