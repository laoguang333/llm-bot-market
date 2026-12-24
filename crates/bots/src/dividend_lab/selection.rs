//! Only the allocator processes completed, anonymized strategy assessments.
//! An entrant receives an assignment, never the ledger or another bot's data.
use super::styles;
use bot_api::{Money, Tick};
use serde::Serialize;
use std::collections::BTreeMap;

const BLOCK: Tick = 5_000;
pub const DELAY: Tick = 64;
const WINDOW: Tick = 2;
const SHRINK: f64 = 40.;
const SCALE: f64 = 40.;
const EXPLORE: f64 = 0.20;
pub const STYLES: [&str; 9] = [
    "carry", "rotation", "discount", "shield", "trend", "fade", "spread", "flow", "maker",
];

#[derive(Default, Copy, Clone, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Succession {
    #[default]
    Inherit,
    Lottery,
    Merit,
}

#[derive(Clone, Copy, Serialize)]
pub struct Assessment {
    pub from: Tick,
    pub beginning: Money,
    pub reference: Money,
    pub adjusted: Money,
    pub bps: i32,
}

impl Assessment {
    // Equally weight an absolute gain and outperformance vs. marking the
    // original inventory at current quotes. No inferred counterfactual yield.
    pub(super) fn new(
        from: Tick,
        end: Tick,
        beginning: Money,
        reference: Money,
        adjusted: Money,
    ) -> Self {
        let pnl = 2 * i128::from(adjusted) - i128::from(beginning) - i128::from(reference);
        let denom = 2 * i128::from(beginning.max(1)) * i128::from((end - from).max(300));
        let bps = (pnl * 10_000 * 1_000 / denom).clamp(-500, 500) as i32;
        Self {
            from,
            beginning,
            reference,
            adjusted,
            bps,
        }
    }
}

#[derive(Clone, Copy, Serialize)]
pub struct Draw {
    pub cutoff: Tick, // exclusive
    pub ticket: u32,
    pub probability: f64,
}

#[derive(Clone, Copy, Default)]
struct Results {
    total: i64,
    count: usize,
}
pub(super) struct Allocator {
    rule: Succession,
    prior: [usize; 9],
    history: BTreeMap<Tick, [Results; 9]>,
}

impl Allocator {
    pub(super) fn new(rule: Succession, prior: [usize; 9]) -> Self {
        Self {
            rule,
            prior,
            history: BTreeMap::new(),
        }
    }

    pub(super) fn record(&mut self, tick: Tick, group: &str, bps: i32) {
        if self.rule != Succession::Merit {
            return;
        }
        let id = STYLES.iter().position(|&x| x == group).unwrap();
        let result = &mut self.history.entry(tick / BLOCK).or_default()[id];
        result.total += i64::from(bps);
        result.count += 1;
    }

    fn probabilities(&self, end: Tick, public: bool) -> [f64; 9] {
        let mut priors = [0.; 9];
        let mut weights = [0.; 9];
        for (id, &n) in self.prior.iter().enumerate() {
            if n == 0 || (id >= 4) != public {
                continue;
            }
            let mut score = Results::default();
            for (_, rows) in self.history.range(end.saturating_sub(WINDOW)..end) {
                score.total += rows[id].total;
                score.count += rows[id].count;
            }
            let mean = score.total as f64 / (score.count as f64 + SHRINK);
            priors[id] = n as f64;
            weights[id] = n as f64 * (mean / SCALE).clamp(-2., 2.).exp();
        }
        let prior = priors.iter().sum::<f64>();
        let weight = weights.iter().sum::<f64>();
        assert!(prior > 0.);
        std::array::from_fn(|i| EXPLORE * priors[i] / prior + (1. - EXPLORE) * weights[i] / weight)
    }

    pub(super) fn select(&self, tick: Tick, ticket: u32, a: &mut styles::Assignment) -> Draw {
        let end = tick.saturating_sub(DELAY) / BLOCK;
        let probs = self.probabilities(end, a.trading_only);
        let target = (f64::from(ticket) + 0.5) / (f64::from(u32::MAX) + 1.);
        let mut cdf = 0.;
        let choice = probs
            .iter()
            .position(|&p| {
                cdf += p;
                target < cdf
            })
            .unwrap();
        a.slot = if choice == 8 { 2 } else { choice % 4 };
        if let styles::Family::Adaptive(ref mut opts) = a.family {
            opts.two_sided = choice == 8;
        }
        Draw {
            cutoff: end * BLOCK,
            ticket,
            probability: probs[choice],
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn selection_has_a_strict_lag_and_forgets_old_scores() {
        let mut a = Allocator::new(Succession::Merit, [100, 100, 0, 0, 10, 15, 15, 5, 5]);
        for _ in 0..200 {
            a.record(4999, "carry", -80);
            a.record(4999, "rotation", 80);
            a.record(5000, "carry", 400);
        }
        let prior = a.probabilities(0, false);
        assert_eq!(prior[0..2], [0.5, 0.5]);
        let p = a.probabilities(1, false);
        assert!(p[0] >= 0.1 && p[0] < 0.2 && p[1] > 0.8);
        assert_eq!(p[2..], [0.; 7]);
        assert_eq!(a.probabilities(4, false), prior);
        let public = a.probabilities(1, true);
        assert!(public[8] > 0.09 && public[0] == 0.);
        let mut random = Allocator::new(Succession::Lottery, [100; 9]);
        random.record(0, "carry", 500);
        assert_eq!(random.probabilities(1, false)[..4], [0.25; 4]);
    }

    #[test]
    fn performance_counts_fees_and_withdrawals_without_future_samples() {
        assert_eq!(Assessment::new(0, 1000, 10_000, 10_200, 10_100).bps, 0);
        assert_eq!(Assessment::new(0, 1000, 10_000, 10_000, 9_950).bps, -50);
        assert_eq!(Assessment::new(0, 1000, 10_000, 10_000, 100_000).bps, 500);
        assert_eq!(Assessment::new(0, 1000, 10_000, 10_000, 0).bps, -500);
    }
}
