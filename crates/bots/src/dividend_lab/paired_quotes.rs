//! Keep both prices working without privileges or synthetic liquidity.
use super::*;

impl Learner {
    pub(super) fn paired_quotes(
        &self,
        o: &Observation,
        s: usize,
        bid: Price,
        ask: Price,
        band: Qty,
    ) -> (Vec<Action>, bool, bool) {
        let mut actions = Vec::new();
        let mut slots = self.max_orders.saturating_sub(o.open_orders.len());
        let old_bid = o
            .open_orders
            .iter()
            .find(|a| a.stock == s && a.side == Side::Buy);
        let old_ask = o
            .open_orders
            .iter()
            .find(|a| a.stock == s && a.side == Side::Sell);
        let initial = self.assets[s].initial;
        let position = o.account.shares[s];
        let reserve = |p: Price| p + self.min_fee.max((p * self.fee + 9999) / 10000);
        let released = old_bid.map_or(0, |a| a.remaining * reserve(a.price));
        let cash = (o.account.cash - (o.account.reserved_buy - released).max(0)).max(0);
        let available = o.account.sellable[s] + old_ask.map_or(0, |a| a.remaining);
        let bid_qty = if (1..=100_000_000).contains(&bid) && bid < ask {
            let cap = self.assets[s].limit(o.account.equity, bid, self.assets.len(), self.capital);
            self.lot
                .min((initial + band).min(cap) - position)
                .min(cash.min(o.account.buying_power + released) / reserve(bid))
        } else {
            0
        };
        let ask_qty = if (1..=100_000_000).contains(&ask) && bid < ask {
            self.lot
                .min(position - (initial - band).max(0))
                .min(available)
        } else {
            0
        };
        let requests = [
            (Side::Buy, bid, bid_qty, old_bid),
            (Side::Sell, ask, ask_qty, old_ask),
        ];
        let mut live = [false; 2];
        for (i, (_, price, qty, old)) in requests.iter().enumerate() {
            if let Some(order) = old {
                if order.price == *price && order.remaining <= *qty {
                    live[i] = true;
                } else {
                    // Remove stale quotes before either new side can cross.
                    actions.push(Action::Cancel {
                        order_id: order.order_id,
                    });
                    slots += 1;
                }
            }
        }
        // If slots are scarce, prioritise reducing the inventory deviation.
        let first = usize::from(position > initial);
        for i in [first, 1 - first] {
            let (side, price, qty, _) = requests[i];
            if !live[i] && qty > 0 && slots > 0 && actions.len() < self.max_actions {
                actions.push(Action::limit(s, side, price, qty));
                live[i] = true;
                slots -= 1;
            }
        }
        (actions, live[0], live[1])
    }
}
