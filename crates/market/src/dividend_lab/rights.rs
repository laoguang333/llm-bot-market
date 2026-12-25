//! Private, stock-specific access to payments. The schedule is exogenous.
//! Two disjoint queues per cohort swap one contract at a time. Nothing here
//! reads holdings, quotes, lag, wealth, prices, or the identities of operators.
use super::{Contract, Frame, Role, RESILIENT};
use anyhow::{ensure, Result};
use bot_api::{ComboRule, Tick};
use rand::{seq::SliceRandom, Rng, SeedableRng};
use rand_chacha::ChaCha8Rng;
use serde::{Deserialize, Serialize};
use std::{cmp::Reverse, collections::BinaryHeap};

#[derive(Clone, Copy, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Rights {
    pub pct: u32,
    /// Mean time per contract, in personal ticks. Zero freezes just the initial draw.
    pub tenure: Tick,
}

impl Rights {
    pub(super) fn quotas(&self, n: usize, protected: usize) -> Result<(usize, usize)> {
        ensure!(
            (1..100).contains(&self.pct)
                && (self.tenure == 0 || (100..=600_000).contains(&self.tenure)),
            "rights requires 1..99 percent and a tenure of 0 (fixed) or 100..600000"
        );
        let active = (n as u64 * u64::from(self.pct) + 50) / 100;
        ensure!(
            active > 0 && active < n as u64,
            "rights needs both active and inactive private accounts"
        );
        let protected_active = ((active * protected as u64 + n as u64 / 2) / n as u64) as usize;
        let flexible = active as usize - protected_active;
        ensure!(
            flexible > 0 && flexible <= n - protected,
            "too few flexible contracts for this rights percentage"
        );
        Ok((active as usize, flexible))
    }
}

/// Optional study of the same event times on a rolling and a fixed market.
/// Only the external research observer owns this calendar, never a trading bot.
/// A frozen market gets a hypothetical calendar that does not change payments.
pub fn rights_reference(
    shared: &crate::engine::Shared<'_>,
    seed: u64,
    tenure: Tick,
) -> Result<RightsReference> {
    use anyhow::Context;
    let w = shared
        .dividends
        .as_ref()
        .context("missing dividend market")?;
    let p = w
        .five
        .as_ref()
        .context("rights study requires five stocks")?;
    let plan = p
        .rights
        .as_ref()
        .context("use --rights for the rights study")?;
    let rule = w.settings.five.as_ref().unwrap().rights.unwrap();
    ensure!(
        (100..=600_000).contains(&tenure) && (rule.tenure == 0 || tenure == rule.tenure),
        "rights window requires the rolling tenure or a frozen market"
    );
    let ticks = shared.cfg.ticks;
    let upper = 10 + (10 * plan.recipients) as u64 * u64::from(ticks) / u64::from(tenure);
    ensure!(
        upper <= 2_000_000,
        "too many rights windows to retain in memory"
    );
    let rolling = rule.tenure != 0;
    let swaps = if rolling {
        plan.swaps.clone()
    } else {
        let reference = Plan::new(
            Rights { tenure, ..rule },
            &w.roles,
            &w.contracts,
            &p.pairs,
            ticks,
            seed,
        );
        ensure!(
            reference.initial == plan.initial,
            "fixed and reference rights differ"
        );
        reference.swaps
    };
    Ok(RightsReference {
        rolling,
        initial: plan.initial.clone(),
        swaps,
    })
}

pub struct RightsReference {
    pub rolling: bool,
    pub initial: Vec<u8>,
    pub swaps: Vec<[u32; 4]>,
}

#[derive(Serialize)]
pub(super) struct Plan {
    pub(super) recipients: usize,
    pub(super) initial: Vec<u8>,
    // (first effective tick, zero-based stock, outgoing account, incoming account)
    pub(super) swaps: Vec<[u32; 4]>,
    #[serde(skip)]
    pub(super) eligible_ticks: Vec<[Tick; 5]>,
    #[serde(skip)]
    pub(super) pair_ticks: Vec<Vec<Tick>>,
    #[serde(skip)]
    pub(super) closing: Vec<u8>,
    #[serde(skip)]
    order: [Vec<usize>; 5],
}

type Queue = BinaryHeap<Reverse<(u64, usize)>>;

fn enqueue(q: &mut Queue, id: usize, tick: Tick, mean: u64, rng: &mut ChaCha8Rng) {
    // Priority is a private renewal draw. Stagger even the first expirations.
    let delay = if tick == 0 {
        rng.gen_range(0..=mean)
    } else {
        rng.gen_range(mean / 2..=mean + mean / 2)
    };
    q.push(Reverse((u64::from(tick) + delay, id)));
}

