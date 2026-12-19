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
                Some(Rule::Recover | Rule::Eager | Rule::Tasks)
            )
            && !job.old_pair(),
        "matrix requires the same complete retrieval prefix"
    );
    Ok(Job {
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
    let key = serde_json::to_value(warm)?;
    for &job in jobs {
        ensure!(
            serde_json::to_value(prefix(job)?)? == key,
            "incompatible warm-up jobs"
        );
    }
    let idle = Agents::historical(cases, warm)?;
    let base = Market::build(m, activity, warm, idle)?;
    // At this boundary every native plan and every outstanding order of
    // a cohort has expired. Preserve the accounts and the regular order book.
    for &job in jobs {
        let mut branch = base.fork();
        let mut bg = Agents::historical(cases, job)?;
        bg.windows = branch.bg.windows;
        bg.candles = branch.bg.candles;
        bg.cursors = branch.bg.cursors;
        bg.rng = branch.bg.rng;
        branch.bg = bg;
        branch.job = job;
        branch.s.config = job.config()?;
        // Only adds unused seats when deadline makers are enabled.
        branch.bg.setup(&mut branch.s.w);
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
        assert_ne!(
            serde_json::to_value(prefix(base)?)?,
            serde_json::to_value(prefix(Job { retail: N, ..tasks })?)?
        );
        assert!(prefix(Job { warm: 4710, ..base }).is_err());
        assert!(prefix(Job {
            execution: Some(Rule::Original),
            ..base
        })
        .is_err());
        Ok(())
    }
}
