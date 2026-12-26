//! The investor withdraws cash first. Only the collected part of an older
//! batch may subsequently underwrite a trading mandate, never a stock order.
use super::Role;
use bot_api::{Money, Tick};
use rand::{seq::SliceRandom, SeedableRng};
use rand_chacha::ChaCha8Rng;
use serde::{Deserialize, Serialize};
use std::sync::atomic::{AtomicI64, Ordering};

#[derive(Debug, Clone, Copy, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Reinvestment {
    pub period: Tick,
    pub pct: u32,
    pub redeem_pct: u32,
}

fn share(cents: Money, pct: u32) -> Money {
    (i128::from(cents) * i128::from(pct) / 100) as Money
}

#[derive(Default)]
struct Batch {
    collected: AtomicI64,
    subscribed: AtomicI64,
    returned: AtomicI64,
}

/// Private to clearing. The allocator never reads positions, quotes, fees,
/// P&L, admission scores, or the current/future dividend schedule.
pub(super) struct Plan {
    rule: Reinvestment,
    lag: Tick,
    ranks: Vec<Option<usize>>,
    traders: usize,
    batches: Vec<Batch>,
}

#[derive(Debug, Serialize)]
pub(super) struct Settlement {
    pub cutoff: Tick,
    pub release: Option<Tick>,
    pub collected: Money,
    pub subscribed: Money,
    pub returned: Money,
    pub mandates: usize,
}

#[derive(Default, Debug, Serialize)]
#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
pub(super) struct Mandate {
    // The dividend account's cumulative withdrawals up to the last cutoff.
    pub collected: Money,
    // The trading account's client capital. Returned principal can never
    // generate a new subscription or count as dividend income.
    pub subscribed: Money,
    pub requested: Money,
    pub returned: Money,
    #[serde(skip)]
    pub notice: Money,
    #[serde(skip)]
    pub next: Tick,
}

impl Mandate {
    fn installment(&self, pct: u32) -> Money {
        let working = self.subscribed - self.requested;
        if working > 0 && pct > 0 {
            share(working, pct).max(1)
        } else {
            0
        }
    }

    fn inform(&mut self, pct: u32) {
        // Only already subscribed principal can be called. Cache the notice
        // when the contract changes, not at every decision.
        self.notice = self.requested - self.returned + self.installment(pct);
    }

    fn redeem(&mut self, pct: u32, free: Money) -> Money {
        self.requested += self.installment(pct);
        let actual = (self.requested - self.returned).min(free.max(0));
        self.returned += actual;
        self.inform(pct);
        actual
    }
}

impl Plan {
    pub(super) fn new(
        rule: Reinvestment,
        roles: &[Role],
        seed: u64,
        skew: Tick,
        ticks: Tick,
    ) -> Self {
        let mut ids: Vec<_> = (0..roles.len())
            .filter(|&i| roles[i] == Role::Public)
            .collect();
        ids.shuffle(&mut ChaCha8Rng::seed_from_u64(seed ^ 0x8b4a_687f_da52_27ed));
        let mut ranks = vec![None; roles.len()];
        for (rank, &i) in ids.iter().enumerate() {
            ranks[i] = Some(rank);
        }
        Self {
            rule,
            lag: skew + 1,
            ranks,
            traders: ids.len(),
            batches: (0..ticks.div_ceil(rule.period))
                .map(|_| Batch::default())
                .collect(),
        }
    }

    #[cfg(feature = "dividend-branch-audit")]
    pub(super) fn balances(&self) -> Vec<[Money; 3]> {
        self.batches
            .iter()
            .map(|b| {
                [
                    b.collected.load(Ordering::Relaxed),
                    b.subscribed.load(Ordering::Relaxed),
                    b.returned.load(Ordering::Relaxed),
                ]
            })
            .collect()
    }

    #[cfg(feature = "dividend-branch-audit")]
    pub(super) fn restore(&mut self, balances: &[[Money; 3]]) {
        assert_eq!(self.batches.len(), balances.len());
        for (b, &[c, s, r]) in self.batches.iter_mut().zip(balances) {
            *b.collected.get_mut() = c;
            *b.subscribed.get_mut() = s;
            *b.returned.get_mut() = r;
        }
    }

    // Post-run evidence. Never sent in account statements or observations.
    pub(super) fn rank(&self, account: usize) -> Option<usize> {
        self.ranks[account]
    }

    pub(super) fn start(&self, role: Role) -> Option<Box<Mandate>> {
        matches!(role, Role::Public | Role::Earner).then(|| {
            Box::new(Mandate {
                next: self.rule.period - self.lag,
                ..Default::default()
            })
        })
    }

    // One of three shuffled investor cohorts is due each round. The entire
    // cohort rolls over in three rounds, even with an uneven number of desks.
    fn cohort(&self, batch: usize) -> (usize, usize, usize) {
        let groups = self.traders.min(3);
        let phase = batch % groups;
        let count = (self.traders - phase).div_ceil(groups);
        (phase, groups, count)
    }

