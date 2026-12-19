//! Paired research branches and JSON-lines batch entry points.
use super::*;
use plans::background;

pub(super) fn study<B: Background>(base: &Market<B>) -> Result<Value> {
    let j = base.job;
    let mut stream = Vec::new();
    let mut idle = base.fork();
    let mut quiet = Pilot::new(Strategy::Idle, j);
    // Compare a later pulse with a first-ever pulse at the same clock phase.
    // Both get their own untreated path, including unfinished native plans.
    let mut isolated = Vec::new();
    let mut natural = if j.idle_only {
        // No frozen or relative rerun will consume a saved tape here.
        idle.play(0, 310, &mut quiet, Stream::Live)?
    } else if j.policy.is_some() {
        let mut rows = idle.play(0, 110, &mut quiet, Stream::Save(&mut stream))?;
        for start in [110, 160, 210, 260] {
            let single =
                idle.fork()
                    .play(start, 50, &mut Pilot::new(Strategy::Pulse, j), Stream::Live)?;
            isolated.push(
                single
                    .into_iter()
                    .map(|r| (r.bar, r.whale))
                    .collect::<Vec<_>>(),
            );
            rows.extend(idle.play(start, 50, &mut quiet, Stream::Save(&mut stream))?);
        }
        rows
    } else {
        idle.play(0, 310, &mut quiet, Stream::Save(&mut stream))?
    };
    natural.extend(idle.play(310, 170, &mut quiet, Stream::Live)?);
    let mut out = json!({"job":j,"idle":natural});
    if let Some(lots) = j.shock {
        // Observe two hours on the same initial book, changing only the
        // player's order flow in the first ten seconds of the second hour.
        let mut shock = Pilot::new(Strategy::Shock(lots), j);
        out["shock"] = json!(base.fork().play(0, 120, &mut shock, Stream::Live)?);
    }
    if j.idle_only {
        return Ok(out);
    }
    if !isolated.is_empty() {
        out["isolated"] = json!(isolated);
    }
    let mut fixed = Pilot::new(Strategy::Pulse, j);
    let frozen = base
        .fork()
        .play(0, 310, &mut fixed, Stream::Frozen(&stream))?;
    let relative = base.fork().play(
        0,
        310,
        &mut Pilot::new(Strategy::Pulse, j),
        Stream::Relative(&stream),
    )?;
    let mut live = base.fork();
    let mut buyer = Pilot::new(Strategy::Pulse, j);
    let mut active = if B::PAIR_EACH_WAVE {
        let mut rows = live.play(0, 110, &mut buyer, Stream::Live)?;
        let mut controls = Vec::new();
        // First wave already has idle. For each later wave retain the entire
        // prior inventory, queues and any unfinished native-clock instructions.
        for start in [110, 160, 210] {
            let skipped = live.fork().play(start, 50, &mut quiet, Stream::Live)?;
            controls.push(skipped.into_iter().map(|row| row.bar).collect::<Vec<_>>());
            rows.extend(live.play(start, 50, &mut buyer, Stream::Live)?);
        }
        out["without_middle"] = json!(controls);
        rows
    } else {
        live.play(0, 260, &mut buyer, Stream::Live)?
    };
    let without = live.fork().play(260, 50, &mut quiet, Stream::Live)?;
    active.extend(live.play(260, 50, &mut buyer, Stream::Live)?);
    out["frozen"] = json!(frozen);
    out["relative"] = json!(relative);
    out["live"] = json!(active);
    out["without_fifth"] = json!(without);
    for (key, style) in [("even", Strategy::Even), ("adaptive", Strategy::Adaptive)] {
        let mut trader = Pilot::new(style, j);
        let bars = base.fork().play(0, 480, &mut trader, Stream::Live)?;
        out[key] = json!({"bars":bars,"desk":trader.desk});
    }
    Ok(out)
}

pub(crate) fn run(
    root: &Path,
    code: &str,
    independent: bool,
    case_dir: Option<&Path>,
) -> Result<()> {
    let (m, activity) = load_models(root, code)?;
    if independent {
        let mut legacy = None;
        let mut learned = None;
        let mut ladder = None;
        let mut cases = None;
        for line in io::stdin().lock().lines() {
            let line = line?;
            // Optional array request. The Python comparison runner groups
            // only trials that have exactly the same warm-up conditions.
            if line.trim_start().starts_with('[') {
                let batch: Vec<Job> = serde_json::from_str(&line)?;
                if cases.is_none() {
                    let path =
                        case_dir.ok_or_else(|| anyhow::anyhow!("matrix needs a case directory"))?;
                    cases = Some(background::Cases::load(path, code)?);
                }
                background::matrix(&m, &activity, cases.as_ref().unwrap(), &batch)?;
                continue;
            }
            let job: Job = serde_json::from_str(&line)?;
            if job.policy.is_some_and(plans::Policy::ladder) {
                let bg = if job.policy.is_some_and(plans::Policy::retrieval) {
                    if cases.is_none() {
                        let path = case_dir.ok_or_else(|| {
                            anyhow::anyhow!("plans retrieval requires a case directory")
                        })?;
                        cases = Some(background::Cases::load(path, code)?);
                    }
                    background::Agents::historical(cases.as_ref().unwrap(), job)?
                } else {
                    if ladder.is_none() {
                        ladder = Some(background::Models::load(&root.join("retail-ladder"), code)?);
                    }
                    background::Agents::new(ladder.as_ref().unwrap(), job)?
                };
                let base = Market::build(&m, &activity, job, bg)?;
                let out = if job.paired {
                    background::compare(&base)?
                } else {
                    study(&base)?
                };
                println!("{out}");
                continue;
            }
            let bg = if let Some(policy) = job.policy {
                if learned.is_none() {
                    learned = Some(plans::Learned::load(&root.join("retail-memory"), code)?);
                }
                let models = learned.as_mut().unwrap();
                models.prepare_policy(root, policy)?;
                plans::Agents::learned(models, job)?
            } else {
                if legacy.is_none() {
                    legacy = Some(plans::Models::load(&root.join("retail-plans"), code)?);
                }
                plans::Agents::new(legacy.as_ref().unwrap(), job)?
            };
            let base = Market::build(&m, &activity, job, bg)?;
            println!("{}", study(&base)?);
        }
        return Ok(());
    }
    let law = Law::load(&root.join("retail-horizons"), code)?;
    for line in io::stdin().lock().lines() {
        let job: Job = serde_json::from_str(&line?)?;
        let base = Market::new(&m, &activity, &law, job)?;
        println!("{}", study(&base)?);
    }
    Ok(())
}
