//! Rotate exposures with strength relative to the contemporaneous five-stock
//! median. A broad move by itself cannot establish a new direction.
use super::Public;
use bot_api::{Action, BookView, Observation, Side, Tick};

fn displacement(book: &BookView) -> i64 {
    // A stale print can be outside the current spread. Project it onto
    // the interval when both quotes exist; otherwise use the last print.
    let reference = match (book.bids.first(), book.asks.first()) {
        (Some(bid), Some(ask)) => book.last.clamp(bid.price, ask.price),
        _ => book.last,
    };
    (reference - book.mark) * 10_000 / book.mark
}

#[derive(Default)]
struct Allocation {
    target: Option<i64>,
    unlocked: Tick,
}

struct Market {
    median: i64,
    threshold: i64,
}

impl Market {
    fn from_scores(mut ranked: [i64; 5]) -> Self {
        ranked.sort_unstable();
        // The inner three names determine dispersion. Exclude both
        // tails before raising the common relative threshold.
        let width = (ranked[3] - ranked[1]).min(200);
        Self {
            median: ranked[2],
            threshold: 25 + width / 2,
        }
    }
}

impl Allocation {
    fn observe(
        &mut self,
        tick: Tick,
        score: i64,
        market: &Market,
        equity: i64,
        mark: i64,
    ) -> Option<i64> {
        let relative = score - market.median;
        if tick >= self.unlocked || relative.abs() >= 55 {
            if relative >= market.threshold && score > 0 && self.target.unwrap_or(0) == 0 {
                self.target = Some((equity / (14 * mark)).min(135));
                self.unlocked = tick + 30;
            } else if relative <= -market.threshold && score < 0 && self.target != Some(0) {
                self.target = Some(0);
                self.unlocked = tick + 30;
            }
        }
        self.target
    }
}

#[derive(Default)]
pub(super) struct Basket {
    stocks: [Allocation; 5],
}

impl Public for Basket {
    fn decide(&mut self, o: &Observation) -> Vec<Action> {
        let scores: [i64; 5] = std::array::from_fn(|i| displacement(&o.books[i]));
        let market = Market::from_scores(scores);
        let mut cash = o.account.buying_power;
        let mut orders = Vec::new();
        for (i, b) in o.books.iter().enumerate() {
            let Some(target) =
                self.stocks[i].observe(o.tick, scores[i], &market, o.account.equity, b.mark)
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
            {
                continue;
            }
            // Reserve costs across the basket before any of these orders fill.
            let reserve = level.price + 1 + level.price * 2 / 10_000;
            let available = if gap > 0 {
                cash / reserve
            } else {
                o.account.sellable[i]
            };
            let size = gap.abs().min(available).min(level.qty).min(12);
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

    fn move_book(o: &mut Observation, i: usize, price: i64) {
        o.books[i].bids[0].price = price - 1;
        o.books[i].asks[0].price = price + 1;
        o.books[i].last = price;
    }

    #[test]
    fn common_move_cancels_and_peer_prices_can_change_the_decision() {
        let mut o = snapshot(50);
        for i in 0..5 {
            move_book(&mut o, i, 1005);
        }
        let mut bot = Basket::default();
        assert!(bot.decide(&o).is_empty());
        o.tick += 1;
        for i in 0..4 {
            move_book(&mut o, i, 1000);
        }
        // The first long allocation is smaller than the 100-share endowment.
        assert_eq!(bot.decide(&o), [Action::ioc(4, Side::Sell, 1004, 12)]);
    }

    #[test]
    fn clamp_outside_prints_but_keep_one_sided_information() {
        let mut o = snapshot(50);
        let b = &mut o.books[0];
        b.last = 990;
        assert_eq!(displacement(b), -10);
        b.bids.clear();
        assert_eq!(displacement(b), -100);
    }

    #[test]
    fn dispersion_uses_inner_prices_and_has_a_cap() {
        let market = Market::from_scores([9900, 28, -1000, -8, 2]);
        assert_eq!((market.median, market.threshold), (2, 43));
        let wide = Market::from_scores([0, -2000, 2000, -120, 180]);
        assert_eq!(wide.threshold, 125);
    }

    #[test]
    fn sign_and_lock_constrain_the_relative_signal() {
        let mut a = Allocation::default();
        let market = |median| Market {
            median,
            threshold: 32,
        };
        assert_eq!(a.observe(0, -1, &market(-80), 1_200_000, 1000), None);
        assert_eq!(a.observe(1, 60, &market(29), 1_200_000, 1000), None);
        assert_eq!(a.observe(2, 60, &market(28), 1_200_000, 1000), Some(85));
        assert_eq!(a.observe(3, 20, &market(99), 1_200_000, 1000), Some(85));
        assert_eq!(a.observe(31, -54, &market(0), 1_200_000, 1000), Some(85));
        assert_eq!(a.observe(32, -32, &market(0), 1_200_000, 1000), Some(0));
        assert_eq!(a.observe(33, 55, &market(0), 2_400_000, 1000), Some(135));
    }

    #[test]
    fn reserve_buys_across_stocks_and_never_spend_unfilled_sales() {
        for horizon in [51, 60_000] {
            let mut o = snapshot(50);
            o.ticks_total = horizon;
            move_book(&mut o, 0, 995);
            move_book(&mut o, 1, 1005);
            move_book(&mut o, 2, 1005);
            o.account.shares[1] = 0;
            o.account.shares[2] = 0;
            o.account.sellable[0] = 2;
            o.books[1].asks[0].qty = 3;
            o.account.buying_power = 1007 * 5;
            assert_eq!(
                Basket::default().decide(&o),
                [
                    Action::ioc(0, Side::Sell, 994, 2),
                    Action::ioc(1, Side::Buy, 1006, 3),
                    Action::ioc(2, Side::Buy, 1006, 2)
                ]
            );
        }
    }

    #[test]
    fn skip_missing_wide_and_outlying_quotes() {
        let mut o = snapshot(50);
        move_book(&mut o, 0, 995);
        move_book(&mut o, 1, 1005);
        move_book(&mut o, 2, 1030);
        o.books[0].bids.clear();
        o.books[1].asks[0].price += 10;
        assert!(Basket::default().decide(&o).is_empty());
    }
}