impl Plan {
    pub(super) fn new(
        rule: Rights,
        roles: &[Role],
        contracts: &[Contract],
        pairs: &[ComboRule],
        ticks: Tick,
        seed: u64,
    ) -> Self {
        let ids: Vec<_> = roles
            .iter()
            .enumerate()
            .filter_map(|(i, r)| (*r == Role::Earner).then_some(i))
            .collect();
        let protected = ids
            .iter()
            .filter(|&&i| contracts[i * 5].cohort == RESILIENT)
            .count();
        let (recipients, flexible) = rule.quotas(ids.len(), protected).unwrap();
        let mut initial = vec![0u8; roles.len()];
        let mut swaps = vec![];
        let mut order = std::array::from_fn(|_| Vec::new());
        for (s, sequence) in order.iter_mut().enumerate() {
            for cohort in 0..2 {
                let key = seed
                    ^ 0x63e0_fab6_c491_5293
                    ^ ((s * 2 + cohort) as u64).wrapping_mul(0x846b_18c3_6532_8fe9);
                let mut rng = ChaCha8Rng::seed_from_u64(key);
                let mut group: Vec<_> = ids
                    .iter()
                    .copied()
                    .filter(|&i| (contracts[i * 5 + s].cohort == RESILIENT) == (cohort == 1))
                    .collect();
                group.shuffle(&mut rng);
                if cohort == 0 {
                    // A separate stable permutation avoids awarding the rounding
                    // residue preferentially to the initial holders.
                    *sequence = group.clone();
                    sequence.shuffle(&mut rng);
                }
                let k = if cohort == 0 {
                    flexible
                } else {
                    recipients - flexible
                };
                let (on, off) = group.split_at(k);
                for &i in on {
                    initial[i] |= 1 << s;
                }
                if rule.tenure == 0 || on.is_empty() || off.is_empty() {
                    continue;
                }
                let life = u64::from(rule.tenure);
                let wait = (life * off.len() as u64 / on.len() as u64).max(1);
                let mut paid = Queue::new();
                let mut waiting = Queue::new();
                for &i in on {
                    enqueue(&mut paid, i, 0, life, &mut rng);
                }
                for &i in off {
                    enqueue(&mut waiting, i, 0, wait, &mut rng);
                }
                let mut budget = rng.gen_range(0..life);
                for t in 1..ticks {
                    // Average k / tenure exchanges per tick, not a simultaneous redraw.
                    budget += rng.gen_range(0..=2 * k as u64);
                    // Exchange only contracts present at the start of this tick.
                    // Very small waiting pools can limit the realised transfer rate.
                    let count = (budget / life).min(on.len().min(off.len()) as u64);
                    budget %= life;
                    let first = swaps.len();
                    for _ in 0..count {
                        let Reverse((_, lost)) = paid.pop().unwrap();
                        let Reverse((_, got)) = waiting.pop().unwrap();
                        swaps.push([t, s as u32, lost as u32, got as u32]);
                    }
                    for &[_t, _s, lost, got] in &swaps[first..] {
                        enqueue(&mut paid, got as usize, t, life, &mut rng);
                        enqueue(&mut waiting, lost as usize, t, wait, &mut rng);
                    }
                }
            }
        }
        swaps.sort_by_key(|e| e[0]);
        let mut p = Self {
            recipients,
            closing: initial.clone(),
            initial,
            swaps,
            order,
            eligible_ticks: vec![[0; 5]; roles.len()],
            pair_ticks: vec![vec![0; pairs.len()]; roles.len()],
        };
        // The entitlement clock continues through absences, rests and lag skips.
        // Tick zero is an observation only. No money is payable for that tick.
        let mut since = vec![1; roles.len()];
        for e in 0..p.swaps.len() {
            let [t, s, loss, grant] = p.swaps[e];
            for i in [loss as usize, grant as usize] {
                p.duration(i, t - since[i], pairs);
                since[i] = t;
                p.closing[i] ^= 1 << s;
            }
        }
        for (i, start) in since.into_iter().enumerate() {
            p.duration(i, ticks - start, pairs);
        }
        p
    }

    fn duration(&mut self, i: usize, n: Tick, pairs: &[ComboRule]) {
        for s in 0..5 {
            if self.closing[i] & (1 << s) != 0 {
                self.eligible_ticks[i][s] += n;
            }
        }
        for (p, c) in pairs.iter().enumerate() {
            let mask = (1 << c.a) | (1 << c.b);
            if self.closing[i] & mask == mask {
                self.pair_ticks[i][p] += n;
            }
        }
    }

    /// Each frame owns its own calendar cursor. Rewinding one slot does not
    /// mutate other readers, including the post-run passive replay.
    pub(super) fn prepare(&self, f: &mut Frame, t: Tick) {
        let first = if f.tick > t || f.rights.is_empty() {
            f.rights.clone_from(&self.initial);
            0
        } else {
            self.swaps.partition_point(|e| e[0] <= f.tick)
        };
        let last = self.swaps.partition_point(|e| e[0] <= t);
        for &[_, s, lost, got] in &self.swaps[first..last] {
            f.rights[lost as usize] &= !(1 << s);
            f.rights[got as usize] |= 1 << s;
        }
        f.earners = self.recipients;
    }

    /// Rounding in the active private pool, independently for each stock.
    pub(super) fn project(&self, f: &mut Frame, target: [i64; 5], flexible: i64) {
        for (s, ids) in self.order.iter().enumerate() {
            let total = &mut f.totals[s];
            let gap = target[s] - total.centers;
            let common = gap.div_euclid(flexible) as i32;
            let mut extra = gap.rem_euclid(flexible);
            for &i in ids {
                if f.rights[i] & (1 << s) == 0 {
                    continue;
                }
                let v = &mut f.rows[i * 5 + s];
                let change = common + i32::from(extra > 0);
                extra -= 1;
                total.positive -= usize::from(v.center > 0);
                v.center += change;
                v.realized += change;
                total.positive += usize::from(v.center > 0);
            }
            total.centers += gap;
            total.realized += gap;
        }
    }
}
