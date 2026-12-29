//! Learn conditional returns from completed, non-overlapping observations.
//! The five instruments share a table within one account only.
use super::Public;
use bot_api::{Action, BookView, Observation, Side, Tick};

#[derive(Clone, Copy)]
struct Sample {
    tick: Tick,
    bucket: usize,
    price: i64,
}

#[derive(Default)]
struct Estimate {
    sum: i64,
    count: i64,
}

impl Estimate {
    fn update(&mut self, change: i64) {
        if self.count >= 64 {
            self.sum /= 2;
            self.count /= 2;
        }
        self.sum += change.clamp(-150, 150);
        self.count += 1;
    }

    fn forecast(&self) -> i64 {
        // Eight zero-return observations shrink sparse estimates toward zero.
        self.sum / (self.count + 8)
    }
}

// Return the state index and the signed last-to-mark offset in basis points.
fn state(book: &BookView) -> (usize, i64) {
    let price = book.last;
    let offset = (price - book.mark) * 10_000 / book.mark;
    let band = [-50, -22, -7, 8, 23, 51].partition_point(|&x| x <= offset);
    let bids: i64 = book.bids.iter().map(|x| x.qty).sum();
    let asks: i64 = book.asks.iter().map(|x| x.qty).sum();
    let imbalance = if bids > asks * 2 {
        2
    } else if asks > bids * 2 {
        0
    } else {
        1
    };
    (3 * band + imbalance, offset)
}

#[derive(Default)]
struct Instrument {
    pending: Option<Sample>,
    direction: i64,
}

impl Instrument {
    fn observe(&mut self, table: &mut [Estimate; 21], tick: Tick, book: &BookView) -> i64 {
        if let Some(old) = self.pending {
            let age = tick - old.tick;
            if age >= 8 {
                // Only the earlier state receives the now-visible return.
                if age <= 16 {
                    table[old.bucket].update((book.last - old.price) * 10_000 / old.price);
                } else {
                    self.direction = 0;
                }
                self.pending = None;
            }
        }
        let (bucket, offset) = state(book);
        self.pending.get_or_insert(Sample {
            tick,
            bucket,
            price: book.last,
        });
        let estimate = table[bucket].forecast();
        // A move changes our target only if similar past states continued.
        if offset.abs() >= 20 && estimate * offset.signum() >= 6 {
            self.direction = estimate.signum();
        }
        self.direction
    }
}

#[derive(Default)]
pub(super) struct Reader {
    table: [Estimate; 21],
    stocks: [Instrument; 5],
}

