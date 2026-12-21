//! Standalone entry point. No changes to the futures world or baseline runner.
#[path = "dividend_lab/timing.rs"]
mod timing;
use anyhow::{bail, ensure, Context, Result};
use bots::dividend_lab::activity::Recorder;
use market::{dividend_lab, engine::Shared};
use std::{path::PathBuf, time::Instant};

fn main() -> Result<()> {
    let mut path = PathBuf::from("scenarios/dividend-lab.toml");
    let mut out = None;
    let mut audit = false;
    let mut full_tape = false;
    let mut seed = None;
    let mut threads = None;
    let mut learners = None;
    let mut variant = String::from("base");
    let mut timing = timing::Options::default();
    let mut args = std::env::args().skip(1);
    while let Some(key) = args.next() {
        let mut next = || {
            args.next()
                .with_context(|| format!("missing value for {key}"))
        };
        match key.as_str() {
            "--scenario" => path = next()?.into(),
            "--out" => out = Some(PathBuf::from(next()?)),
            "--seed" => seed = Some(next()?.parse::<u64>()?),
            "--threads" => threads = Some(next()?.parse::<usize>()?),
            "--learners" => learners = Some(next()?.parse::<usize>()?),
            "--variant" => variant = next()?,
            "--activity" => timing.activity = Some(next()?),
            "--execution" => timing.execution = Some(next()?),
            "--window-min" => timing.min = Some(next()?.parse()?),
            "--window-max" => timing.max = Some(next()?.parse()?),
            "--clusters" => timing.clusters = Some(next()?.parse()?),
            "--activity-seed" => timing.seed = Some(next()?.parse()?),
            "--continuous-seats" => timing.continuous_seats = true,
            "--audit" => audit = true,
            "--full-tape" => full_tape = true,
            "--help" | "-h" => {
                println!("dividend-lab --out NEW_DIR [--scenario FILE] [--seed N] [--threads N] [--learners N] [--audit] [--full-tape] [--variant base|quiet|instant|clear|equal-view|static|fixed|quiet-clear|chart-only|swap|memory|capital|yield|combined|rotate-base|rotate|samples|quiet-samples|clear-samples]");
                println!("Timing: --activity fixed|independent|clustered (default clustered) --execution rotate|follow (default follow for windows) --window-min 20 --window-max 80 --clusters 8 --activity-seed N --continuous-seats");
                return Ok(());
            }
            _ => bail!("unknown option {key}"),
        }
    }
    let dir = out.context("--out NEW_DIR required")?;
    let start = Instant::now();
    let (mut cfg, mut settings) = dividend_lab::load(&path)?;
    if let Some(n) = threads {
        cfg.schedule.threads = n;
    }
    if let Some(n) = learners {
        let old: usize = cfg
            .bots
            .iter()
            .filter(|g| g.bot == "learner")
            .map(|g| g.count)
            .sum();
        ensure!(
            n > 0 && n <= 100_000 && old > 0 && old <= 100_000,
            "invalid learner population"
        );
        for g in cfg.bots.iter_mut().filter(|g| g.bot == "learner") {
            ensure!(
                (g.count * n).is_multiple_of(old),
                "--learners must preserve exact group ratios"
            );
            g.count = g.count * n / old;
        }
    }
    let seed = seed.unwrap_or(cfg.seed);
    if audit {
        cfg.schedule.check_interval = 200;
    }
    match variant.as_str() {
        "base" | "samples" => (),
        "quiet" | "quiet-samples" => settings.shocks.clear(),
        "instant" => {
            for e in &mut settings.shocks {
                e.lag = 0;
                e.ramp = 0;
            }
        }
        "clear" | "clear-samples" => {
            settings.noise = 0;
            settings.flat_noise = 0;
        }
        "equal-view" => settings.flat_noise = 0,
        "static" | "fixed" | "quiet-clear" => {
            settings.shocks.clear();
            settings.freeze_personal = variant != "quiet-clear";
            if variant != "static" {
                settings.noise = 0;
                settings.flat_noise = 0;
            }
        }
        "swap" => {
            for g in &mut cfg.bots {
                match g.bot.as_str() {
                    "oracle" => g.bot = "chart".into(),
                    "chart" => g.bot = "oracle".into(),
                    _ => (),
                }
            }
        }
        "rotate-base" => (),
        "capital" | "yield" | "combined" | "rotate" => {
            for g in &mut cfg.bots {
                if g.bot == "learner" {
                    g.params
                        .insert("value_inventory".into(), f64::from(variant != "yield"));
                    g.params
                        .insert("yield_hurdle".into(), f64::from(variant != "capital"));
                }
            }
        }
        "memory" => {
            for g in &mut cfg.bots {
                if g.bot == "learner" {
                    for (key, v) in [("every", 3.), ("lot", 8.), ("horizon", 550.)] {
                        g.params.insert(key.into(), v);
                    }
                }
            }
        }
        "chart-only" => {
            for g in &mut cfg.bots {
                if g.bot == "oracle" {
                    g.bot = "chart".into();
                }
            }
        }
        _ => bail!("unknown variant {variant}"),
    }
    if matches!(
        variant.as_str(),
        "samples" | "quiet-samples" | "clear-samples"
    ) {
        for g in cfg.bots.iter_mut().filter(|g| g.bot == "oracle") {
            g.params.insert("use_samples".into(), 1.);
        }
    }
    if matches!(variant.as_str(), "rotate" | "rotate-base") {
        ensure!(
            settings.rotation.is_none(),
            "scenario already has a rotation"
        );
        settings.rotation = Some(dividend_lab::Rotation {
            stock: "S6".into(),
            start: 2000,
            replace_ticks: 800,
        });
    }
    let learning = dividend_lab::LearningAudit::default();
    cfg.dividend_lab = Some(settings);
    let timing = timing.settings(seed, cfg.ticks, cfg.bots.iter().map(|g| g.count).sum())?;
    let trace = audit.then(|| {
        cfg.bots
            .iter()
            .take_while(|g| g.bot != "learner")
            .map(|g| g.count)
            .sum()
    });
    let ordinary = Recorder::with_audit(cfg.ticks, trace);
    let seats = Recorder::new(cfg.ticks);
    let mut shared = Shared::new_dividend_lab(&cfg, seed, &|name, start| {
        bots::dividend_lab::timed_factory(name, start, timing, &ordinary, &seats)
    })?;
    if audit {
        dividend_lab::enable_audit(&mut shared)?;
        shared.observer = Some(&learning);
    } else if !full_tape {
        dividend_lab::enable_compaction(&mut shared)?;
    }
    if let Some(parent) = dir.parent() {
        std::fs::create_dir_all(parent)?;
    }
    std::fs::create_dir(&dir).context("use a new output directory")?;
    std::fs::copy(&path, dir.join("input.toml"))?;
    let run = shared.run()?;
    let elapsed = start.elapsed().as_secs_f64();
    let mut summary = dividend_lab::report(&shared, &run, seed, &dir)?;
    drop(shared);
    timing::save(&mut summary, &dir, timing, &ordinary, &seats)?;
    if audit {
        learning.save(&dir)?;
    }
    summary["variant"] = variant.clone().into();
    summary["through_match_seconds"] = elapsed.into();
    summary["through_report_seconds"] = start.elapsed().as_secs_f64().into();
    summary["args"] = serde_json::json!(std::env::args().skip(1).collect::<Vec<_>>());
    std::fs::write(
        dir.join("summary.json"),
        serde_json::to_vec_pretty(&summary)?,
    )?;
    println!(
        "{} seed={} earners={} trades={} threads={} engine={:.3}s elapsed={:.3}s output={}",
        variant,
        seed,
        summary["earners"],
        summary["trades"],
        run.threads,
        run.wall_seconds,
        start.elapsed().as_secs_f64(),
        dir.display()
    );
    Ok(())
}
