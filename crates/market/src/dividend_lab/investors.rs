//! Personal outside capital. The only inputs to a funding decision are a
//! precommitted budget, this account's assets and contemporaneous public marks.
//! Cash never passes between desks. Shares enter after the current settlement.
use bot_api::{Money, Qty, Tick};
use rand::{Rng, SeedableRng};
use rand_chacha::ChaCha8Rng;
use serde::{Deserialize, Serialize};
use std::sync::atomic::{AtomicI64, Ordering};

#[derive(Clone, Copy, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct OpenCapital {
    pub period: Tick,
    pub stock_pct: u32,
    pub hold_pct: u32,
    pub investor_pct: u32,
}

pub(super) const SHARE_LIMIT: Qty = 60;

#[derive(Serialize)]
#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
pub(super) struct Issue {
    pub tick: Tick,
    pub generation: u32,
    pub stock: usize,
    pub qty: Qty,
    pub price: Money,
}

#[derive(Serialize)]
#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
pub(super) struct CashFlow {
    tick: Tick,
    generation: u32,
    kind: &'static str,
    amount: Money,
    gain: Money,
    basis: Money,
    free: Money,
}

#[derive(Default, Serialize)]
#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
pub(super) struct Ledger {
    pub issued: [Qty; 5],
    pub issue_cost: Money,
    pub issues: Vec<Issue>,
    pub additions: Money,
    pub payouts: Money,
    pub transfers: Vec<CashFlow>,
}

#[derive(Clone, Copy)]
enum Choice {
    Keep,
    Follow,
    Average,
    Spend,
}

#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
pub(super) struct Investor {
    rules: OpenCapital,
    seed: u64,
    choice: Choice,
    interval: Tick,
    pub next: Tick,
    basis: Money,
    net_added: Money,
    drawn: Money,
    ticket: Money,
    pub ledger: Ledger,
}

fn value(shares: &[Qty], marks: &[AtomicI64]) -> Money {
    shares
        .iter()
        .zip(marks)
        .map(|(&q, p)| q * p.load(Ordering::Relaxed))
        .sum()
}

impl Investor {
    pub fn new(rules: OpenCapital, seed: u64, idx: usize, ticket: Money) -> Self {
        Self {
            rules,
            seed: seed ^ (idx as u64).wrapping_mul(0x86df_79da_6b05_a349),
            choice: Choice::Keep,
            interval: 0,
            next: 0,
            basis: 0,
            net_added: 0,
            drawn: 0,
            ticket,
            ledger: Ledger::default(),
        }
    }

    /// A replacement brings one outside endowment. If part is in kind,
    /// only the balance is deposited as cash. A very expensive stock can
    /// round the allocation to zero. There is no synthetic exchange print.
    pub fn start(
        &mut self,
        generation: u32,
        tick: Tick,
        cash: Money,
        shares: &mut [Qty],
        marks: &[AtomicI64],
    ) -> Money {
        let mut rng = ChaCha8Rng::seed_from_u64(
            self.seed
                ^ 0x21b2_c16e_0214_08fe
                ^ u64::from(generation).wrapping_mul(0xc71d_fca5_da9a_7863),
        );
        self.choice = if rng.gen_range(0..100) >= self.rules.investor_pct || self.ticket == 0 {
            Choice::Keep
        } else {
            match rng.gen_range(0..5) {
                0 | 1 => Choice::Follow,
                2 => Choice::Average,
                _ => Choice::Spend,
            }
        };
        self.interval = self.rules.period * rng.gen_range(5..=12);
        self.next = if matches!(self.choice, Choice::Keep) {
            Tick::MAX
        } else {
            tick.saturating_add(self.interval)
        };
        self.drawn = 0;
        self.net_added = 0;
        let mut deposit = if generation == 0 { 0 } else { self.ticket };
        if generation > 0 && rng.gen_range(0..100) < self.rules.stock_pct {
            let stock = rng.gen_range(0..5);
            let price = marks[stock].load(Ordering::Relaxed);
            let qty = (self.ticket / 2 / price).min(SHARE_LIMIT);
            if qty > 0 {
                shares[stock] += qty;
                deposit -= qty * price;
                self.ledger.issued[stock] += qty;
                self.ledger.issue_cost += qty * price;
                self.ledger.issues.push(Issue {
                    tick,
                    generation,
                    stock,
                    qty,
                    price,
                });
            }
        }
        self.basis = cash + deposit + value(shares, marks);
        deposit
    }

    /// Once per private review, never on a gap, a vacancy, or while waiting
    /// out a loss. Contributions cannot magnify the measured performance.
    pub fn review(&mut self, generation: u32, tick: Tick, equity: Money, free: Money) -> Money {
        self.next = tick.saturating_add(self.interval);
        let gain = equity - self.net_added - self.basis;
        let hurdle = (self.basis / 50).max(1);
        let free = free.max(0);
        let (kind, amount) = match self.choice {
            Choice::Follow if gain >= hurdle => (
                "follow",
                (self.ticket / 10).min(self.ticket / 2 - self.net_added),
            ),
            Choice::Average if gain <= -hurdle && self.net_added == 0 => {
                ("average", self.ticket / 5)
            }
            // Only the unspent part of a quarter of cumulative profit.
            // Do not sell shares or consume a single cent of order reserves.
            Choice::Spend if gain >= hurdle => (
                "spend",
                -(gain / 4 - self.drawn)
                    .max(0)
                    .min(free / 2)
                    .min(self.ticket / 5),
            ),
            _ => return 0,
        };
        if amount != 0 {
            self.net_added += amount;
            self.drawn += (-amount).max(0);
            self.ledger.additions += amount.max(0);
            self.ledger.payouts += (-amount).max(0);
            self.ledger.transfers.push(CashFlow {
                tick,
                generation,
                kind,
                amount,
                gain,
                basis: self.basis,
                free,
            });
        }
        amount
    }
}