    fn allocation(&self, batch: usize, rank: usize) -> Money {
        let (phase, groups, count) = self.cohort(batch);
        if rank % groups != phase {
            return 0;
        }
        let raised = self.batches[batch].collected.load(Ordering::Acquire);
        let amount = share(raised, self.rule.pct);
        // Rotate the leftover cents; no rounding leak or permanent first seat.
        let offset = (rank / groups + batch / groups) % count;
        amount / count as Money + Money::from((offset as Money) < amount % count as Money)
    }

    /// Called at most twice per account and period, including rest and vacancy.
    /// The scheduler bounds simultaneous tick skew. By release time every
    /// worker has finished the cutoff, without adding a global waiting point.
    pub(super) fn settle(
        &self,
        m: &mut Mandate,
        id: usize,
        now: Tick,
        taken: Money,
        free: Money,
    ) -> Money {
        let p = self.rule.period;
        if now.is_multiple_of(p) {
            let batch = (now / p - 1) as usize;
            m.next = now + p - self.lag;
            let amount = self.allocation(batch, self.ranks[id].unwrap());
            if amount > 0 {
                self.batches[batch]
                    .subscribed
                    .fetch_add(amount, Ordering::Relaxed);
                m.subscribed += amount;
                m.inform(self.rule.redeem_pct);
            }
            return amount;
        }
        let batch = &self.batches[(now / p) as usize];
        if self.ranks[id].is_some() {
            m.next = now + self.lag;
            let out = m.redeem(self.rule.redeem_pct, free);
            if out > 0 {
                batch.returned.fetch_add(out, Ordering::Relaxed);
            }
            -out
        } else {
            m.next = now + p;
            let add = taken - m.collected;
            m.collected = taken;
            if add > 0 {
                batch.collected.fetch_add(add, Ordering::Release);
            }
            0
        }
    }

    pub(super) fn records(&self, ticks: Tick) -> Vec<Settlement> {
        self.batches
            .iter()
            .enumerate()
            .filter_map(|(i, b)| {
                let due = (i as Tick + 1) * self.rule.period;
                (due - self.lag < ticks).then(|| Settlement {
                    cutoff: due - self.lag,
                    release: (due < ticks).then_some(due),
                    collected: b.collected.load(Ordering::Relaxed),
                    subscribed: b.subscribed.load(Ordering::Relaxed),
                    returned: b.returned.load(Ordering::Relaxed),
                    mandates: if due < ticks { self.cohort(i).2 } else { 0 },
                })
            })
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn repayment_never_uses_reserved_money_or_resubscribes_client_cash() {
        let mut m = Mandate {
            subscribed: 101,
            ..Default::default()
        };
        assert_eq!(m.redeem(25, -8), 0);
        assert_eq!((m.requested, m.returned, m.notice), (25, 0, 44));
        assert_eq!(m.redeem(25, 7), 7);
        assert_eq!((m.requested, m.returned, m.notice), (44, 7, 51));
        assert_eq!(m.redeem(100, 1000), 94);
        assert_eq!(m.redeem(100, 1000), 0);
    }

    #[test]
    fn all_cents_released_once_only_after_maturity_and_without_seat_subsidies() {
        for n in 1..=11 {
            let mut roles = vec![Role::Earner, Role::Oracle, Role::Chart];
            roles.extend(std::iter::repeat_n(Role::Public, n));
            let plan = Plan::new(
                Reinvestment {
                    period: 120,
                    pct: 63,
                    redeem_pct: 20,
                },
                &roles,
                13,
                4,
                599,
            );
            assert!(plan.start(Role::Oracle).is_none() && plan.start(Role::Chart).is_none());
            let mut rows: Vec<_> = roles.iter().map(|&r| plan.start(r)).collect();
            let mut deposits = vec![0; n];
            for t in 0..599 {
                for id in (0..rows.len()).rev() {
                    let Some(m) = &mut rows[id] else { continue };
                    if t != m.next {
                        continue;
                    }
                    let transfer =
                        plan.settle(m, id, t, 1003 * (i64::from(t / 120) + 1), 1_000_000);
                    if transfer > 0 {
                        assert!(id >= 3 && t.is_multiple_of(120));
                        deposits[id - 3] += transfer;
                    }
                }
                if t == 360 {
                    assert!(deposits.iter().all(|&c| c > 0));
                }
            }
            let batches = plan.records(599);
            assert_eq!(batches.len(), 5);
            assert_eq!(batches[4].release, None);
            for b in &batches {
                assert_eq!(b.collected, 1003);
                assert_eq!(b.subscribed, if b.release.is_some() { 631 } else { 0 });
            }
            assert_eq!(deposits.iter().sum::<Money>(), 4 * 631);
        }
    }
}
