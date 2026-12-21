//! Standalone entry point. No changes to the futures world or baseline runner.
#[path = "dividend_lab/flows.rs"]
mod flows;
#[path = "dividend_lab/timing.rs"]
mod timing;
use anyhow::{bail, ensure, Context, Result};
use bots::dividend_lab::activity::Recorder;
use bots::dividend_lab::styles::{Adaptive, Assignment, Family};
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
    let mut population = String::from("mixed");
    let mut trader_pct = None;
    let mut trend_share = None;
    let mut profit = None;
    let mut profit_from = None;
    let mut immediate = false;
    let mut maker_pct = None;
    let mut attribution = false;
    let mut profile_seed = None;
    let mut common_prices = false;
    let mut risk = true;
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
            "--population" => population = next()?,
            "--trader-pct" => trader_pct = Some(next()?.parse::<u32>()?),
            "--trend-share" => trend_share = Some(next()?.parse::<u32>()?),
            "--take-profit-bps" => profit = Some(next()?.parse::<u32>()?),
            "--take-profit-from" => profit_from = Some(next()?.parse::<u32>()?),
            "--immediate" => immediate = true,
            "--maker-pct" => maker_pct = Some(next()?.parse::<u32>()?),
            "--attribution" => attribution = true,
            "--profile-seed" => profile_seed = Some(next()?.parse::<u64>()?),
            "--common-prices" => common_prices = true,
            "--no-drawdown" => risk = false,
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
                println!("Population: --population classic|control|memory|mixed|adaptive (default mixed) --trader-pct 0..99 (mixed/adaptive 40, others 0) --profile-seed N --common-prices --no-drawdown");
                println!("Mixed/adaptive: --trend-share 0..100 (% of trend + fade, default 50) --attribution (full tape and matched counterparties)");
                println!("Adaptive: --take-profit-bps 0..10000 (default 150, 0 disables) --take-profit-from T --immediate --maker-pct 0..100 (% of spread desks, default 25)");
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
    ensure!(
        population == "adaptive"
            || !(maker_pct.is_some() || immediate || profit.is_some() || profit_from.is_some()),
        "execution and profit options require --population adaptive"
    );
    ensure!(
        matches!(population.as_str(), "mixed" | "adaptive")
            || !(attribution || trend_share.is_some()),
        "trend-share and attribution require mixed or adaptive"
    );
    let maker_pct = maker_pct.unwrap_or(if population == "adaptive" { 25 } else { 0 });
    let family = match population.as_str() {
        "classic" => {
            ensure!(
                trader_pct.unwrap_or(0) == 0
                    && profile_seed.is_none()
                    && !common_prices
                    && risk
                    && settings.pool.is_none(),
                "classic uses the historical population, no profile options"
            );
            None
        }
        "control" => Some(Family::Control),
        "memory" => Some(Family::Memory),
        "mixed" => Some(Family::Mixed),
        "adaptive" => {
            let opts = Adaptive {
                patient: !immediate,
                two_sided: maker_pct > 0,
                take_profit_bps: profit.unwrap_or(Adaptive::default().take_profit_bps),
                take_profit_from: profit_from.unwrap_or(0),
            };
            ensure!(
                opts.take_profit_bps <= 10_000
                    && opts.take_profit_from < cfg.ticks
                    && (opts.take_profit_bps != 0 || profit_from.is_none()),
                "invalid take-profit threshold or activation tick"
            );
            ensure!(
                cfg.rules.max_actions_per_tick >= if opts.two_sided { 4 } else { 2 },
                "insufficient action budget for adaptive replacement"
            );
            Some(Family::Adaptive(opts))
        }
        _ => bail!("unknown population {population}"),
    };
    let defaults = settings.pool.unwrap_or(dividend_lab::Pool {
        trader_pct: if matches!(family, Some(Family::Mixed | Family::Adaptive(_))) {
            40
        } else {
            0
        },
        seed: seed ^ 0x91d0_4e72_ced1_4b23,
        trend_share: 50,
    });
    let pool = dividend_lab::Pool {
        trader_pct: trader_pct.unwrap_or(defaults.trader_pct),
        seed: profile_seed.unwrap_or(defaults.seed),
        trend_share: trend_share.unwrap_or(defaults.trend_share),
    };
    settings.pool = family.map(|_| pool);
    let members = settings.pool.map(|p| p.members(&cfg)).transpose()?;
    let makers = members
        .as_ref()
        .map(|m| pool.makers(&cfg, m, maker_pct))
        .transpose()?;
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
    let flows = flows::Attribution::new(audit.then_some(&learning));
    let mut shared = Shared::new_dividend_lab(&cfg, seed, &|name, start| {
        if let (Some(family), Some(m)) = (
            family,
            members.as_ref().and_then(|v| v[start.account_index]),
        ) {
            let family = if let Family::Adaptive(opts) = family {
                Family::Adaptive(Adaptive {
                    two_sided: makers.as_ref().unwrap()[start.account_index],
                    ..opts
                })
            } else {
                family
            };
            return Some(bots::dividend_lab::participant(
                start,
                timing,
                &ordinary,
                Assignment {
                    family,
                    trading_only: m.trading_only,
                    slot: m.style_slot,
                    seed: pool.seed,
                    common_prices,
                    risk,
                },
            ));
        }
        bots::dividend_lab::timed_factory(name, start, timing, &ordinary, &seats)
    })?;
    if audit {
        dividend_lab::enable_audit(&mut shared)?;
        shared.observer = Some(&learning);
    }
    if attribution {
        shared.observer = Some(&flows);
    } else if !audit && !full_tape {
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
    if attribution {
        flows.save(
            &shared,
            members.as_ref().unwrap(),
            makers.as_ref().unwrap(),
            &dir,
        )?;
        summary["attribution"] = true.into();
    }
    drop(shared);
    timing::save(&mut summary, &dir, timing, &ordinary, &seats)?;
    if audit {
        learning.save(&dir)?;
    }
    summary["variant"] = variant.clone().into();
    summary["population"] = serde_json::json!({"name":population,"trader_pct":if family.is_some(){pool.trader_pct}else{0},"seed":family.map(|_|pool.seed),"common_prices":common_prices,"drawdown":risk});
    if let Some(Family::Adaptive(opts)) = family {
        summary["population"]["adaptive"] = serde_json::to_value(opts)?;
        summary["population"]["maker_pct"] = maker_pct.into();
    }
    if trend_share.is_some() || pool.trend_share != 50 || population == "adaptive" {
        summary["population"]["trend_share"] = pool.trend_share.into();
    }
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
