use anyhow::{bail, ensure, Result};
use bots::dividend_lab::activity::{Counts, Execution, Mode, Recorder, Sessions, Settings, Shift};
use serde_json::{json, Value};
use std::path::Path;

#[derive(Default)]
pub struct Options {
    pub activity: Option<String>,
    pub execution: Option<String>,
    pub min: Option<u32>,
    pub max: Option<u32>,
    pub clusters: Option<u32>,
    pub seed: Option<u64>,
    pub continuous_seats: bool,
    pub sessions: Option<Sessions>,
}

pub fn parse_sessions(value: &str) -> Result<Sessions> {
    let parts: Vec<_> = value.split(':').collect();
    ensure!(
        parts.len() == 3,
        "use --sessions DAY_LENGTH:QUIET_TICKS:LIMITED_PCT"
    );
    Ok(Sessions {
        period: parts[0].parse()?,
        closed: parts[1].parse()?,
        limited_pct: parts[2].parse()?,
    })
}

pub fn shifts(ordinary: &Recorder, seats: &Recorder) -> Vec<Shift> {
    let mut shifts = ordinary.shifts();
    shifts.extend(seats.shifts());
    shifts.sort_unstable_by_key(|s| s.account);
    shifts
}

impl Options {
    pub fn settings(&self, seed: u64, ticks: u32, n: usize) -> Result<Settings> {
        let mode = match self.activity.as_deref().unwrap_or("clustered") {
            "fixed" => Mode::Fixed,
            "independent" => Mode::Independent,
            "clustered" => Mode::Clustered,
            _ => bail!("--activity must be fixed, independent or clustered"),
        };
        let execution = match self.execution.as_deref() {
            Some("rotate") => Execution::Rotate,
            Some("follow") => Execution::Follow,
            None if mode == Mode::Fixed => Execution::Rotate,
            None => Execution::Follow,
            _ => bail!("--execution must be rotate or follow"),
        };
        let settings = Settings {
            mode,
            execution,
            sessions: self.sessions,
            min_active: self.min.unwrap_or(20),
            max_active: self.max.unwrap_or(80),
            clusters: self.clusters.unwrap_or(8),
            continuous_seats: self.continuous_seats || mode == Mode::Fixed,
            seed: self.seed.unwrap_or(seed ^ 0xd18e_4dd8_eb01_749b),
        };
        settings.validate(ticks, n).map_err(anyhow::Error::msg)?;
        Ok(settings)
    }
}

/// Write personal calendars without running a game or instrumenting normal decisions.
pub fn export_windows(cfg: &market::config::Config, settings: Settings, dir: &Path) -> Result<()> {
    use std::io::{BufWriter, Write};
    let Some(sessions) = settings.sessions else {
        bail!("offline export requires trading sessions");
    };
    ensure!(settings.mode != Mode::Fixed, "no windows for fixed timing");
    std::fs::create_dir(dir)?;
    let mut w = BufWriter::new(std::fs::File::create_new(dir.join("windows.jsonl"))?);
    serde_json::to_writer(&mut w, &json!({"settings": settings, "ticks": cfg.ticks}))?;
    writeln!(w)?;
    let mut account = 0;
    for group in &cfg.bots {
        if group.bot == "learner" {
            let every = group.params.get("every").copied().unwrap_or(3.) as u32;
            ensure!(every > 0, "invalid trading interval");
            for slot in account..account + group.count {
                let spans = sessions.audit_windows(settings, slot, cfg.ticks, every);
                serde_json::to_writer(&mut w, &(slot, spans))?;
                writeln!(w)?;
            }
        }
        account += group.count;
    }
    w.flush()?;
    Ok(())
}

fn totals(rows: &[Counts], recorder: &Recorder) -> Value {
    let sum = |f: fn(&Counts) -> u32| rows.iter().map(|v| u64::from(f(v))).sum::<u64>();
    json!({
        "planned": recorder.planned(),
        "active": sum(|r| r.active),
        "entered": sum(|r| r.entered),
        "actions": sum(|r| r.actions),
        "rechecks": sum(|r| r.rechecks),
        "progressed": sum(|r| r.progressed),
        "unfilled": sum(|r| r.unfilled),
        "delayed_fills": sum(|r| r.delayed_fills),
        "repriced": sum(|r| r.repriced),
    })
}

pub fn save(
    summary: &mut Value,
    dir: Option<market::dividend_lab::Reports<'_>>,
    settings: Settings,
    ordinary: &Recorder,
    seats: &Recorder,
    audit: bool,
) -> Result<()> {
    let people = ordinary.finish();
    let other = seats.finish();
    let mut timing = json!({
        "settings":settings, "ordinary":totals(&people,ordinary), "seats":totals(&other,seats)
    });
    let groups = summary["groups"].as_object().unwrap();
    for label in ["ordinary", "seats"] {
        let select = |key: &str| {
            groups
                .iter()
                .filter(|(name, _)| {
                    (matches!(name.as_str(), "chart" | "oracle")
                        || market::dividend_lab::FUND_NAMES.contains(&name.as_str()))
                        == (label == "seats")
                })
                .map(|(_, g)| g[key].as_u64().unwrap())
                .sum::<u64>()
        };
        let calls = select("decisions");
        let rested = select("rested");
        let skipped = select("skipped");
        let (vacant, unstaffed) = if summary["settings"]["five"].is_object() {
            (select("vacant"), select("vacant_decisions"))
        } else {
            (0, 0)
        };
        if audit {
            let active = timing[label]["active"].as_u64().unwrap();
            let planned = timing[label]["planned"].as_u64().unwrap();
            ensure!(
                calls + rested + vacant + skipped
                    == summary["ticks"].as_u64().unwrap() * select("count"),
                "missing account time"
            );
            ensure!(
                unstaffed <= vacant
                    && active + unstaffed <= planned
                    && planned - active - unstaffed <= skipped,
                "incorrect decision budget"
            );
            if settings.mode != Mode::Fixed {
                ensure!(calls == active, "unexpected full decisions outside windows");
            }
        }
        timing[label]["callbacks"] = calls.into();
        timing[label]["rested"] = rested.into();
        if summary["settings"]["five"].is_object() {
            timing[label]["vacant"] = vacant.into();
            timing[label]["vacant_decisions"] = unstaffed.into();
        }
        timing[label]["skipped"] = skipped.into();
    }
    if settings.sessions.is_some() {
        let shifts = shifts(ordinary, seats);
        let mut counts = std::collections::BTreeMap::new();
        for shift in &shifts {
            *counts.entry(shift.group).or_insert(0usize) += 1;
        }
        timing["shifts"] = json!(counts);
        if let Some(dir) = dir {
            dir.json("shifts.json", &shifts)?;
        }
    }
    summary["activity"] = timing;
    let Some(dir) = dir else {
        return Ok(());
    };
    if let Some((account, rows)) = ordinary.take_audit() {
        dir.json("session.json", &json!({"account":account,"decisions":rows}))?;
    }
    // Stream by reference instead of constructing a second JSON tree per tick.
    #[derive(serde::Serialize)]
    struct Activity<'a> {
        ordinary: &'a [Counts],
        seats: &'a [Counts],
    }
    dir.json(
        "activity.json",
        &Activity {
            ordinary: &people,
            seats: &other,
        },
    )
}
