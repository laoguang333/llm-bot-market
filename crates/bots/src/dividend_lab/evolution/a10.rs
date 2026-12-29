//! Track the execution prices of resting bids and offers separately.
//! A quote counts only after an actual public trade against it.
use super::Public;
use bot_api::{Action, Observation, Side, Tick, Trade};

#[derive(Default)]
struct Cost {
    // Hundredths of one price unit, rounded after each trade.
    price: i64,
    tick: Tick,
}

impl Cost {
    fn record(&mut self, t: &Trade) {
        let n = t.qty.min(40);
        let p = t.price * 100;
        self.price = if self.price == 0 || t.tick - self.tick > 30 {
            p
        } else {
            (self.price * (120 - n) + p * n + 60) / 120
        };
        self.tick = t.tick;
    }
}

#[derive(Default)]
struct Market {
    bid: Cost,
    ask: Cost,
    direction: i64,
    seen: Tick,
}

impl Market {
    fn update(&mut self, tick: Tick, trades: &[Trade]) -> i64 {
        if tick - self.seen > 30 {
            *self = Self::default();
        }
        self.seen = tick;
        for t in trades.iter().filter(|t| tick - t.tick <= 4) {
            let lifting = t.aggressor == Side::Buy;
            let (same, other) = if lifting {
                (&mut self.ask, &self.bid)
            } else {
                (&mut self.bid, &self.ask)
            };
            if other.price > 0 && t.tick - other.tick <= 24 {
                let gap = (100 * t.price - other.price) * 10_000 / other.price;
                // Require aggressive prints to clear the other side's
                // volume-weighted cost by more than a small bounce.
                if gap.abs() >= 35 && lifting == (gap > 0) {
                    self.direction = gap.signum();
                }
            }
            same.record(t);
        }
        self.direction
    }
}

#[derive(Default)]
pub(super) struct Auction {
    stocks: [Market; 5],
}

