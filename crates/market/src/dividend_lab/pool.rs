//! Rank membership independently of the private dividend generator and the
//! session calendar. Higher trading-only percentages convert a nested set.
use super::{contest, Settings, EARLY, LATE, RESILIENT};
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
    /// Percent of trend + contrarian traders assigned to trend, within
    /// each original scheduling stratum. Never changes eligibility.
    #[serde(default = "balanced", skip_serializing_if = "is_balanced")]
    pub trend_share: u32,
    /// The live five-stock preset retires the old forced-sale mandate.
    /// Keep the original draw for eligibility and for historical replays.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub retire_shield: bool,
}

fn balanced() -> u32 {
    50
}
fn is_balanced(share: &u32) -> bool {
    *share == balanced()
}

#[derive(Clone, Copy, Debug)]
pub struct Member {
    pub trading_only: bool,
    pub style_slot: usize,
    band: usize,
}

impl Settings {
    /// The bot factory and the settlement engine must use the same assignment.
    pub fn members(&self, cfg: &Config) -> Result<Option<Vec<Option<Member>>>> {
        let Some(round) = self.five.as_ref().and_then(|f| f.contest_round) else {
            return self.pool.map(|p| p.members(cfg)).transpose();
        };
        let pool = self
            .pool
            .ok_or_else(|| anyhow::anyhow!("contest needs a pool"))?;
        let league = self.five.as_ref().and_then(|f| f.league);
        ensure!(
            (match league {
                Some(l) =>
                    (contest::ROUNDS..=contest::LEAGUE_MAX).contains(&round)
                        && l.public_count(round) / 40 == pool.trader_pct as usize,
                None => round <= contest::ROUNDS && pool.trader_pct == contest::trader_pct(round),
            }) && pool.retire_shield
                && pool.trend_share == 50,
            "invalid contest assignment"
        );
        // Draw ordinary styles before conversion, so every remaining earner
        // keeps the same assignment in all rounds with this seed.
        let mut members = Pool {
            trader_pct: 0,
            ..pool
        }
        .members(cfg)?;
        ensure!(
            members.len() == contest::ACCOUNTS && members.iter().all(Option::is_some),
            "contest requires 4000 ordinary accounts"
        );
        for (i, member) in members.iter_mut().enumerate() {
            let m = member.as_mut().unwrap();
            let public = contest::member(round, league, i).is_some();
            m.band = if league.is_some() {
                usize::from(!public)
            } else {
                contest::band(round, i)
            };
            if public {
                m.trading_only = true;
                m.style_slot = 0; // aggregate public slot, separate A labels in net_roles
            }
        }
        Ok(Some(members))
    }
}

impl Pool {
    pub fn members(&self, cfg: &Config) -> Result<Vec<Option<Member>>> {
        ensure!(
            self.trader_pct < 100,
            "trader-pct must be 0..99, the market needs dividend earners"
        );
        ensure!(self.trend_share <= 100, "trend-share must be 0..100");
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
            if self.retire_shield {
                // ids are already shuffled within this activity stratum. Use
                // an independent draw so neither income rights nor the other
                // timing groups consume a different random sequence.
                let mut replacements = [0, 1, 2];
                replacements.shuffle(&mut ChaCha8Rng::seed_from_u64(
                    self.seed ^ 0x829c_f579_061c_acd1 ^ base as u64,
                ));
                let mut rank = 0;
                for &id in &ids {
                    let m = out[id].as_mut().unwrap();
                    if !m.trading_only && m.style_slot == 3 {
                        m.style_slot = replacements[rank % 3];
                        rank += 1;
                    }
                }
            }
            if self.trend_share != 50 {
                // Migrate only from the overweight style. Keep other groups'
                // draws, cohort allocation and the original RNG stream intact.
                let mut pair: Vec<_> = ids
                    .into_iter()
                    .filter(|&id| {
                        let m = out[id].unwrap();
                        m.trading_only && m.style_slot < 2
                    })
                    .collect();
                let current = pair
                    .iter()
                    .filter(|&&id| out[id].unwrap().style_slot == 0)
                    .count();
                let target = (pair.len() * self.trend_share as usize + 50) / 100;
                let from = usize::from(target > current);
                pair.retain(|&id| out[id].unwrap().style_slot == from);
                pair.shuffle(&mut ChaCha8Rng::seed_from_u64(
                    self.seed ^ 0x28ea_9c1d_5b72_0db7 ^ base as u64,
                ));
                for id in pair.into_iter().take(target.abs_diff(current)) {
                    out[id].as_mut().unwrap().style_slot = 1 - from;
                }
            }
        }
        Ok(out)
    }

    /// Replace a nested subset of directional public desks in each timing
    /// stratum. The stored pool slot remains the original trend/fade family.
    /// Neither this draw nor its subtypes can move dividend rights or makers.
    pub fn classics(
        &self,
        cfg: &Config,
        members: &[Option<Member>],
        pct: u32,
    ) -> Result<Vec<Option<usize>>> {
        ensure!(pct <= 100, "classic-pct must be 0..100");
        ensure!(
            members.len() == cfg.bots.iter().map(|g| g.count).sum::<usize>(),
            "wrong roster length"
        );
        let mut out = vec![None; members.len()];
        let mut base = 0;
        for g in &cfg.bots {
            for slot in 0..2 {
                let mut ids: Vec<_> = (base..base + g.count)
                    .filter(|&i| members[i].is_some_and(|m| m.trading_only && m.style_slot == slot))
                    .collect();
                let key = self.seed ^ 0x4a6c_b73a_e5ca_b159 ^ ((base as u64) << 1) ^ slot as u64;
                ids.shuffle(&mut ChaCha8Rng::seed_from_u64(key));
                let n = (ids.len() * pct as usize + 50) / 100;
                for (rank, &i) in ids.iter().take(n).enumerate() {
                    out[i] = Some(2 * slot + ((rank + base + slot) % 2));
                }
            }
            base += g.count;
        }
        Ok(out)
    }

    /// Promote a nested, separately shuffled subset of the public spread
    /// desks. They keep slot 6 in the historical eight-slot flow series.
    pub fn makers(&self, cfg: &Config, members: &[Option<Member>], pct: u32) -> Result<Vec<bool>> {
        ensure!(pct <= 100, "maker-pct must be 0..100");
        ensure!(
            members.len() == cfg.bots.iter().map(|g| g.count).sum::<usize>(),
            "wrong roster length"
        );
        let mut mask = vec![false; members.len()];
        let mut base = 0;
        let mut rng = ChaCha8Rng::seed_from_u64(self.seed ^ 0x8761_0370_e84f_e8b1);
        for group in &cfg.bots {
            let mut desks: Vec<_> = (base..base + group.count)
                .filter(|&id| members[id].is_some_and(|m| m.trading_only && m.style_slot == 2))
                .collect();
            desks.shuffle(&mut rng);
            for &id in &desks[..(desks.len() * pct as usize + 50) / 100] {
                mask[id] = true;
            }
            base += group.count;
        }
        Ok(mask)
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
