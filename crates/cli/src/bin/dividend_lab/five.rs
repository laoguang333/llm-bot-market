//! Opt-in experiments. The historical ten-stock CLI never enables these
//! defaults and keeps the original output schema.
use super::pressure;
use anyhow::{ensure, Result};
use bots::dividend_lab::five::{Behavior, LearnQuotes, Roster};
use market::{config::Config, dividend_lab::Settings};
use serde::Serialize;
use serde_json::{json, Value};
use std::{
    io::BufWriter,
    path::{Path, PathBuf},
};

#[derive(Default)]
pub struct Options {
    pub enabled: bool,
    pub ticks: Option<u32>,
    pub growth: Option<String>,
    pub flat: bool,
    pub fixed: bool,
    pub entry_risk: bool,
    pub unwind_pct: Option<u32>,
    pub no_pairs: bool,
    pub blind: bool,
    pub legacy: bool,
    pub learn: LearnQuotes,
    pub confirm_pct: Option<u32>,
    pub short_trend_pct: Option<u32>,
}

#[derive(Serialize)]
struct Change {
    tick: u32,
    trading: usize,
    unwinding: usize,
    vacant: usize,
}

impl Options {
    pub fn path(&self, scenario: Option<PathBuf>) -> Result<PathBuf> {
        ensure!(
            !self.enabled || scenario.is_none(),
            "choose --five or --scenario FILE"
        );
        Ok(scenario.unwrap_or_else(|| {
            if self.enabled {
                "scenarios/dividend-five.toml".into()
            } else {
                "scenarios/dividend-lab.toml".into()
            }
        }))
    }

    pub fn configure(
        &self,
        cfg: &mut Config,
        s: &mut Settings,
        population: &str,
        pressure: &mut pressure::Options,
        variant: &str,
    ) -> Result<()> {
        let Some(five) = s.five.as_mut() else {
            ensure!(
                !self.enabled
                    && self.ticks.is_none()
                    && self.growth.is_none()
                    && self.unwind_pct.is_none()
                    && !self.flat
                    && !self.fixed
                    && !self.entry_risk
                    && !self.no_pairs
                    && !self.blind
                    && !self.legacy
                    && self.learn == LearnQuotes::Off
                    && self.confirm_pct.is_none()
                    && self.short_trend_pct.is_none(),
                "these controls require the five-stock scenario"
            );
            return Ok(());
        };
        ensure!(
            matches!(population, "mixed" | "adaptive"),
            "five uses mixed or adaptive strategies"
        );
        ensure!(
            !self.legacy || self.learn == LearnQuotes::Off,
            "choose --learn-quotes or --legacy-quotes"
        );
        let supported = matches!(
            variant,
            "base"
                | "samples"
                | "chart-only"
                | "swap"
                | "clear"
                | "clear-samples"
                | "equal-view"
                | "memory"
                | "capital"
        );
        ensure!(supported,
            "use --flat-centers to remove five-stock regimes, or --variant base|samples|chart-only|swap|clear|clear-samples|equal-view|memory|capital");
        ensure!(
            !(self.no_pairs && self.blind),
            "choose --no-pairs or --ignore-pairs"
        );
        ensure!(
            self.confirm_pct.unwrap_or_default() <= 100,
            "--confirm-pct requires 0..100"
        );
        ensure!(
            self.short_trend_pct.unwrap_or_default() <= 100,
            "--short-trend-pct requires 0..100"
        );
        if let Some(t) = self.ticks {
            ensure!(
                (1..=market::dividend_lab::MAX_FIVE_TICKS).contains(&t),
                "--ticks requires 1..600000"
            );
            cfg.ticks = t;
        }
        if let Some(g) = &self.growth {
            let (stock, multiple) = g
                .split_once('=')
                .ok_or_else(|| anyhow::anyhow!("use --growth S5=10"))?;
            five.growth = Some(market::dividend_lab::Growth {
                stock: cfg.stock_index(stock)?,
                multiple: multiple.parse()?,
            });
        }
        if self.flat {
            five.regimes = None;
        }
        if self.fixed {
            five.turnover = None;
        }
        if self.entry_risk {
            ensure!(
                five.turnover.is_some(),
                "--entry-risk requires an adjustable roster"
            );
            five.turnover.as_mut().unwrap().review_ticks = None;
        }
        if let Some(n) = self.unwind_pct {
            ensure!(
                five.turnover.is_some() && n <= 100,
                "--unwind-pct requires turnover and 0..100"
            );
            five.turnover.as_mut().unwrap().unwind_pct = n;
        }
        if self.no_pairs {
            cfg.combos.clear();
        }
        if population == "adaptive" {
            pressure.holders.get_or_insert(30);
            if *pressure.rush.get_or_insert(50) > 0 {
                pressure.post_bps.get_or_insert(25);
                pressure.breakout = true;
            }
        }
        Ok(())
    }

