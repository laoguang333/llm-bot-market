//! Rank membership independently of the private dividend generator and the
//! session calendar. Higher trading-only percentages convert a nested set.
use super::{Settings, EARLY, LATE, RESILIENT};
use crate::config::Config;
use anyhow::{ensure, Result};
use rand::{seq::SliceRandom, SeedableRng};
use rand_chacha::ChaCha8Rng;
use serde::{Deserialize, Serialize};

#[derive(Clone, Copy, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Pool {
    pub trader_pct: u32,
    pub seed: u64,
}

#[derive(Clone, Copy, Debug)]
pub struct Member {
    pub trading_only: bool,
    pub style_slot: usize,
    band: usize,
}

impl Pool {
    pub fn members(&self, cfg: &Config) -> Result<Vec<Option<Member>>> {
        ensure!(
            self.trader_pct < 100,
            "trader-pct must be 0..99, the market needs dividend earners"
        );
        let mut rng = ChaCha8Rng::seed_from_u64(self.seed ^ 0x9683_5fab_15cd_0483);
        let mut out = Vec::new();
        for g in &cfg.bots {
            let base = out.len();
            ensure!(g.count <= 100_000 - base, "too many dividend accounts");
            out.resize(base + g.count, None);
            if g.bot != "learner" {
                continue;
            }
            let mut ids: Vec<usize> = (base..base + g.count).collect();
            ids.shuffle(&mut rng);
            // Blocks of four in each original time-budget stratum. Separate
            // permutations prevent a fixed association with payout rank.
            for (block, part) in ids.chunks(4).enumerate() {
                let mut styles = [0, 1, 2, 3];
                styles.shuffle(&mut rng);
                for (j, &i) in part.iter().enumerate() {
                    let rank = 4 * block + j;
                    let band = ((rank + 1) * 100 - 1) / g.count;
                    out[i] = Some(Member {
                        trading_only: band < self.trader_pct as usize,
                        style_slot: styles[j],
                        band,
                    });
                }
            }
        }
        Ok(out)
    }
}

/// One percent per band. Contracts are populated from the *same* permutation
/// at every population mix, even for people ineligible for payment. Allocate
/// quotas from band 99 down so protected counts round up in every retained
/// suffix, including very small custom scenarios.
pub(super) struct Quotas {
    order: [usize; 100],
    protected: [usize; 100],
    early: [usize; 100],
}

impl Quotas {
    pub(super) fn new(members: &[Option<Member>], s: &Settings) -> Self {
        let mut result = Self {
            order: [0; 100],
            protected: [0; 100],
            early: [0; 100],
        };
        let mut sizes = [0; 100];
        for m in members.iter().flatten() {
            sizes[m.band] += 1usize;
        }
        let (mut count, mut prev_p, mut prev_e) = (0, 0, 0);
        for band in (0..100).rev() {
            count += sizes[band];
            let p = (count * s.resilient_bps as usize).div_ceil(10_000);
            let e = (count - p) * s.early_bps as usize / (10_000 - s.resilient_bps as usize).max(1);
            result.protected[band] = p - prev_p;
            result.early[band] = e - prev_e;
            prev_p = p;
            prev_e = e;
        }
        result
    }
    pub(super) fn next(&mut self, m: Member) -> usize {
        let b = m.band;
        let i = self.order[b];
        self.order[b] += 1;
        if i < self.protected[b] {
            RESILIENT
        } else if i < self.protected[b] + self.early[b] {
            EARLY
        } else {
            LATE
        }
    }
}
