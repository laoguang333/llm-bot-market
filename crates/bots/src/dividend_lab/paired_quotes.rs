//! Keep both prices working without privileges or synthetic liquidity.
use super::*;

impl Learner {
    fn maker_target(&self, asset: &Belief) -> Qty {
        self.profile
            .as_ref()
            .map_or(asset.initial, |p| p.neutral_inventory(asset.initial))
    }

    fn reserve_per_share(&self, price: Price) -> Money {
        price + self.min_fee.max((price * self.fee + 9999) / 10000)
    }

    /// Keep enough capacity to bid in the other books the maker can still buy.
    /// Existing bids have already been deducted from cash. Use a visible bid
    /// (or the mark on an empty side) to estimate the unquoted books only.
    fn funded_bid_lot(&self, o: &Observation, s: usize, bid: Price, cash: Money) -> Qty {
        let unit = self.reserve_per_share(bid);
        let available = self.lot.min(cash / unit);
        if !self.maker_budget || available <= 1 {
            return available;
        }
        let mut basket = unit;
        for (j, (asset, book)) in self.assets.iter().zip(&o.books).enumerate() {
            if j == s
                || o.open_orders
                    .iter()
                    .any(|a| a.stock == j && a.side == Side::Buy)
            {
                continue;
            }
            let estimate = book.best_bid().unwrap_or(book.mark).max(1);
            let cap = asset.limit(o.account.equity, estimate, self.assets.len(), self.capital);
            let neutral = self.maker_target(asset);
            let band = self
                .profile
                .as_ref()
                .filter(|p| p.guard_quotes)
                .map_or_else(|| (neutral / 5).max(1), |p| p.quote_band(neutral));
            let upper = (neutral + band).min(cap);
            if o.account.shares[j] < upper {
                basket += self.reserve_per_share(estimate);
            }
        }
        // A fractional basket must not keep a cash-poor maker out of all
        // five books. One share is still subject to the actual cash limit.
        available.min((cash / basket).max(1))
    }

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
        let initial = self.maker_target(&self.assets[s]);
        let position = o.account.shares[s];
        let released = old_bid.map_or(0, |a| a.remaining * self.reserve_per_share(a.price));
        let cash = (Self::cash_after_cancel(o, released) - self.redemption.unwrap_or(0)).max(0);
        let available = o.account.sellable[s] + old_ask.map_or(0, |a| a.remaining);
        let bid_qty = if (1..=100_000_000).contains(&bid) && bid < ask {
            let cap = self.assets[s].limit(o.account.equity, bid, self.assets.len(), self.capital);
            let room = (initial + band).min(cap) - position;
            if room <= 0 {
                0
            } else if band == 0 {
                // A defensive decision only reduces the existing deviation.
                self.lot.min(room).min(cash / self.reserve_per_share(bid))
            } else {
                room.min(self.funded_bid_lot(o, s, bid, cash))
            }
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