impl Public for Reader {
    fn decide(&mut self, o: &Observation) -> Vec<Action> {
        let mut cash = o.account.buying_power;
        let mut orders = Vec::new();
        for (i, b) in o.books.iter().enumerate() {
            let direction = self.stocks[i].observe(&mut self.table, o.tick, b);
            let position = o.account.shares[i];
            let gap = match direction {
                1 => (o.account.equity / (8 * b.last)).min(270) - position,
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
            b.last = 1000;
            b.mark = 1000;
        }
        o
    }

    #[test]
    fn classify_both_levels_and_do_not_guess_a_direction() {
        let mut o = snapshot();
        let b = &mut o.books[0];
        assert_eq!(state(b), (10, 0));
        b.bids.push(Level {
            price: 997,
            qty: 30,
        });
        assert_eq!(state(b).0, 10);
        b.bids[1].qty += 1;
        assert_eq!(state(b).0, 11);
        b.bids.clear();
        assert_eq!(state(b).0, 9);
        b.last = 975;
        assert_eq!(state(b).0, 0);
        b.asks.clear();
        assert_eq!(state(b).0, 1);
        assert!(Reader::default().decide(&o).is_empty());
    }

    #[test]
    fn only_completed_windows_update_the_original_bucket() {
        let mut r = Reader::default();
        let mut b = snapshot().books.remove(0);
        b.mark = 997;
        let stock = &mut r.stocks[0];
        assert_eq!(stock.observe(&mut r.table, 10, &b), 0);
        b.last = 1010;
        b.bids[0].price = 1009;
        b.asks[0].price = 1011;
        assert_eq!(stock.observe(&mut r.table, 17, &b), 0);
        assert!(r.table.iter().all(|e| e.count == 0));
        assert_eq!(stock.observe(&mut r.table, 18, &b), 0);
        assert_eq!(r.table[16].count, 1);
        assert_eq!(r.table[16].forecast(), 11);
        assert_eq!(r.table[state(&b).0].count, 0);
        assert_eq!(stock.pending.unwrap().tick, 18);
        // Another stock in this account can use a completed observation.
        let mut original = snapshot().books.remove(0);
        original.mark = 997;
        assert_eq!(r.stocks[1].observe(&mut r.table, 18, &original), 1);
        assert_eq!(Reader::default().table[16].forecast(), 0);
    }

    #[test]
    fn gap_discards_stale_label_and_resets_direction() {
        let mut r = Reader::default();
        let mut b = snapshot().books.remove(0);
        b.mark = 997;
        r.table[16].update(150);
        assert_eq!(r.stocks[0].observe(&mut r.table, 5, &b), 1);
        b.mark = 980;
        assert_eq!(r.stocks[0].observe(&mut r.table, 21, &b), 1);
        assert_eq!(r.table[16].count, 2);
        assert_eq!(r.stocks[0].observe(&mut r.table, 38, &b), 0);
        assert_eq!(r.table[state(&b).0].count, 0);
    }

    #[test]
    fn outliers_and_old_evidence_are_bounded() {
        let mut e = Estimate::default();
        for _ in 0..64 {
            e.update(-300);
        }
        assert_eq!((e.sum, e.count), (-9600, 64));
        e.update(400);
        assert_eq!((e.sum, e.count, e.forecast()), (-4650, 33, -113));
    }

    #[test]
    fn a_large_move_alone_does_not_set_the_target() {
        let mut b = snapshot().books.remove(0);
        b.mark = 997;
        let mut r = Reader::default();
        let key = state(&b).0;
        r.table[key].update(-150);
        assert_eq!(r.stocks[0].observe(&mut r.table, 10, &b), 0);
        r.table[key].update(150);
        r.table[key].update(65);
        assert_eq!(r.table[key].forecast(), 5);
        assert_eq!(r.stocks[0].observe(&mut r.table, 11, &b), 0);
        r.table[key].update(7);
        assert_eq!(r.table[key].forecast(), 6);
        assert_eq!(r.stocks[0].observe(&mut r.table, 12, &b), 1);
    }

    #[test]
    fn orders_require_matching_direction_and_price_offset() {
        let mut o = snapshot();
        o.books[0].asks[0].qty = 14;
        o.books[1].asks.clear();
        o.books[2].asks[0].price = 1012;
        o.books[3].asks[0].price = 1021;
        o.books[3].bids[0].price = 1018;
        o.account.shares[4] = (o.account.equity / (8 * 1000)).min(270);
        let mut r = Reader::default();
        for e in &mut r.table {
            e.update(150);
        }
        assert!(r.decide(&o).is_empty());
        o.books[0].mark = 1003;
        assert!(r.decide(&o).is_empty());
        for horizon in [51, 60_000] {
            o.ticks_total = horizon;
            let mut r = Reader::default();
            for b in &mut o.books {
                b.mark = 997;
            }
            for e in &mut r.table {
                e.update(150);
            }
            assert_eq!(r.decide(&o), [Action::ioc(0, Side::Buy, 1002, 14)]);
            let mut r = Reader::default();
            for b in &mut o.books {
                b.mark = 1003;
            }
            for e in &mut r.table {
                e.update(-150);
            }
            o.account.sellable = vec![3, 0, 0, 0, 0];
            assert_eq!(r.decide(&o), [Action::ioc(0, Side::Sell, 998, 3)]);
        }
    }

    #[test]
    fn do_not_spend_sale_proceeds_or_exceed_shared_buying_power() {
        let mut o = snapshot();
        o.account.buying_power = 1003 * 17;
        for b in &mut o.books {
            b.mark = 997;
        }
        o.books[0].mark = 1003;
        let mut r = Reader::default();
        r.table[state(&o.books[0]).0].update(-150);
        r.table[16].update(150);
        assert_eq!(
            r.decide(&o),
            [
                Action::ioc(0, Side::Sell, 998, 15),
                Action::ioc(1, Side::Buy, 1002, 15),
                Action::ioc(2, Side::Buy, 1002, 2),
            ]
        );
    }
}
