//! Static opening portfolio. Keep only signed carries, cash totals and one
//! cross-section summary per bar. No actual holdings or decisions enter here.
use super::{Bar, DividendWorld, Frame, BAR};
use crate::engine::Shared;
use anyhow::{ensure, Result};
use bot_api::{Money, Qty, Tick};

#[derive(PartialEq)]
struct PanelSummary {
    center: f64,
    sample: f64,
    positive: f64,
    positive_sample: f64,
}

#[derive(PartialEq)]
pub(crate) struct Passive {
    ticks: Tick,
    opening: Vec<Qty>,
    carry: Vec<Money>,
    pub(super) hold: Vec<Money>,
    pub(super) min_positive: Vec<usize>,
    bars: Vec<PanelSummary>,
}

impl Passive {
    pub(crate) fn new(shared: &Shared<'_>, world: &DividendWorld) -> Self {
        let ticks = shared.cfg.ticks;
        let mut opening = Vec::with_capacity(shared.n_accounts() * world.width);
        for a in &shared.accounts {
            opening.extend_from_slice(&a.lock().initial_shares);
        }
        Self {
            ticks,
            carry: vec![0; opening.len()],
            opening,
            hold: vec![0; shared.n_accounts()],
            min_positive: vec![world.earners; world.width],
            bars: Vec::with_capacity(ticks.div_ceil(BAR) as usize * world.width),
        }
    }

    /// Called once per tick in increasing order, including the opening tick
    /// and the final partial bar. The opening sample does not pay cash.
    pub(crate) fn observe(&mut self, w: &DividendWorld, f: &Frame) {
        let close = (f.tick + 1).is_multiple_of(BAR) || f.tick + 1 == self.ticks;
        for (s, tot) in f.totals.iter().enumerate() {
            self.min_positive[s] = self.min_positive[s].min(tot.positive);
            if close {
                let positive = w
                    .earner_ids
                    .iter()
                    .filter(|&&i| f.rows[i * w.width + s].realized > 0)
                    .count();
                let n = f.earners as f64;
                self.bars.push(PanelSummary {
                    center: tot.centers as f64 / n,
                    sample: tot.realized as f64 / n,
                    positive: tot.positive as f64 / n,
                    positive_sample: positive as f64 / n,
                });
            }
        }
        if f.tick == 0 {
            return;
        }
        // Signed cents truncate toward zero every tick, including sign flips.
        // A zero draw cannot change a carry smaller than the payment scale.
        for &i in &w.earner_ids {
            let start = i * w.width;
            let row = &f.rows[start..start + w.width];
            for (s, x) in row.iter().enumerate() {
                if x.realized == 0 {
                    continue;
                }
                let k = start + s;
                let units = self.opening[k] * i64::from(x.realized) + self.carry[k];
                self.hold[i] += units / w.scale;
                self.carry[k] = units % w.scale;
            }
        }
    }

    pub(super) fn write_bars(&self, bars: &mut [Vec<Bar>], details: bool) {
        for (index, row) in self.bars.chunks_exact(bars.len()).enumerate() {
            for (series, panel) in bars.iter_mut().zip(row) {
                let b = &mut series[index];
                b.mean_center = panel.center;
                if details {
                    b.positive_fraction = panel.positive;
                    b.mean_sample = panel.sample;
                    b.positive_sample_fraction = panel.positive_sample;
                }
            }
        }
    }
}

impl DividendWorld {
    pub(super) fn passive_report(&self, shared: &Shared<'_>) -> Result<&Passive> {
        // Parallel workers cannot assume frame construction order. Replay
        // after settlement without synchronizing the matching threads.
        let replay = || {
            let mut ledger = Passive::new(shared, self);
            for tick in 0..shared.cfg.ticks {
                ledger.observe(self, &self.frame(tick));
            }
            ledger
        };
        if let Some(saved) = self.passive.get() {
            if shared.audit_enabled {
                ensure!(
                    *saved == replay(),
                    "passive opening ledger differs from replay"
                );
            }
            Ok(saved)
        } else {
            Ok(self.passive.get_or_init(replay))
        }
    }
}
