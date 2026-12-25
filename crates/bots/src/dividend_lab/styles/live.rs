//! Directional policies used in the current five-stock market. All distances
//! are in basis points. The opening inventory and the account's own quotes
//! are not evidence of outside demand.
use super::*;

pub(super) fn outside_depth(o: &Observation, s: usize, mut bid: f64, mut ask: f64) -> (f64, f64) {
    let b = &o.books[s];
    for order in o.open_orders.iter().filter(|x| x.stock == s) {
        let (levels, depth) = match order.side {
            Side::Buy => (&b.bids, &mut bid),
            Side::Sell => (&b.asks, &mut ask),
        };
        if levels.iter().any(|l| l.price == order.price) {
            *depth = (*depth - order.remaining as f64).max(0.);
        }
    }
    (bid, ask)
}

impl Profile {
    pub(super) fn fee_at(&self, price: Price) -> Price {
        self.minimum.max((price * self.fee + 9999) / 10_000)
    }

    /// Expected personal dividends net of the holding hurdle. An expired
    /// contract cannot justify a premium, even before the next revaluation.
    pub(super) fn carry_edge(&self, s: usize) -> f64 {
        let net = self.state[s].income;
        if self.rights & (1 << s) == 0 {
            net.min(0.)
        } else {
            net
        }
    }

    pub(super) fn live_score(&self, s: usize, entry: f64) -> f64 {
        let x = self.state[s];
        let gap = x.gap();
        let trend = x.trend();
        let flow = 0.6 * x.flow_avg + 0.4 * x.flow;
        match self.style {
            Carry => {
                // Losing a contract erases positive income, not the option
                // to buy a sufficiently discounted asset for resale.
                let income = self.carry_edge(s);
                // A transient premium can trim a profitable contract, but
                // income investors do not short the entire revaluation.
                let resale = 0.18 * gap;
                income
                    + if income > entry {
                        resale.max(-0.5 * income)
                    } else {
                        resale
                    }
            }
            Rotation => {
                // Near ties do not deserve a full portfolio switch. Cap
                // momentum so one print cannot outrank persistent income.
                let quality =
                    |a: Signal| a.income + 0.30 * a.trend().clamp(-3. * entry, 3. * entry);
                let here = quality(x);
                let rank = self
                    .state
                    .iter()
                    .map(|&peer| ((here - quality(peer)) / entry).clamp(-1., 1.))
                    .sum::<f64>()
                    / self.state.len() as f64;
                let value = 200. * rank + 0.35 * here;
                if self.rights & (1 << s) == 0 {
                    value.min(0.)
                } else {
                    value
                }
            }
            Discount => {
                // The core prices the private contract separately. Only the
                // shorter resale position responds to the public discount.
                if self.confirm_value {
                    0.60 * gap + 0.38 * trend + 22. * x.flow_avg
                } else {
                    gap + 0.25 * trend
                }
            }
            Trend => {
                let recent = 10_000. * (x.spot / x.fast - 1.);
                let strength = if self.stats.short_trend == Some(true) {
                    0.65 * trend + 0.35 * recent + 34. * flow
                } else {
                    trend + 18. * x.flow_avg
                };
                // A single vertical move through a thin book is a poor
                // place to add to a trend that the tape no longer supports.
                if recent.abs() > 3. * entry && strength * x.tape <= 0. {
                    strength.clamp(-0.8 * entry, 0.8 * entry)
                } else {
                    strength
                }
            }
            Fade => {
                if self.confirm_value {
                    0.75 * gap + 0.45 * trend + 32. * x.flow_avg
                } else {
                    gap + 0.20 * trend
                }
            }
            Flow => {
                // Size behind a persistent imbalance in actual prints.
                // Displayed size by itself gives no license to cross.
                if x.tape * x.flow_avg <= 0. || x.flow * x.flow_avg < 0. {
                    // A single opposite print cannot both liquidate the
                    // position and initiate a reversal on the next print.
                    return if x.flow_avg * f64::from(x.bias) > 0. {
                        (90. * x.flow_avg).clamp(-0.9 * entry, 0.9 * entry)
                    } else {
                        0.
                    };
                }
                110. * x.flow_avg + 25. * x.tape + 0.10 * trend.clamp(-2. * entry, 2. * entry)
            }
            _ => unreachable!("not a live directional style"),
        }
    }

    /// Refuse to pay both the spread and two fees for an edge smaller than
    /// the round trip. Working a passive limit is still possible. Liquidation,
    /// restoring the core and risk reduction keep their original priority.
    pub(super) fn passive_bound(
        &self,
        b: &bot_api::BookView,
        x: Signal,
        score: f64,
        direction: f64,
    ) -> Option<Price> {
        let (bid, ask) = (b.best_bid()?, b.best_ask()?);
        let cost = (ask - bid + self.fee_at(ask) + self.fee_at(bid)) as f64;
        let thin = score * direction * x.spot < 10_000. * cost;
        let against = match self.style {
            Discount | Fade => direction * x.tape < -0.20 && direction * x.flow_avg < 0.,
            Trend => direction * x.flow_avg < 0.05,
            Flow => {
                direction * x.flow_avg < 0.35
                    || direction * x.flow < 0.25
                    || direction * x.tape <= 0.
            }
            _ => false,
        };
        (thin || against).then_some(if direction > 0. { ask - 1 } else { bid + 1 })
    }
}
