//! Opt-in experiments. The historical ten-stock CLI never enables these
//! defaults and keeps the original output schema.
use super::pressure;
use anyhow::{ensure, Result};
use bots::dividend_lab::five::{Behavior, LearnQuotes, Roster, Succession};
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
    pub rights: Option<market::dividend_lab::Rights>,
    pub growth: Option<String>,
    pub growth_ticks: Option<u32>,
    pub growth_waves: bool,
    pub cycle: bool,
    pub entry_cash: Option<u32>,
    pub harvest_pct: Option<u32>,
    pub rebate_pct: Option<u32>,
    pub succession: Option<Succession>,
    pub flat: bool,
    pub fixed: bool,
    pub entry_risk: bool,
    pub unwind_pct: Option<u32>,
    pub no_pairs: bool,
    pub blind: bool,
    pub legacy: bool,
    pub pace_sales: bool,
    pub maker_reserve: bool,
    pub maker_budget: bool,
    pub cash_rebid: bool,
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
    /// A direct route to the evolving five-stock world. Resolve defaults
    /// after parsing so explicit values win in either argument order.
    pub fn world(&mut self, trail_pct: &mut Option<u32>) {
        self.enabled = true;
        self.ticks.get_or_insert(600_000);
        self.rights.get_or_insert(market::dividend_lab::Rights {
            pct: 60,
            tenure: 12_000,
        });
        self.growth.get_or_insert_with(|| "S5=10".into());
        self.growth_waves = true;
        self.succession.get_or_insert(Succession::Merit);
        self.entry_cash.get_or_insert(3000);
        self.cash_rebid = true;
        self.maker_budget |= !self.legacy;
        trail_pct.get_or_insert(40);
    }

    fn capital_enabled(&self) -> bool {
        self.cycle
            || self.entry_cash.is_some()
            || self.harvest_pct.is_some()
            || self.rebate_pct.is_some()
            || self.succession.is_some()
    }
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
                    && self.rights.is_none()
                    && self.growth.is_none()
                    && self.growth_ticks.is_none()
                    && !self.growth_waves
                    && !self.capital_enabled()
                    && self.unwind_pct.is_none()
                    && !self.flat
                    && !self.fixed
                    && !self.entry_risk
                    && !self.no_pairs
                    && !self.blind
                    && !self.legacy
                    && !self.pace_sales
                    && !self.maker_reserve
                    && !self.maker_budget
                    && !self.cash_rebid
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
        ensure!(
            !self.legacy || !self.maker_reserve,
            "--maker-reserve requires guarded maker quotes"
        );
        ensure!(
            !self.maker_budget || (!self.legacy && population == "adaptive"),
            "--maker-budget requires adaptive guarded quotes"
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
        if let Some(r) = self.rights {
            five.rights = Some(r);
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
        five.growth_waves |= self.growth_waves;
        if let Some(n) = self.growth_ticks {
            five.growth_ticks = Some(n);
        }
        if self.flat {
            five.regimes = None;
        }
        if self.fixed {
            five.turnover = None;
        }
        if self.capital_enabled() {
            let c = five.capital.get_or_insert_with(Default::default);
            if let Some(n) = self.entry_cash {
                c.entry_cents = i64::from(n) * 100;
            }
            if let Some(n) = self.harvest_pct {
                c.withdraw_pct = n;
            }
            if let Some(n) = self.rebate_pct {
                c.refund_pct = n;
            }
        }
        if self.succession.is_some_and(|s| s != Succession::Inherit) {
            ensure!(
                !self.entry_risk
                    && five.turnover.is_some_and(|t| t.review_ticks.is_some())
                    && cfg.schedule.max_tick_skew <= bots::dividend_lab::five::DELAY,
                "strategy succession needs regular reviews and max_tick_skew <=64"
            );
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
            pace_sales: self.pace_sales,
            maker_reserve: self.maker_reserve,
            maker_budget: self.maker_budget,
            cash_rebid: self.cash_rebid,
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
                        let distributions =
                            e.statement.map_or(0, |s| s.withdrawn) - e.entry_withdrawn.unwrap_or(0);
                        recent_only += usize::from(e.equity + distributions >= e.entry_equity);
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
        if !summary["settings"]["five"]["capital"].is_null() {
            summary["population"]["succession"] = json!(self.succession.unwrap_or_default());
            summary["population"]["role_order"] = json!(bots::dividend_lab::five::STYLES);
            summary["population"]["group_basis"] = "opening strategy".into();
        }
        summary["population"]["pair_aware"] = self.behavior().aware.into();
        summary["population"]["guard_quotes"] = self.behavior().guard_quotes.into();
        if self.cash_rebid {
            summary["population"]["cash_rebid"] = true.into();
        }
        if self.maker_budget {
            summary["population"]["maker_budget"] = true.into();
        }
        if self.maker_reserve {
            summary["population"]["maker_reserve"] = true.into();
        }
        if self.pace_sales {
            summary["population"]["pace_sales"] = true.into();
        }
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

pub fn print_world(summary: &Value) {
    println!("股票    收盘(元)    最大回撤    期末分红中心(千分之一分)    有资格持股户/全部持股户");
    for s in summary["stocks"].as_array().unwrap() {
        let price = s["close"]
            .as_i64()
            .map_or_else(|| "—".into(), |x| format!("{:.2}", x as f64 / 100.));
        let risk = s["max_drawdown"]
            .as_f64()
            .map_or_else(|| "—".into(), |x| format!("{:.2}%", x * 100.));
        println!(
            "{:<5} {:>10} {:>11} {:>19.3} {:>21}/{}",
            s["stock"].as_str().unwrap(),
            price,
            risk,
            s["closing_center"].as_f64().unwrap(),
            s["eligible_holders"].as_u64().unwrap(),
            s["holders"]
        );
    }
    let roster = &summary["roster"];
    println!(
        "交易人数最低 {}，期末 {}，退出 {} 人次，补位 {} 人次",
        roster["min_trading"], roster["end_trading"], roster["exits"], roster["entries"]
    );
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn world_combines_real_strategies_and_preserves_explicit_overrides() {
        let mut preset = Options::default();
        assert!(!preset.enabled && !preset.capital_enabled() && !preset.maker_budget);
        let mut trail = None;
        preset.world(&mut trail);
        assert!(preset.enabled && preset.maker_budget && preset.cash_rebid);
        assert_eq!(preset.growth.as_deref(), Some("S5=10"));
        assert!(preset.growth_waves);
        assert_eq!(preset.ticks, Some(600_000));
        assert_eq!(preset.rights.map(|r| (r.pct, r.tenure)), Some((60, 12_000)));
        assert_eq!(trail, Some(40));
        assert!(preset.succession == Some(Succession::Merit));
        assert_eq!(preset.entry_cash, Some(3000));
        assert!(preset.harvest_pct.is_none() && preset.rebate_pct.is_none());

        let mut custom = Options {
            ticks: Some(7000),
            rights: Some(market::dividend_lab::Rights { pct: 40, tenure: 0 }),
            entry_cash: Some(0),
            growth: Some("S5=1".into()),
            succession: Some(Succession::Inherit),
            ..Options::default()
        };
        let mut disabled = Some(0);
        custom.world(&mut disabled);
        assert_eq!(custom.ticks, Some(7000));
        assert_eq!(custom.growth.as_deref(), Some("S5=1"));
        assert_eq!(custom.rights.map(|r| (r.pct, r.tenure)), Some((40, 0)));
        assert_eq!(disabled, Some(0));
        assert_eq!(custom.entry_cash, Some(0));
        assert!(custom.succession == Some(Succession::Inherit));
    }
}
