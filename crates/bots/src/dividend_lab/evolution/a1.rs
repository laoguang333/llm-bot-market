//! Public trend sleeve. Inventory is measured relative to the first observation.
use super::Public;
use bot_api::{Action, Observation, Side, Tick};

#[derive(Default)]
pub(super) struct Rider {
    last: Option<Tick>,
    opening: [i64; 5],
    fast: [f64; 5],
    slow: [f64; 5],
    state: [i64; 5],
}

impl Public for Rider {
    fn decide(&mut self, o: &Observation) -> Vec<Action> {
        let Some(previous) = self.last.replace(o.tick) else {
            for (i, b) in o.books.iter().enumerate() {
                self.opening[i] = o.account.shares[i];
                self.fast[i] = b.mark as f64;
                self.slow[i] = self.fast[i];
            }
            return vec![];
        };
        // Discount long absences without treating a lone reopening quote
        // as a full uninterrupted run of trades.
        let dt = f64::from((o.tick - previous).min(40));
        let mut best = None;
        let mut largest = 0;
        for (i, b) in o.books.iter().enumerate() {
            let p = b.mark as f64;
            self.fast[i] += (p - self.fast[i]) * dt / (30. + dt);
            self.slow[i] += (p - self.slow[i]) * dt / (200. + dt);
            // Require a full percent to take directional risk. Keep the
            // position until the two averages actually cross.
            let signal = self.fast[i] / self.slow[i] - 1.;
            self.state[i] = if signal > 0.010 {
                1
            } else if signal < -0.010 {
                -1
            } else if signal * self.state[i] as f64 <= 0. {
                0
            } else {
                self.state[i]
            };
            // At most twice opening inventory per stock, never short.
            // Submit one small slice of the largest executable shortfall.
            let target = self.opening[i] * (1 + self.state[i]);
            let gap = target - o.account.shares[i];
            if gap.abs() <= largest {
                continue;
            }
            let (Some(bid), Some(ask)) = (b.bids.first(), b.asks.first()) else {
                continue;
            };
            if ask.price - bid.price > 4 || (b.last - b.mark).abs() > b.mark / 50 {
                continue;
            }
            // Conservative per-share reserve for 2 bps with a 1 cent floor.
            let (side, level, available) = if gap > 0 {
                (
                    Side::Buy,
                    ask,
                    o.account.buying_power / (ask.price + 1 + (ask.price * 2 / 10000)),
                )
            } else {
                (Side::Sell, bid, o.account.sellable[i])
            };
            let q = gap.abs().min(4).min(level.qty).min(available);
            if q > 0 {
                best = Some(Action::ioc(i, side, level.price, q));
                largest = gap.abs();
            }
        }
        best.into_iter().collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_support::observation;
    use bot_api::{Level, Tif};

    fn market(tick: Tick, stock: usize, price: i64) -> Observation {
        let mut o = observation(tick, true);
        o.account.shares = vec![100; 5];
        o.account.sellable = o.account.shares.clone();
        o.books.resize(5, o.books[0].clone());
        o.trades.resize_with(5, Vec::new);
        for (i, book) in o.books.iter_mut().enumerate() {
            let p = if i == stock { price } else { 1000 };
            book.mark = p;
            book.last = p;
            book.bids = vec![Level {
                price: p - 1,
                qty: 12,
            }];
            book.asks = vec![Level {
                price: p + 1,
                qty: 12,
            }];
        }
        o
    }

    #[test]
    fn every_stock_uses_the_same_causal_rule_and_no_end_clock() {
        for stock in 0..5 {
            for (price, side, touch) in [(1100, Side::Buy, 1101), (900, Side::Sell, 899)] {
                let mut rider = Rider::default();
                assert!(rider.decide(&market(0, stock, 1000)).is_empty());
                let mut o = market(20, stock, price);
                o.ticks_total = if stock == 4 { 21 } else { 60000 };
                assert_eq!(rider.decide(&o), [Action::ioc(stock, side, touch, 4)]);
                o.tick += 1;
                o.ticks_total = 60000;
                o.account.shares[stock] = if side == Side::Buy { 200 } else { 0 };
                assert!(rider.decide(&o).is_empty());
            }
        }
    }

    #[test]
    fn only_trade_available_depth_and_funded_quantity() {
        let mut rider = Rider::default();
        rider.decide(&market(0, 0, 1000));
        let mut o = market(30, 1, 1100);
        o.books[1].asks.clear();
        assert!(rider.decide(&o).is_empty());
        let mut o = market(31, 1, 1100);
        o.books[1].asks[0].price += 5;
        assert!(rider.decide(&o).is_empty());
        let mut o = market(32, 1, 1100);
        o.account.buying_power = 1101;
        assert!(rider.decide(&o).is_empty());
        o.tick += 1;
        o.account.buying_power = 2204;
        assert_eq!(rider.decide(&o), [Action::ioc(1, Side::Buy, 1101, 2)]);
        o.tick += 1;
        o.books[1].asks[0].qty = 1;
        assert_eq!(rider.decide(&o), [Action::ioc(1, Side::Buy, 1101, 1)]);
        let mut o = market(80, 1, 850);
        o.account.sellable[1] = 0;
        assert!(rider.decide(&o).is_empty());
        o.tick += 1;
        o.account.sellable[1] = 3;
        assert!(matches!(
            rider.decide(&o).as_slice(),
            [Action::Limit {
                side: Side::Sell,
                qty: 3,
                tif: Tif::Ioc,
                ..
            }]
        ));
    }

    #[test]
    fn flat_marks_and_single_tick_noise_do_not_prompt_trades() {
        let mut rider = Rider::default();
        for tick in 0..500 {
            assert!(rider
                .decide(&market(
                    tick,
                    tick as usize % 5,
                    if tick == 170 { 1015 } else { 1000 }
                ))
                .is_empty());
        }
    }
}
