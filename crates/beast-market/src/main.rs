mod adaptive;
mod arena;
mod baskets;
mod bots;
mod cashout;
mod championship;
mod dealers;
mod exchange;
mod model;
mod planner;
mod routes;
mod season;
#[cfg(test)]
mod tests;
mod use_value;
mod valuation;

use anyhow::{bail, Context, Result};
use model::Config;
use std::{env, fs, path::PathBuf};

fn main() -> Result<()> {
    let mut args = env::args().skip(1);
    let mut scenario = None;
    let mut output = None;
    let mut seed = None;
    let mut audit_mode = false;
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--audit" => audit_mode = true,
            "--out" => {
                output = Some(PathBuf::from(
                    args.next().context("--out requires a directory")?,
                ))
            }
            "--seed" => seed = Some(args.next().context("--seed requires an integer")?.parse()?),
            "-h" | "--help" => {
                println!(
                    "beast-market [scenario.toml] [--out DIRECTORY] [--seed INTEGER] [--audit]"
                );
                println!("Default: final results and closing checks. --audit: full logs and checks on every tick.");
                return Ok(());
            }
            s if !s.starts_with('-') && scenario.is_none() => scenario = Some(PathBuf::from(s)),
            _ => bail!("unknown argument {arg}"),
        }
    }
    let source = match scenario {
        Some(path) => {
            fs::read_to_string(&path).with_context(|| format!("reading {}", path.display()))?
        }
        None => include_str!("../scenarios/v16.toml").to_owned(),
    };
    let mut cfg: Config = toml::from_str(&source)?;
    if let Some(s) = seed {
        cfg.seed = s
    }
    cfg.validate()?;
    let dir = output.unwrap_or_else(|| {
        let version = if cfg
            .championship
            .is_some_and(|c| c.equipment_lifetime_ticks.is_some())
        {
            "v16"
        } else if cfg.championship.and_then(|c| c.cashout).is_some() {
            "v15"
        } else if cfg.two_sided_quotes {
            "v14"
        } else if cfg.recipe() == model::Recipe::FiveLevelTiers {
            "v13"
        } else if cfg.graded_durability || cfg.procurement_percent > 0 {
            "v12"
        } else if cfg.equipment_planner_percent > 0
            || cfg.championship.is_some_and(|c| c.uniform_matchups)
        {
            "v11"
        } else if cfg.recipe() == model::Recipe::MaterialIntensive
            || cfg.valuation_history_ticks > 0
            || cfg.base_prices_cents != model::default_base_prices()
        {
            "v10"
        } else if cfg.recipe() == model::Recipe::SmallSteps {
            "v9"
        } else if cfg.championship.is_some() {
            "v8"
        } else if cfg.beast_loot {
            "v7"
        } else if cfg.planner_percent > 0 {
            "v6"
        } else if cfg.adaptive_market {
            "v5"
        } else if cfg.arena_rules == model::ArenaRules::Open {
            "v4"
        } else if cfg.use_value_percent == 0 && !cfg.allow_forging && cfg.entry_fee_cents == 0 {
            "v2"
        } else {
            "v3"
        };
        PathBuf::from(format!("runs/beast-{version}-{}", cfg.seed))
    });
    let summary = season::run(&cfg, &dir, audit_mode)?;
    println!(
        "{} tables, {} trades, {} upgrades; report in {}",
        summary["ledger"]["tables"],
        summary["trades"],
        summary["upgrades"],
        dir.display()
    );
    Ok(())
}
