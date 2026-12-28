//! Independent payment ledger. Only explicit audits allocate these records
//! or replay the per-stock and matched-pair arithmetic.
use super::{DividendWorld, Frame, Role};
use crate::{account::Account, engine::Shared};
use anyhow::{ensure, Result};
use bot_api::{DividendSample, Income, Money, Tick};

#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
pub(super) struct Audit {
    pub(super) truth: Vec<(DividendSample, usize, bool)>,
    pub(super) next: Tick,
    pub(super) last_rest: Option<Tick>,
    units: Vec<i128>,
    paid: Vec<i128>,
    pair_units: Vec<i128>,
    pair_paid: Vec<i128>,
}

pub fn enable_audit(shared: &mut Shared<'_>) -> Result<()> {
    ensure!(shared.dividends.is_some(), "not a private market");
    shared.audit_enabled = true;
    let n = shared.markets.len();
    let pairs = shared.rules.combos.len();
    for lock in &mut shared.accounts {
        lock.get_mut().private.as_mut().unwrap().audit = Some(Box::new(Audit {
            truth: vec![(DividendSample::default(), 0, false); n],
            next: 0,
            last_rest: None,
            units: vec![0; n],
            paid: vec![0; n],
            pair_units: vec![0; pairs],
            pair_paid: vec![0; pairs],
        }));
    }
    Ok(())
}

impl DividendWorld {
    #[cold]
    pub(super) fn audit_payments(&self, a: &mut Account, f: &Frame, first: usize) {
        let wallet = a.private.as_mut().unwrap();
        let audit = wallet.audit.as_mut().unwrap();
        assert_eq!(audit.next, f.tick);
        audit.next += 1;
        let eligible = self.roles[a.idx] == Role::Earner;
        let rights = if eligible && !f.rights.is_empty() {
            f.rights[a.idx]
        } else {
            u8::MAX
        };
        assert_eq!(wallet.rights, rights);
        for income in &a.inbox.income[first..] {
            match *income {
                Income::Dividend { stock, amount } => audit.paid[stock] += i128::from(amount),
                Income::Combo { rule, amount } => audit.pair_paid[rule] += i128::from(amount),
                _ => unreachable!("unrelated income during private settlement"),
            }
        }
        let start = a.idx * self.width;
        for (s, &qty) in a.shares.iter().enumerate() {
            let sample = f.rows[start + s];
            audit.truth[s] = (sample, self.contracts[start + s].cohort, qty > 0);
            if f.tick > 0 {
                audit.units[s] += i128::from(qty) * i128::from(sample.realized);
            }
            assert_eq!(
                audit.units[s],
                audit.paid[s] * i128::from(self.scale) + i128::from(wallet.remainder[s])
            );
            assert!(wallet.remainder[s].abs() < self.scale);
            if qty > 0 {
                assert_eq!(wallet.observed[s], i64::from(sample.realized));
            }
            if !eligible || (rights != u8::MAX && rights & (1 << s) == 0) {
                assert_eq!(wallet.observed[s], 0);
                assert_eq!(sample, DividendSample::default());
            }
        }
        assert_eq!(
            audit.paid.iter().sum::<i128>(),
            i128::from(a.stats.dividends)
        );

        if let Some(path) = &self.five {
            assert_eq!(
                wallet.pairs.len(),
                if eligible { path.pairs.len() } else { 0 }
            );
            for (i, payment) in wallet.pairs.iter().enumerate() {
                let rule = &path.pairs[i];
                let both = (1 << rule.a) | (1 << rule.b);
                if f.tick > 0 && rights & both == both {
                    audit.pair_units[i] +=
                        i128::from(rule.sets(&a.shares)) * i128::from(rule.bonus);
                }
                assert_eq!(audit.pair_paid[i], i128::from(payment.paid));
                assert_eq!(
                    audit.pair_units[i],
                    audit.pair_paid[i] * i128::from(self.scale) + i128::from(payment.remainder)
                );
                assert!(payment.remainder.abs() < self.scale);
            }
            assert_eq!(
                a.stats.combo_dividends,
                wallet.pairs.iter().map(|r| r.paid).sum::<Money>()
            );
        }
    }
}