pub(super) fn before_action(
    a: &mut crate::account::Account,
    tick: Tick,
    marks: &[AtomicI64],
) -> Money {
    let bot = a.bot.as_ref().unwrap();
    let admission = bot.dividend_admission();
    let funds = a.private.as_mut().unwrap().funding.as_mut().unwrap();
    if let Some(generation) = admission {
        return funds.admit(generation, tick, a.cash, &mut a.shares, marks);
    }
    let Some(owner) = funds.owner.as_mut() else {
        return 0;
    };
    if tick < owner.next {
        return 0;
    }
    if owner.next == 0 {
        return owner.start(0, tick, a.cash, &mut a.shares, marks);
    }
    if !bot
        .dividend_policy()
        .and_then(|p| p.tenure)
        .is_some_and(|t| t.state == "trading")
    {
        owner.next = tick.saturating_add(owner.rules.period);
        return 0;
    }
    owner.review(
        funds.generation,
        tick,
        a.cash + value(&a.shares, marks),
        a.cash - a.reserved_buy,
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::dividend_lab::capital::{Capital, Funding};

    fn investor() -> Investor {
        Investor::new(
            OpenCapital {
                period: 1200,
                stock_pct: 100,
                hold_pct: 35,
                investor_pct: 100,
            },
            72,
            1,
            300_000,
        )
    }

    #[test]
    fn issuance_spends_one_budget_once_and_respects_whole_shares() {
        let mut f = Funding::new(Capital {
            entry_cents: 300_000,
            ..Default::default()
        });
        f.owner = Some(Box::new(investor()));
        let marks = [const { AtomicI64::new(1200) }; 5];
        let mut held = [10; 5];
        assert_eq!(f.admit(0, 0, 0, &mut held, &marks), 0);
        let first = f.admit(1, 1000, 0, &mut held, &marks);
        assert_eq!(first, 228_000);
        assert_eq!(f.admit(1, 1001, 0, &mut held, &marks), 0);
        assert_eq!(held.iter().sum::<i64>(), 110);
        for mark in &marks {
            mark.store(30_001, Ordering::Relaxed);
        }
        let second = f.admit(2, 2000, 0, &mut held, &marks);
        assert_eq!(second, 300_000 - 4 * 30_001);
        for mark in &marks {
            mark.store(150_001, Ordering::Relaxed);
        }
        let third = f.admit(3, 3000, 0, &mut held, &marks);
        assert_eq!(third, 300_000);
        let l = &f.owner.as_ref().unwrap().ledger;
        assert_eq!(l.issue_cost + first + second + third, 900_000);
        assert_eq!(l.issues.len(), 2);
        assert_eq!(l.issued.iter().sum::<i64>(), 64);
        assert_eq!(l.issues[0].tick, 1000);
        assert_eq!(l.issues[1].generation, 2);
        assert_eq!(held, l.issued.map(|q| q + 10));
    }

    #[test]
    fn investment_is_budgeted_and_never_counts_as_profit() {
        let mut o = investor();
        o.basis = 1_000_000;
        o.choice = Choice::Follow;
        assert_eq!(o.review(0, 100, 1_019_999, 0), 0);
        assert_eq!(o.review(0, 200, 1_020_000, 0), 30_000);
        // A flat underlying portfolio after adding capital no longer qualifies.
        assert_eq!(o.review(0, 300, 1_030_000, 0), 0);
        for i in 1..=4 {
            assert_eq!(
                o.review(0, 300 + i, 1_020_000 + 30_000 * i64::from(i), 0),
                30_000
            );
        }
        assert_eq!(o.review(0, 400, 1_500_000, 0), 0);
        assert_eq!(o.ledger.additions, 150_000);
        let mut o = investor();
        o.choice = Choice::Average;
        o.basis = 1_000_000;
        assert_eq!(o.review(0, 50, 980_000, 0), 60_000);
        assert_eq!(o.review(0, 65, 900_000, 0), 0);
    }

    #[test]
    fn spending_preserves_reservations_and_cannot_repeat_a_gain() {
        let mut o = investor();
        o.choice = Choice::Spend;
        o.basis = 1_000_000;
        assert_eq!(o.review(0, 100, 1_100_000, -10), 0);
        assert_eq!(o.review(0, 200, 1_100_000, 600), -300);
        assert_eq!(o.review(0, 300, 1_099_700, 50_000), -24_700);
        assert_eq!(o.review(0, 400, 1_075_000, 50_000), 0);
        assert_eq!(o.ledger.payouts, 25_000);
        assert_eq!(o.ledger.transfers.len(), 2);
    }
}
