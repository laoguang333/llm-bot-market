//! Explicit audit only. Sample the strategy's actual post-update estimate and
//! settlement-time position. The bot cannot inspect these records.
use super::*;
use crate::engine::MatchObserver;
use bot_api::{Action, Observation};
use parking_lot::Mutex;
use std::collections::BTreeMap;
use std::io::{BufWriter, Write};

#[derive(Default)]
struct Totals {
    n: u64,
    center: i64,
    estimate: f64,
    abs_error: f64,
    positive: u64,
    expects_positive: u64,
    wrong_sign: u64,
    sample_error: i64,
}
#[derive(Default)]
pub struct LearningAudit {
    bins: Mutex<BTreeMap<(Tick, usize, usize, bool), Totals>>,
}

impl MatchObserver for LearningAudit {
    fn step(&self, a: &Account, tick: Tick, obs: Option<&Observation>, _: &[Action], _: Money) {
        if a.strategy != "learner"
            || !(tick.is_multiple_of(20) || tick % 20 == 19 || tick % 20 == 4)
        {
            return;
        }
        let Some(bot) = &a.bot else {
            return;
        };
        let wallet = a.private.as_ref().unwrap();
        if obs.is_none() && wallet.last_rest != Some(tick) {
            return;
        }
        let audit = wallet.audit.as_ref().unwrap();
        let mut bins = self.bins.lock();
        for (s, &(sample, cohort, held)) in audit.truth.iter().enumerate() {
            let Some(est) = bot.dividend_estimate(s) else {
                continue;
            };
            let b = bins.entry((tick, s, cohort, held)).or_default();
            b.n += 1;
            b.center += i64::from(sample.center);
            b.estimate += est;
            b.abs_error += (est - f64::from(sample.center)).abs();
            b.positive += u64::from(sample.center > 0);
            b.expects_positive += u64::from(est > 0.);
            b.wrong_sign += u64::from((est > 0.) != (sample.center > 0));
            b.sample_error += (wallet.observed[s] - i64::from(sample.center)).abs();
        }
    }
    fn finish(&self, _: &Account) {}
}
impl LearningAudit {
    pub fn save(self, dir: &Path) -> Result<()> {
        let mut file = BufWriter::new(std::fs::File::create(dir.join("learning.csv"))?);
        writeln!(file,"tick,stock_index,cohort,held,n,sum_center,sum_estimate,sum_abs_error,positive,expects_positive,wrong_sign,sum_abs_signal_error")?;
        for ((t, s, c, h), b) in self.bins.into_inner() {
            let cohort = ["early", "late", "resilient"][c];
            writeln!(
                file,
                "{t},{s},{cohort},{},{},{},{:.6},{:.6},{},{},{},{}",
                u8::from(h),
                b.n,
                b.center,
                b.estimate,
                b.abs_error,
                b.positive,
                b.expects_positive,
                b.wrong_sign,
                b.sample_error
            )?;
        }
        file.flush()?;
        Ok(())
    }
}
