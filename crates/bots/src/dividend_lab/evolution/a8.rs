//! Follow an impulse in successive transaction returns. Work the inventory
//! gap at most one visible level at a time.
use super::Public;
use bot_api::{Action, Observation, Side, Tick, Trade};

#[derive(Default)]
struct Impulse {
    last: i64,
    score: i64,
    sampled: Tick,
    direction: i64,
}

impl Impulse {
    fn observe(&mut self, tick: Tick, trades: &[Trade]) -> i64 {
        let age = tick - self.sampled;
        if age > 24 {
            *self = Self::default();
        }
        self.sampled = tick;
        self.score = self.score * 9 / (9 + i64::from(age));
        // Process each fresh print once. Bound both single jumps and the
        // accumulated signal so a reversal can displace an old move.
        for t in trades {
            if tick - t.tick > 4 {
                continue;
            }
            if self.last > 0 {
                let step = (t.price - self.last) * 10_000 / self.last;
                self.score = (self.score + step.clamp(-35, 35)).clamp(-100, 100);
            }
            self.last = t.price;
        }
        if self.score.abs() >= 32 {
            self.direction = self.score.signum();
        }
        self.score
    }
}

#[derive(Default)]
pub(super) struct Dealer {
    signals: [Impulse; 5],
}

impl Public for Dealer {
    fn decide(&mut self, o: &Observation) -> Vec<Action> {
        let mut cash = o.account.buying_power;
        let mut orders = Vec::new();
        for (i, b) in o.books.iter().enumerate() {
            let signal = &mut self.signals[i];
            let score = signal.observe(o.tick, &o.trades[i]);
            let position = o.account.shares[i];
            // Revalue the inventory target every decision. The last price
            // determines its scale. It cannot select the side by itself.
            let gap = match signal.direction {
                1 => (o.account.equity / (11 * b.last)).min(145) - position,
                -1 => -position,
                _ => 0,
            };
            let buy = gap > 0;
            let (Some(bid), Some(ask)) = (b.bids.first(), b.asks.first()) else {
                continue;
            };
            let (side, level) = if buy {
                (Side::Buy, ask)
            } else {
                (Side::Sell, bid)
            };
            let p = level.price;
            if gap == 0
                || score * gap.signum() < 0
                || ask.price - bid.price > 10
                || (p - b.last).abs() * 100 > 2 * b.last
            {
                continue;
            }
            let unit = p + 1 + 2 * p / 10_000;
            let available = if buy {
                cash / unit
            } else {
                o.account.sellable[i]
            };
            let size = gap.abs().min(available).min(15).min(level.qty);
            if size > 0 {
                if buy {
                    cash -= unit * size;
                }
                orders.push(Action::ioc(i, side, p, size));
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

    fn print(tick: Tick, price: i64) -> Trade {
        Trade {
            tick,
            price,
            qty: 4,
            aggressor: Side::Buy,
        }
    }

    fn snapshot() -> Observation {
        let mut o = observation(50, true);
        o.account.shares = vec![100; 5];
        o.account.sellable = o.account.shares.clone();
        o.account.equity = 2_400_000;
        o.account.buying_power = 600_000;
        o.books.resize(5, o.books[0].clone());
        o.trades = vec![vec![]; 5];
        for b in &mut o.books {
            b.bids = vec![Level {
                price: 998,
                qty: 30,
            }];
            b.asks = vec![Level {
                price: 1002,
                qty: 30,
            }];
            b.mark = 1000;
            b.last = 1000;
        }
        o
    }

    #[test]
    fn decay_clipping_and_breaks() {
        let mut signal = Impulse::default();
        assert_eq!(signal.observe(50, &[print(45, 960), print(50, 1000)]), 0);
        assert_eq!(signal.observe(51, &[print(51, 1010)]), 35);
        assert_eq!(signal.observe(60, &[]), 17);
        assert_eq!(signal.observe(61, &[print(61, 990)]), -20);
        assert_eq!(signal.observe(90, &[print(90, 1050)]), 0);
        assert_eq!(
            signal.observe(91, &[print(91, 1060), print(91, 1070), print(91, 1080)]),
            100
        );
    }

    #[test]
    fn strong_prints_update_a_persistent_direction() {
        let mut signal = Impulse::default();
        signal.observe(50, &[print(49, 995), print(50, 1000)]);
        assert_eq!(signal.direction, 1);
        signal.observe(54, &[]);
        assert_eq!(signal.direction, 1);
        signal.observe(55, &[print(55, 995), print(55, 990), print(55, 985)]);
        assert_eq!(signal.direction, -1);
        signal.observe(85, &[]);
        assert_eq!(signal.direction, 0);
    }

    #[test]
    fn a_single_impulse_never_sweeps_or_crosses_a_wide_book() {
        let mut o = snapshot();
        for i in 0..4 {
            o.trades[i] = vec![print(49, 995), print(50, 1000)];
        }
        o.books[0].asks[0].qty = 3;
        o.books[1].bids.clear();
        o.books[2].asks[0].price = 1010;
        o.books[3].asks[0].price = 1021;
        o.books[3].bids[0].price = 1018;
        assert_eq!(
            Dealer::default().decide(&o),
            [Action::ioc(0, Side::Buy, 1002, 3)]
        );
    }

    #[test]
    fn tape_drives_orders_without_mark_or_horizon_signal() {
        for horizon in [51, 60_000] {
            let mut o = snapshot();
            o.ticks_total = horizon;
            o.books[0].mark = if horizon == 51 { 1050 } else { 950 };
            o.trades[0] = vec![print(49, 995), print(50, 1000)];
            o.trades[1] = vec![print(49, 1005), print(50, 1000)];
            o.trades[2] = vec![print(49, 999), print(50, 1000)];
            o.account.sellable[1] = 3;
            assert_eq!(
                Dealer::default().decide(&o),
                [
                    Action::ioc(0, Side::Buy, 1002, 15),
                    Action::ioc(1, Side::Sell, 998, 3),
                ]
            );
        }
    }

    #[test]
    fn cap_new_bids_and_do_not_count_pending_sales() {
        let mut o = snapshot();
        o.account.buying_power = 1003 * (15 + 2);
        o.trades[0] = vec![print(49, 1005), print(50, 1000)];
        for i in 1..5 {
            o.trades[i] = vec![print(49, 995), print(50, 1000)];
        }
        o.account.shares[1] = (o.account.equity / (11 * 1000)).min(145);
        assert_eq!(
            Dealer::default().decide(&o),
            [
                Action::ioc(0, Side::Sell, 998, 15),
                Action::ioc(2, Side::Buy, 1002, 15),
                Action::ioc(3, Side::Buy, 1002, 2),
            ]
        );
    }
}