    pub fn behavior(&self) -> Behavior {
        Behavior {
            aware: !self.blind && !self.no_pairs,
            guard_quotes: !self.legacy,
            learn_quotes: self.learn,
            confirm_pct: self.confirm_pct.unwrap_or(55),
            short_trend_pct: self.short_trend_pct.unwrap_or(70),
        }
    }

    pub fn save(
        &self,
        summary: &mut Value,
        dir: &Path,
        roster: Option<&Roster>,
        size: usize,
    ) -> Result<()> {
        let floor = roster.map_or(size, |r| r.floor);
        let events = roster.map(|r| r.take_events()).unwrap_or_default();
        let (mut stops, mut exits, mut entries) = (0usize, 0usize, 0usize);
        let (mut reviews, mut recent_only) = (0usize, 0usize);
        let (mut min, mut max_closing, mut max_vacant) = (size, 0, 0);
        let mut changes = vec![Change {
            tick: 0,
            trading: size,
            unwinding: 0,
            vacant: 0,
        }];
        for batch in events.chunk_by(|a, b| a.tick == b.tick) {
            for e in batch {
                match e.kind {
                    "review" => reviews += 1,
                    "stop" => {
                        stops += 1;
                        recent_only += usize::from(e.equity >= e.entry_equity);
                    }
                    "exit" => exits += 1,
                    "entry" => entries += 1,
                    _ => unreachable!(),
                }
            }
            if batch.iter().all(|e| e.kind == "review") {
                continue;
            }
            ensure!(
                entries <= exits && exits <= stops && stops - entries <= size - floor,
                "invalid five-stock headcount"
            );
            let unwinding = stops - exits;
            let vacant = exits - entries;
            let trading = size - unwinding - vacant;
            min = min.min(trading);
            max_vacant = max_vacant.max(vacant);
            max_closing = max_closing.max(unwinding);
            changes.push(Change {
                tick: batch[0].tick,
                trading,
                unwinding,
                vacant,
            });
        }
        let last = changes.last().unwrap();
        let stats = json!({"initial":size,"floor":floor,"min_trading":min,"min_present":size-max_vacant,
            "max_unwinding":max_closing,"max_vacant":max_vacant,"stops":stops,"exits":exits,"entries":entries,
            "reviews":reviews,"recent_only":recent_only,
            "end_trading":last.trading,"end_unwinding":last.unwinding,"end_vacant":last.vacant});
        summary["roster"] = stats;
        summary["population"]["pair_aware"] = self.behavior().aware.into();
        summary["population"]["guard_quotes"] = self.behavior().guard_quotes.into();
        if self.learn != LearnQuotes::Off {
            summary["population"]["learn_quotes"] = json!(self.learn);
        }
        summary["population"]["confirm_pct"] = self.behavior().confirm_pct.into();
        summary["population"]["short_trend_pct"] = self.behavior().short_trend_pct.into();
        #[derive(Serialize)]
        struct Log<'a> {
            changes: Vec<Change>,
            events: &'a [bots::dividend_lab::five::Event],
        }
        let mut out = BufWriter::new(std::fs::File::create(dir.join("roster.json"))?);
        serde_json::to_writer(
            &mut out,
            &Log {
                changes,
                events: &events,
            },
        )?;
        std::io::Write::flush(&mut out)?;
        Ok(())
    }
}
