//! A vector of treatments can share the 156-half-hour prefix. No experiment
//! is allowed to share an experiment-dependent price, fill, order or RNG.
use super::*;

fn prefix(job: Job) -> Result<Job> {
    job.config()?;
    ensure!(
        job.warm == 30 * ladder_model::WARM
            && job.policy == Some(Policy::Retrieval)
            && job.history.is_some()
            && matches!(
                job.execution,
                Some(Rule::Recover | Rule::Eager | Rule::Tasks | Rule::Curve)
            )
            && !job.old_pair(),
        "matrix requires the same complete retrieval prefix"
    );
    Ok(Job {
        // Direction belongs to the experimental pilot. During warm-up
        // that seat is always idle. No other participant reads its sign.
        direction: 1,
        coupling: None,
        volume_clock: None,
        rephase: false,
        burst_pct: None,
        excess_only: false,
        supply_pct: None,
        display_pct: None,
        timed_pct: None,
        deadline_ticks: None,
        clock_weights: None,
        execution: Some(Rule::Recover),
        paired: false,
        ..job
    })
}

impl<'a> Market<'a, Agents<'a>> {
    /// Only the pristine opening may be reconfigured, never either live
    /// branch. Every native plan has expired at this exact boundary.
    pub(in super::super::super) fn try_configure_opening(
        &mut self,
        cases: &'a Cases,
        job: Job,
    ) -> Result<bool> {
        ensure!(
            self.s.elapsed == self.job.warm,
            "cannot replace a live background"
        );
        // Non-standard player jobs can still start a fresh warm-up. A
        // matrix, in contrast, requires a common prefix for every branch.
        let (Ok(old), Ok(new)) = (prefix(self.job), prefix(job)) else {
            return Ok(false);
        };
        if old != new {
            return Ok(false);
        }
        let mut bg = Agents::historical(cases, job)?;
        let config = job.config()?;
        // Preserve the four independent search histories, calendar positions
        // of the closed candles, and random streams. Discard expired orders.
        bg.windows = std::mem::take(&mut self.bg.windows);
        bg.candles = self.bg.candles.clone();
        bg.cursors = self.bg.cursors;
        std::mem::swap(&mut bg.rng, &mut self.bg.rng);
        self.bg = bg;
        self.job = job;
        self.s.config = config;
        // Only adjusts unused seats for the deadline and reserve quotes.
        self.bg.setup(&mut self.s.w);
        Ok(true)
    }
}

pub(in super::super::super) fn matrix(
    m: &Model,
    activity: &Activity,
    cases: &Cases,
    jobs: &[Job],
) -> Result<()> {
    let first = *jobs
        .first()
        .ok_or_else(|| anyhow::anyhow!("empty matrix"))?;
    let warm = prefix(first)?;
    for &job in jobs {
        ensure!(prefix(job)? == warm, "incompatible warm-up jobs");
    }
    let idle = Agents::historical(cases, warm)?;
    let base = Market::build(m, activity, warm, idle)?;
    for &job in jobs {
        let mut branch = base.fork();
        ensure!(
            branch.try_configure_opening(cases, job)?,
            "incompatible warm-up jobs"
        );
        let out = if job.paired {
            compare(&branch)?
        } else {
            study(&branch)?
        };
        println!("{out}");
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn warm_cache_key_rejects_changes_to_ordinary_traders() -> Result<()> {
        let base = Job {
            policy: Some(Policy::Retrieval),
            warm: 4680,
            execution: Some(Rule::Recover),
            history: Some(HistoryMode::Follow),
            ..super::super::super::tests::job()
        };
        let tasks = Job {
            execution: Some(Rule::Tasks),
            timed_pct: Some(8),
            coupling: Some(Coupling::Shared),
            ..base
        };
        assert_eq!(
            serde_json::to_value(prefix(base)?)?,
            serde_json::to_value(prefix(tasks)?)?
        );
        let curve = Job {
            execution: Some(Rule::Curve),
            ..tasks
        };
        assert!(prefix(curve)? == prefix(tasks)?);
        assert_ne!(
            serde_json::to_value(prefix(base)?)?,
            serde_json::to_value(prefix(Job { retail: N, ..tasks })?)?
        );
        assert!(
            prefix(base)?
                == prefix(Job {
                    direction: -1,
                    ..base
                })?
        );
        assert!(
            prefix(base)?
                != prefix(Job {
                    seed: base.seed + 1,
                    ..base
                })?
        );
        assert!(prefix(Job {
            direction: 0,
            ..base
        })
        .is_err());
        assert!(prefix(Job { warm: 4710, ..base }).is_err());
        assert!(prefix(Job {
            execution: Some(Rule::Original),
            ..base
        })
        .is_err());
        Ok(())
    }
}
