//! Cost is a local signal for trades above the opening inventory. It never
//! changes cash or settlement. The engine charges the actual fee per fill.
use super::*;
use bot_api::Fill;

/// A tagged sell is an IOC. Only the owner and an optional post-run study see
/// the client id. The low bits carry a conservative entry cost in cents.
pub const PROFIT_TAG: u64 = 1 << 63;
const UNIT: i128 = 1_000_000;

#[derive(Default, Clone, Copy)]
pub(super) struct TrendLot {
    /// Signed displacement from the shares held before the first trade.
    net: Qty,
    /// Average cost including buy fees, rounded up at a millionth of a cent.
    average: i128,
    /// Maximum extra shares to keep until the current up-signal ends.
    remaining: Option<Qty>,
}

impl TrendLot {
    pub(super) fn fill(&mut self, f: &Fill) {
        let prior = self.net.max(0);
        self.net += if f.side == Side::Buy { f.qty } else { -f.qty };
        if self.net <= 0 {
            self.average = 0;
        } else if self.net > prior {
            // A buy crossing from underweight first restores the endowment.
            // Only the excess, with its pro-rata share of fees, opens a lot.
            let qty = i128::from(f.qty);
            let unit_cost = i128::from(f.price) * UNIT + (i128::from(f.fee) * UNIT + qty - 1) / qty;
            let total = self.average * i128::from(prior) + unit_cost * i128::from(self.net - prior);
            self.average = (total + i128::from(self.net) - 1) / i128::from(self.net);
        }
    }
}

impl Profile {
    /// Priority goes to ordinary risk and signal exits. On a rising tape trim
    /// half the excess at the personal target and the rest at twice the target.
    /// Repeated observations do not halve the same lot again. No execution is
    /// presumed, even when the visible bid is profitable.
    pub(super) fn take_profit(
        &mut self,
        o: &Observation,
        s: usize,
        ordinary_target: Qty,
    ) -> Option<Proposal> {
        let lot = self.longs.get_mut(s)?;
        if self.state[s].bias != 1 || self.defensive {
            lot.remaining = None;
            return None;
        }
        if o.tick < self.adaptive?.take_profit_from {
            return None;
        }
        let held = o.account.shares[s];
        let extra = held - self.benchmark.as_ref()?[s];
        if extra <= 0 || extra != lot.net || lot.average == 0 {
            return (lot.remaining.is_some() && ordinary_target >= held).then_some(Proposal::Wait);
        }

        // Cancelling our own resting bid cannot supply exit liquidity.
        let own = o
            .open_orders
            .iter()
            .find(|a| a.stock == s && a.side == Side::Buy);
        let bid = o.books[s]
            .bids
            .iter()
            .find(|b| !own.is_some_and(|a| a.price == b.price && a.remaining >= b.qty))
            .map(|b| b.price);
        let cost = ((lot.average + UNIT - 1) / UNIT) as Price;
        let minimum = i128::from(cost) * i128::from(self.profit_threshold);
        if let Some(bid) = bid {
            // Worst-case sell fee, even if each share matches separately.
            let fee = self.minimum.max((bid * self.fee + 9999) / 10000);
            let gain = i128::from(bid - fee - cost) * 10_000;
            if gain >= 2 * minimum {
                lot.remaining = Some(0);
            } else if gain >= minimum && lot.remaining.is_none() {
                lot.remaining = Some(extra / 2);
            }
            if let Some(keep) = lot.remaining {
                let needs = extra - keep;
                if needs > 0 && gain >= minimum && ordinary_target >= held {
                    return Some(Proposal::TakeProfit {
                        bid,
                        quantity: needs,
                        unit_cost: cost,
                    });
                }
            }
        }
        // Protect a completed trim against immediate chasing of the same
        // signal. If the bid vanished, never turn an exit into a fire sale.
        (lot.remaining.is_some() && ordinary_target >= held).then_some(Proposal::Wait)
    }
}
