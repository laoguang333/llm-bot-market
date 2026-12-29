//! Detect a directional change across *executable* opposite quotes.
//! The low is the cheapest offer seen while out, the high the best bid
//! seen while invested. A wide spread alone cannot confirm a reversal.
use super::Public;
use bot_api::{Action, Observation, Side};

const TURN_BPS: i64 = 60;
const MAX_SHARES: i64 = 400;

#[derive(Default)]
struct Swing {
    peak_bid: i64,
    trough_ask: Option<i64>,
    target: Option<i64>,
}

impl Swing {
    fn observe(&mut self, bid: i64, ask: i64, equity: i64) -> Option<i64> {
        self.peak_bid = self.peak_bid.max(bid);
        let low = self.trough_ask.unwrap_or(ask).min(ask);
        self.trough_ask = Some(low);
        // Until the first confirmed move, keep the original inventory.
        // Size only at the turn. Avoid continuous rebalancing during a rally.
        if self.target.unwrap_or(0) == 0 && (bid - low) * 10_000 > TURN_BPS * low {
            self.target = Some((equity / (4 * ask)).min(MAX_SHARES));
            self.peak_bid = bid;
        } else if self.target != Some(0)
            && (self.peak_bid - ask) * 10_000 > TURN_BPS * self.peak_bid
        {
            self.target = Some(0);
            self.trough_ask = Some(ask);
        }
        self.target
    }
}

#[derive(Default)]
pub(super) struct Pivot {
    swings: [Swing; 5],
}

impl Public for Pivot {
    fn decide(&mut self, o: &Observation) -> Vec<Action> {
        let mut chosen = None;
        let mut priority = 0;
        for (i, b) in o.books.iter().enumerate() {
            let (Some(bid), Some(ask)) = (b.bids.first(), b.asks.first()) else {
                continue;
            };
            if ask.price - bid.price > 4 || (b.last - b.mark).abs() > b.mark / 50 {
                continue;
            }
            let Some(target) = self.swings[i].observe(bid.price, ask.price, o.account.equity)
            else {
                continue;
            };
            let gap = target - o.account.shares[i];
            // Reserve the minimum fee plus an allowance for proportional fees.
            let (side, level, available) = if gap > 0 {
                (
                    Side::Buy,
                    ask,
                    o.account.buying_power / (ask.price + 1 + ask.price * 2 / 10_000),
                )
            } else {
                (Side::Sell, bid, o.account.sellable[i])
            };
            // Work the largest executable imbalance by value, one touch at a time.
            let qty = gap.abs().min(6).min(level.qty).min(available);
            let weight = gap.abs() * level.price;
            if qty > 0 && weight > priority {
                priority = weight;
                chosen = Some(Action::ioc(i, side, level.price, qty));
            }
        }
        chosen.into_iter().collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_support::observation;
    use bot_api::Level;

    fn quotes(stock: usize, bid: i64, ask: i64) -> Observation {
        let mut o = observation(5, true);
        o.account.equity = 1_200_000;
        o.account.shares = vec![100; 5];
        o.account.sellable = o.account.shares.clone();
        o.books.resize(5, o.books[0].clone());
        o.trades.resize_with(5, Vec::new);
        for (i, b) in o.books.iter_mut().enumerate() {
            let (p, q) = if i == stock { (bid, ask) } else { (999, 1000) };
            b.bids = vec![Level { price: p, qty: 9 }];
            b.asks = vec![Level { price: q, qty: 9 }];
            b.mark = 1000;
            b.last = 1000;
        }
        o
    }

    #[test]
    fn both_turns_cross_the_spread_and_reset_the_opposite_anchor() {
        let mut s = Swing::default();
        assert_eq!(s.observe(999, 1000, 1_200_000), None);
        // Exact 60 bps and a higher offer alone are not confirmation.
        assert_eq!(s.observe(1006, 1009, 1_200_000), None);
        assert_eq!(s.observe(1007, 1008, 1_200_000), Some(297));
        assert_eq!(s.observe(1100, 1101, 2_400_000), Some(297));
        assert_eq!(s.observe(1090, 1094, 2_400_000), Some(297));
        assert_eq!(s.observe(1092, 1093, 2_400_000), Some(0));
        assert_eq!(s.observe(1094, 1095, 2_400_000), Some(0));
        assert_eq!(s.observe(1100, 1101, 2_400_000), Some(MAX_SHARES));
        assert_eq!(s.observe(1100, 1101, 2_400_000), Some(MAX_SHARES));
    }

    #[test]
    fn quotes_can_trigger_on_every_stock_with_a_flat_mark_and_no_terminal_cue() {
        for i in 0..5 {
            let mut bot = Pivot::default();
            assert!(bot.decide(&quotes(i, 999, 1000)).is_empty());
            let mut buy = quotes(i, 1010, 1011);
            buy.tick = 6;
            buy.ticks_total = if i == 0 { 7 } else { 60_000 };
            assert_eq!(bot.decide(&buy), [Action::ioc(i, Side::Buy, 1011, 6)]);
            let mut sell = quotes(i, 999, 1000);
            sell.tick = 7;
            sell.account.sellable[i] = 2;
            assert_eq!(bot.decide(&sell), [Action::ioc(i, Side::Sell, 999, 2)]);
        }
    }

    #[test]
    fn ignore_broken_books_and_honor_cash_and_visible_liquidity() {
        let mut bot = Pivot::default();
        let mut invalid = quotes(3, 900, 901);
        invalid.books[3].bids.clear();
        assert!(bot.decide(&invalid).is_empty());
        assert!(bot.decide(&quotes(3, 900, 905)).is_empty());
        invalid = quotes(3, 900, 901);
        invalid.books[3].last = 900;
        assert!(bot.decide(&invalid).is_empty());
        assert!(bot.decide(&quotes(3, 999, 1000)).is_empty());
        let mut buy = quotes(3, 1010, 1011);
        buy.account.buying_power = 1011;
        assert!(bot.decide(&buy).is_empty());
        buy.account.buying_power = 3040;
        assert_eq!(bot.decide(&buy), [Action::ioc(3, Side::Buy, 1011, 3)]);
        buy.books[3].asks[0].qty = 1;
        assert_eq!(bot.decide(&buy), [Action::ioc(3, Side::Buy, 1011, 1)]);
    }
}