impl Public for Auction {
    fn decide(&mut self, o: &Observation) -> Vec<Action> {
        let mut cash = o.account.buying_power;
        let mut orders = vec![];
        for (i, b) in o.books.iter().enumerate() {
            let direction = self.stocks[i].update(o.tick, &o.trades[i]);
            let position = o.account.shares[i];
            let target = (o.account.equity / (7 * b.last)).min(210);
            let gap = match direction {
                1 => target - position,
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
            if gap == 0 || ask.price - bid.price > 10 || (p - b.last).abs() * 100 > 2 * b.last {
                continue;
            }
            // Reserve cash for all outstanding requests in this decision.
            let unit = p + 1 + 2 * p / 10_000;
            let available = if buy {
                cash / unit
            } else {
                o.account.sellable[i]
            };
            let size = gap.abs().min(level.qty).min(15).min(available);
            if size > 0 {
                if buy {
                    cash -= size * unit;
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
    const FIRST: Side = Side::Sell;
    const SECOND: Side = Side::Buy;
    const MOVE: i64 = 7;

    fn print(tick: Tick, aggressor: Side, price: i64, qty: i64) -> Trade {
        Trade {
            tick,
            aggressor,
            price,
            qty,
        }
    }

    #[test]
    fn size_weights_are_bounded_and_old_prices_expire() {
        let mut cost = Cost::default();
        cost.record(&print(2, FIRST, 2000, 5));
        cost.record(&print(3, FIRST, 2012, 10));
        assert_eq!(cost.price, 200100);
        cost.record(&print(33, FIRST, 2013, 300));
        assert_eq!(cost.price, 200500);
        cost.record(&print(64, FIRST, 1980, 1));
        assert_eq!(cost.price, 198000);
    }

    #[test]
    fn require_opposite_side_fills_and_a_material_move() {
        let mut m = Market::default();
        assert_eq!(
            m.update(3, &[print(3, FIRST, 2000, 9), print(3, FIRST, 2000, 2)]),
            0
        );
        assert_eq!(m.update(4, &[print(4, SECOND, 2000 + MOVE - 1, 4)]), 0);
        assert_eq!(m.update(5, &[print(5, SECOND, 2000 + MOVE, 3)]), 1);
        assert_eq!(m.update(6, &[print(6, FIRST, 1980, 2)]), -1);
        assert_eq!(m.update(36, &[]), -1);
        assert_eq!(m.update(67, &[]), 0);
    }

    #[test]
    fn respect_tape_and_cost_recency_boundaries() {
        let mut m = Market::default();
        m.update(10, &[print(5, FIRST, 1500, 20), print(6, FIRST, 2000, 10)]);
        assert_eq!(
            (m.bid.price + m.ask.price, m.bid.tick + m.ask.tick),
            (200000, 6)
        );
        assert_eq!(m.update(31, &[print(31, SECOND, 2050, 8)]), 0);
        let mut m = Market::default();
        assert_eq!(m.update(6, &[print(6, FIRST, 2000, 8)]), 0);
        assert_eq!(m.update(30, &[print(30, SECOND, 2050, 8)]), 1);
    }

    fn snapshot() -> Observation {
        let mut o = observation(50, true);
        o.books.resize(5, o.books[0].clone());
        for b in &mut o.books {
            b.last = 1000;
            b.bids = vec![Level {
                price: 998,
                qty: 40,
            }];
            b.asks = vec![Level {
                price: 1002,
                qty: 40,
            }];
        }
        o.trades = vec![vec![]; 5];
        o.account.shares = vec![100; 5];
        o.account.sellable = o.account.shares.clone();
        o.account.buying_power = 600_000;
        o.account.equity = 4_000_000;
        o
    }

    #[test]
    fn identical_books_need_the_right_execution_history() {
        let mut o = snapshot();
        assert!(Auction::default().decide(&o).is_empty());
        o.trades[0] = vec![print(o.tick, FIRST, 990, 8), print(o.tick, SECOND, 1000, 5)];
        o.trades[1] = vec![
            print(o.tick, SECOND, 1010, 8),
            print(o.tick, FIRST, 1000, 5),
        ];
        o.account.sellable[1] = 4;
        o.books[0].asks[0].qty = 7;
        for end in [51, 60_000] {
            o.ticks_total = end;
            assert_eq!(
                Auction::default().decide(&o),
                [
                    Action::ioc(0, Side::Buy, 1002, 7),
                    Action::ioc(1, Side::Sell, 998, 4)
                ]
            );
        }
    }

    #[test]
    fn one_sided_and_expensive_books_defer_orders() {
        let mut o = snapshot();
        let mut a = Auction::default();
        for m in &mut a.stocks {
            m.direction = 1;
            m.seen = o.tick;
        }
        o.books[0].bids.clear();
        o.books[1].asks.clear();
        o.books[2].asks[0].price = 1010;
        o.books[3].asks[0].price = 1021;
        o.books[3].bids[0].price = 1020;
        o.account.shares[4] = 210;
        assert!(a.decide(&o).is_empty());
        o.account.equity = 7 * 1000 * 80;
        // The bid is exactly 2% above the print, while the ask exceeds the band.
        assert_eq!(
            a.decide(&o),
            [
                Action::ioc(3, Side::Sell, 1020, 15),
                Action::ioc(4, Side::Sell, 998, 15)
            ]
        );
    }

    #[test]
    fn reserve_buy_fees_and_do_not_credit_pending_sales() {
        let mut o = snapshot();
        let mut a = Auction::default();
        for m in &mut a.stocks {
            m.direction = 1;
            m.seen = o.tick;
        }
        a.stocks[0].direction = -1;
        o.account.buying_power = 1003 * 17;
        assert_eq!(
            a.decide(&o),
            [
                Action::ioc(0, Side::Sell, 998, 15),
                Action::ioc(1, Side::Buy, 1002, 15),
                Action::ioc(2, Side::Buy, 1002, 2),
            ]
        );
    }
}
