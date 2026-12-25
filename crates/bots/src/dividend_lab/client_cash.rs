//! Only a trading desk that actually manages investor capital can face this call.
use super::*;

impl Learner {
    /// Work down the largest liquid holding one ordinary lot at a time. A bid
    /// can disappear; only real proceeds are available at the next settlement.
    pub(super) fn prepare_redemption(
        &self,
        o: &Observation,
        cursor: usize,
    ) -> (usize, Vec<Action>) {
        if !o.open_orders.is_empty() {
            return (cursor, vec![Action::CancelAll { stock: None }]);
        }
        let short = self.redemption.unwrap_or(0) - o.account.cash;
        if short <= 0 {
            return (cursor, Vec::new());
        }
        let best = o
            .books
            .iter()
            .enumerate()
            .filter_map(|(s, b)| {
                let bid = b.bids.first()?;
                let q = o.account.sellable[s];
                // Avoid sweeping a thin book or using the last mark as a fake bid.
                if q <= 0 || bid.qty <= 0 || bid.price * 100 < b.mark * 98 {
                    return None;
                }
                let net = bid.price - self.min_fee.max((bid.price * self.fee + 9999) / 10000);
                if net <= 0 {
                    return None;
                }
                let need = 1 + (short - 1) / net;
                let qty = q.min(need).min(self.lot).min((bid.qty / 3).max(1));
                Some((q * bid.price, s, bid.price, qty))
            })
            .max_by_key(|r| r.0);
        let Some((_, s, price, qty)) = best else {
            return (cursor, Vec::new());
        };
        (
            s,
            vec![Action::Limit {
                stock: s,
                side: Side::Sell,
                price,
                qty,
                tif: Tif::Ioc,
                cid: 0,
            }],
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::news_test_support::{observation, start};

    #[test]
    fn principal_limits_plain_and_two_sided_bids_and_never_creates_a_sale() {
        let mut trader = Learner::new(&start(), None);
        let mut o = observation(8, true);
        trader.redemption = Some(o.account.cash - 8);
        let (actions, _) = trader.quote(&o, 0, None, Proposal::Limit(Side::Buy, 9900, 3));
        assert!(actions.is_empty());
        let (_, bid, ask) = trader.paired_quotes(&o, 0, 9900, 10100, 3);
        assert!(!bid && ask);
        trader.redemption = Some(o.account.cash + 12_000);
        o.books[0].bids[0].price = 9400;
        o.books[1].bids.clear();
        assert!(trader.prepare_redemption(&o, 0).1.is_empty());
        o.books[0].bids[0].price = 9990;
        o.books[0].bids[0].qty = 60;
        o.open_orders.push(bot_api::OpenOrder {
            order_id: 3,
            stock: 1,
            side: Side::Buy,
            price: 9500,
            remaining: 2,
            placed_tick: 7,
        });
        assert_eq!(
            trader.prepare_redemption(&o, 0).1,
            [Action::CancelAll { stock: None }]
        );
        o.open_orders.clear();
        assert!(matches!(
            trader.prepare_redemption(&o, 0).1.as_slice(),
            [Action::Limit {
                stock: 0,
                side: Side::Sell,
                price: 9990,
                qty: 2,
                tif: Tif::Ioc,
                ..
            }]
        ));
        o.account.sellable[0] = 1;
        assert!(matches!(
            trader.prepare_redemption(&o, 0).1.as_slice(),
            [Action::Limit { qty: 1, .. }]
        ));
    }
}
