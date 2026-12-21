//! Execution uses the agent's own remaining time and observable liquidity.
use super::*;
use crate::dividend_lab::activity::Budget;

impl Profile {
    pub(super) fn bilateral(&self) -> bool {
        self.style == Spread && self.adaptive.is_some_and(|x| x.two_sided)
    }

    /// A maker has real inventory and never crosses the observed book. A new
    /// quote can still execute on arrival if the market moved in the meantime.
    pub(super) fn maker(&self, o: &Observation, s: usize, initial: Qty) -> Proposal {
        let b = &o.books[s];
        let x = self.state[s];
        let band = (initial / 2).max(1);
        let inventory = (o.account.shares[s] - initial) as f64 / band as f64;
        // Keep half-cent midpoints. Integer truncation would systematically
        // move quotes down when the spread is one cent.
        let touch = match (b.best_bid(), b.best_ask()) {
            (Some(bid), Some(ask)) => 0.5 * (bid + ask) as f64,
            _ => b.mark as f64,
        };
        let center = 0.55 * touch + 0.30 * b.mark as f64 + 0.15 * x.fast;
        let mid = center * (1. - 0.004 * inventory.clamp(-1., 1.));
        let fee = self
            .minimum
            .max((self.fee * mid.ceil() as i64 + 9999) / 10_000);
        let deviation = (touch - x.fast).abs().min(center * 0.04);
        let half = (mid * f64::from(self.stats.entry_bps) / 30_000.).max(fee as f64 + 0.5)
            + 0.18 * deviation;
        let bid = ((mid - half).floor() as Price).min(b.best_ask().unwrap_or(100_000_001) - 1);
        let ask = ((mid + half).ceil() as Price).max(b.best_bid().unwrap_or(0) + 1);
        Proposal::Both {
            bid,
            ask,
            band: if self.defensive { 0 } else { band },
        }
    }

    /// Reserve is a willingness bound. A patient order starts at the near
    /// touch and may cross towards the end of this specific, non-renewing plan.
    pub(in crate::dividend_lab) fn stage(
        &self,
        o: &Observation,
        s: usize,
        budget: Budget,
        plan: Option<Intent>,
        proposal: Proposal,
    ) -> Proposal {
        let Proposal::Limit(side, bound, qty) = proposal else {
            return proposal;
        };
        if !self.adaptive.is_some_and(|x| x.patient) || self.style == Spread || self.defensive {
            return proposal;
        }
        let book = &o.books[s];
        let buy = side == Side::Buy;
        let (same, opposite) = if buy {
            (book.best_bid(), book.best_ask())
        } else {
            (book.best_ask(), book.best_bid())
        };
        let prior = plan.filter(|p| p.side == side);
        let waited = prior.map_or(0, |p| o.tick.saturating_sub(p.started));
        let left = prior.map_or(budget.left, |p| p.until.saturating_sub(o.tick));
        let delay = if matches!(self.style, Trend | Flow) {
            1
        } else {
            1 + (self.span / 100).min(2)
        };
        let step = 1 + i64::from(waited.min(4));
        let desired = if let Some(touch) = opposite {
            let surplus = if buy { bound - touch } else { touch - bound };
            let favorable = 10_000 * surplus >= touch * i64::from(self.stats.entry_bps);
            if left <= 1 || waited >= delay || favorable {
                touch
            } else if buy {
                (touch - 1).min(same.unwrap_or(book.last) + step)
            } else {
                (touch + 1).max(same.unwrap_or(book.last) - step)
            }
        } else {
            // There is no immediately executable price. Improve the near side
            // by a few ticks, instead of publishing the whole concession.
            let anchor = (book.last * 2 + book.mark + 1) / 3;
            let quote = same.unwrap_or(anchor);
            let near = if buy { quote + step } else { quote - step };
            near.clamp(anchor - step, anchor + step)
        };
        let p = if buy {
            bound.min(desired)
        } else {
            bound.max(desired)
        };
        if (1..=100_000_000).contains(&p) {
            Proposal::Limit(side, p, qty)
        } else {
            Proposal::Wait
        }
    }
}
