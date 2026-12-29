//! Live five-stock preset, research controls and explicit compatibility presets.
use super::pressure;
use anyhow::{ensure, Result};
use bots::dividend_lab::activity::Sessions;
use bots::dividend_lab::five::{Behavior, LearnQuotes, Roster, Succession};
use market::{
    config::Config,
    dividend_lab::{contest, Settings, MAX_FIVE_TICKS},
};
use serde::Serialize;
use serde_json::{json, Value};
use std::path::PathBuf;

// Keep the 1,200 settlement ticks per day. The live session fits three
// 360-tick candles. Historical presets and V4 branch plans retain their clock.
pub(super) const HISTORICAL_SESSION: Sessions = Sessions {
    period: 1200,
    closed: 240,
    limited_pct: 70,
};
const LIVE_SESSION: Sessions = Sessions {
    closed: 120,
    ..HISTORICAL_SESSION
};

#[derive(Default)]
pub struct Options {
    pub enabled: bool,
    pub revised: bool,
    pub contest_round: Option<usize>,
    pub ticks: Option<u32>,
    pub rights: Option<market::dividend_lab::Rights>,
    pub growth: Option<String>,
    pub growth_ticks: Option<u32>,
    pub growth_waves: bool,
    pub cycle: bool,
    pub sessions: Option<Sessions>,
    pub earnings_cycles: bool,
    pub reinvest_pct: Option<u32>,
    pub redeem_pct: Option<u32>,
    pub entry_cash: Option<u32>,
    pub divisor: Option<u32>,
    pub income_days: Option<u32>,
    pub stock_pct: Option<u32>,
    pub hold_pct: Option<u32>,
    pub investor_pct: Option<u32>,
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
    pub classic_pct: u32,
    pub classic_trail_pct: u32,
    pub turtle_reset_pct: u32,
}

#[derive(Serialize)]
struct Change {
    tick: u32,
    trading: usize,
    unwinding: usize,
    vacant: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    holding: Option<usize>,
}

impl Options {
    /// Contest comparisons use the live dividend rules and trading behavior,
    /// with the same original account and capital throughout a game.
    pub fn contest(&mut self, round: usize) -> Result<()> {
        ensure!(round <= contest::ROUNDS, "--contest-round requires 0..20");
        for group in 1..=round {
            ensure!(
                bots::dividend_lab::contest::available(group),
                "contest round {round} unavailable: A{group} is not registered"
            );
        }
        self.contest_round = Some(round);
        self.growth_ticks = Some(MAX_FIVE_TICKS);
        self.fixed = true;
        self.entry_cash = None;
        self.stock_pct = None;
        self.hold_pct = None;
        self.investor_pct = None;
        self.succession = None;
        self.maker_budget = false;
        self.maker_reserve = false;
        Ok(())
    }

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

    fn session_defaults(&mut self, fixed_clock: bool) {
        if !fixed_clock {
            self.sessions.get_or_insert(if self.revised {
                LIVE_SESSION
            } else {
                HISTORICAL_SESSION
            });
        }
        self.earnings_cycles = true;
    }

    pub fn open_world(&mut self, fixed_clock: bool) {
        self.session_defaults(fixed_clock);
        self.divisor.get_or_insert(10);
        self.income_days.get_or_insert(6);
        if self.harvest_pct.unwrap_or(0) == 0 && self.reinvest_pct.unwrap_or(0) == 0 {
            self.stock_pct.get_or_insert(35);
            self.hold_pct.get_or_insert(35);
            self.investor_pct.get_or_insert(70);
        }
    }

    /// Only the evolving preset changes. Explicit zero always wins and
    /// suppresses dependent defaults, in any CLI flag order.
    pub fn live_strategies(
        &mut self,
        public: bool,
        classic: Option<u32>,
        trail: Option<u32>,
        reset: Option<u32>,
    ) {
        let daily = self.revised && self.sessions.is_some() && public;
        self.classic_pct = classic.unwrap_or(if daily { 60 } else { 0 });
        self.classic_trail_pct = trail.unwrap_or(if daily && self.classic_pct > 0 {
            100
        } else {
            0
        });
        self.turtle_reset_pct = reset.unwrap_or(if daily && self.classic_trail_pct > 0 {
            100
        } else {
            0
        });
        if self.revised && !self.legacy {
            self.maker_reserve = true;
            if self.learn == LearnQuotes::Off {
                self.learn = LearnQuotes::Both;
            }
        }
    }

    /// Timing strata draw independently. In a small population each can
    /// contribute a single desk of the same subtype. Restore the missing
    /// sibling without moving any desk between families or activity windows.
    pub fn include_both_styles(&self, desks: &mut [Option<usize>]) {
        if !self.revised {
            return;
        }
        for family in 0..2 {
            let mut selected = desks.iter_mut().flatten().filter(|k| **k / 2 == family);
            let Some(first) = selected.next() else {
                continue;
            };
            let Some(second) = selected.next() else {
                continue;
            };
            if *first == *second && selected.all(|k| *k == *first) {
                *second ^= 1;
            }
        }
    }

    pub fn next_world(&mut self, fixed_clock: bool, public: bool) {
        self.session_defaults(fixed_clock);
        if *self.harvest_pct.get_or_insert(70) > 0 && public {
            self.reinvest_pct.get_or_insert(60);
        }
    }

    fn open_capital(&self) -> bool {
        self.stock_pct.is_some() || self.hold_pct.is_some() || self.investor_pct.is_some()
    }

    fn capital_enabled(&self) -> bool {
        self.cycle
            || self.classic_pct > 0
            || self.classic_trail_pct > 0
            || self.turtle_reset_pct > 0
            || self.open_capital()
            || self.entry_cash.is_some()
            || self.harvest_pct.is_some()
            || self.rebate_pct.is_some()
            || self.reinvest_pct.is_some()
            || self.redeem_pct.is_some()
            || self.succession.is_some()
    }
    pub fn path(&self, scenario: Option<PathBuf>) -> Result<PathBuf> {
        ensure!(
            !self.enabled || scenario.is_none(),
            "choose --five or --scenario FILE"
        );
        Ok(scenario.unwrap_or_else(|| "scenarios/dividend-five.toml".into()))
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
                    && self.divisor.is_none()
                    && self.income_days.is_none()
                    && self.rights.is_none()
                    && self.growth.is_none()
                    && self.growth_ticks.is_none()
                    && !self.growth_waves
                    && !self.capital_enabled()
                    && !self.earnings_cycles
                    && self.sessions.is_none()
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
        if let Some(round) = self.contest_round {
            contest::arrange(cfg)?;
            five.contest_round = Some(round);
        }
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
        ensure!(
            self.income_days.unwrap_or(0) <= 20,
            "--income-days requires 0..20"
        );
        if let Some(n) = self.divisor {
            ensure!((1..=100).contains(&n), "--dividend-divisor requires 1..100");
            let scale = cfg
                .world
                .dividend_scale
                .checked_mul(i64::from(n))
                .ok_or_else(|| anyhow::anyhow!("dividend scale overflow"))?;
            cfg.world.dividend_scale = scale;
            cfg.world.combo_scale = scale;
        }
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
        let (period, closed) = self.sessions.map_or((1200, 0), |s| (s.period, s.closed));
        ensure!(self.classic_pct <= 100, "--classic-pct requires 0..100");
        ensure!(
            self.classic_trail_pct <= 100 && (self.classic_trail_pct == 0 || self.classic_pct > 0),
            "--classic-trail-pct requires 0..100 and an enabled --classic-pct"
        );
        ensure!(
            self.turtle_reset_pct <= 100
                && (self.turtle_reset_pct == 0 || self.classic_trail_pct > 0),
            "--turtle-reset-pct requires 0..100 and an enabled --classic-trail-pct"
        );
        ensure!(
            self.classic_pct == 0 || self.sessions.is_some(),
            "--classic-pct needs --five-world or --five with --sessions"
        );
        if self.earnings_cycles {
            five.earnings_cycles = Some(market::dividend_lab::EarningsCycles { period, closed });
            // The historical 420..1300 tick leg would typically reverse within
            // one 1200-tick session. Allow both short and multi-day moves.
            if let Some(r) = &mut five.regimes {
                r.duration = [
                    period.saturating_mul(3) / 4,
                    period.saturating_mul(7).min(100_000),
                ];
            }
        }
        if self.flat {
            five.regimes = None;
        }
        if self.fixed {
            five.turnover = None;
        }
        if self.open_capital() {
            five.open_capital = Some(market::dividend_lab::OpenCapital {
                period,
                stock_pct: self.stock_pct.unwrap_or(0),
                hold_pct: self.hold_pct.unwrap_or(0),
                investor_pct: self.investor_pct.unwrap_or(0),
            });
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
            if let Some(pct) = self.reinvest_pct {
                if pct > 0 && self.harvest_pct.is_none() && c.withdraw_pct == 0 {
                    c.withdraw_pct = 70;
                }
                five.reinvestment = (pct > 0).then(|| market::dividend_lab::Reinvestment {
                    period,
                    pct,
                    redeem_pct: self.redeem_pct.unwrap_or(3),
                });
            }
            if let Some(r) = self.redeem_pct {
                ensure!(r <= 100, "--redeem-pct requires 0..100");
                five.reinvestment
                    .as_mut()
                    .ok_or_else(|| anyhow::anyhow!("--redeem-pct needs --reinvest-pct above zero"))?
                    .redeem_pct = r;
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

    pub fn role_names(&self) -> &'static [&'static str] {
        use bots::dividend_lab::five::{BASE_STYLES, STYLES};
        if let Some(round) = self.contest_round {
            &bots::dividend_lab::contest::STYLES[..3 + round]
        } else if self.classic_pct > 0 {
            &STYLES
        } else {
            &STYLES[..BASE_STYLES]
        }
    }

    pub fn behavior(&self) -> Behavior {
        Behavior {
            revised: self.revised,
            charts: None,
            classic_exits: bots::dividend_lab::styles::ClassicExits {
                trail_pct: self.classic_trail_pct,
                turtle_reset_pct: self.turtle_reset_pct,
            },
            aware: !self.blind && !self.no_pairs,
            guard_quotes: !self.legacy,
            pace_sales: self.pace_sales,
            maker_reserve: self.maker_reserve,
            maker_budget: self.maker_budget,
            cash_rebid: self.cash_rebid,
            learn_quotes: self.learn,
            confirm_pct: self.confirm_pct.unwrap_or(55),
            short_trend_pct: self.short_trend_pct.unwrap_or(70),
            income_ticks: self
                .income_days
                .unwrap_or(0)
                .saturating_mul(self.sessions.map_or(1200, |s| s.period)),
        }
    }

    pub fn save(
        &self,
        summary: &mut Value,
        dir: Option<market::dividend_lab::Reports<'_>>,
        roster: Option<&Roster>,
        size: usize,
        audit: bool,
    ) -> Result<()> {
        let floor = roster.map_or(size, |r| r.floor);
        let events = roster.map(|r| r.take_events()).unwrap_or_default();
        let (mut stops, mut exits, mut entries) = (0usize, 0usize, 0usize);
        let (mut reviews, mut recent_only) = (roster.map_or(0, Roster::omitted_reviews), 0usize);
        let (mut min, mut max_closing, mut max_vacant) = (size, 0, 0);
        let open = !summary["settings"]["five"]["open_capital"].is_null();
        let mut waiting = std::collections::BTreeSet::new();
        let (mut holds, mut resumed, mut released, mut expired, mut peak_waiting) =
            (0usize, 0usize, 0usize, 0usize, 0usize);
        let mut changes = vec![Change {
            tick: 0,
            trading: size,
            unwinding: 0,
            vacant: 0,
            holding: open.then_some(0),
        }];
        for batch in events.chunk_by(|a, b| a.tick == b.tick) {
            for e in batch {
                match e.kind {
                    "review" => reviews += 1,
                    "hold" => {
                        let added = waiting.insert(e.account);
                        if audit {
                            ensure!(open && added, "duplicate hold");
                        }
                        holds += 1;
                    }
                    "resume" | "release" => {
                        let removed = waiting.remove(&e.account);
                        if audit {
                            ensure!(removed, "resumption without hold");
                        }
                        resumed += usize::from(e.kind == "resume");
                        released += usize::from(e.kind == "release");
                    }
                    "stop" => {
                        expired += usize::from(waiting.remove(&e.account));
                        stops += 1;
                        let distributions = e.statement.map_or(0, |s| s.withdrawn - s.deposited)
                            - e.entry_withdrawn.unwrap_or(0)
                            + e.entry_deposited;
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
            if audit {
                ensure!(
                    entries <= exits
                        && exits <= stops
                        && stops - entries + waiting.len() <= size - floor,
                    "invalid five-stock headcount"
                );
            }
            let unwinding = stops - exits;
            let vacant = exits - entries;
            let trading = size - unwinding - vacant - waiting.len();
            peak_waiting = peak_waiting.max(waiting.len());
            min = min.min(trading);
            max_vacant = max_vacant.max(vacant);
            max_closing = max_closing.max(unwinding);
            changes.push(Change {
                tick: batch[0].tick,
                trading,
                unwinding,
                vacant,
                holding: open.then_some(waiting.len()),
            });
        }
        let last = changes.last().unwrap();
        let stats = json!({"initial":size,"floor":floor,"min_trading":min,"min_present":size-max_vacant,
            "max_unwinding":max_closing,"max_vacant":max_vacant,"stops":stops,"exits":exits,"entries":entries,
            "reviews":reviews,"recent_only":recent_only,
            "end_trading":last.trading,"end_unwinding":last.unwinding,"end_vacant":last.vacant});
        summary["roster"] = stats;
        if let Some(round) = self.contest_round {
            summary["contest_round"] = round.into();
            summary["population"]["role_order"] = json!(self.role_names());
            summary["population"]["group_basis"] = "fixed account".into();
        }
        if open {
            summary["roster"]["waits"] = json!({"started":holds,"recovered":resumed,"released":released,"stopped":expired,"peak":peak_waiting,"pending":waiting.len()});
        }
        if !summary["settings"]["five"]["capital"].is_null() {
            summary["population"]["succession"] = json!(self.succession.unwrap_or_default());
            summary["population"]["role_order"] = json!(self.role_names());
            if summary["settings"]["pool"]["retire_shield"] == true {
                summary["population"]["retired_roles"] = json!(["shield"]);
            }
            if self.classic_pct > 0 {
                summary["population"]["classic_pct"] = self.classic_pct.into();
                summary["population"]["classic_trail_pct"] = self.classic_trail_pct.into();
                if self.turtle_reset_pct > 0 {
                    summary["population"]["turtle_reset_pct"] = self.turtle_reset_pct.into();
                }
            }
            summary["population"]["group_basis"] = "opening strategy".into();
        }
        if let Some(days) = self.income_days {
            summary["population"]["income_days"] = days.into();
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
        let Some(dir) = dir else {
            return Ok(());
        };
        #[derive(Serialize)]
        struct Log<'a> {
            changes: Vec<Change>,
            events: &'a [bots::dividend_lab::five::Event],
        }
        dir.json(
            "roster.json",
            &Log {
                changes,
                events: &events,
            },
        )
    }
}

pub fn print_world(summary: &Value) {
    if summary["population"].get("classic_pct").is_some() {
        let count = |name: &str| summary["groups"][name]["count"].as_u64().unwrap_or(0);
        println!(
            "经典策略开局人数  海龟 {}，双均线 {}，布林带 {}，配对调仓 {}",
            count("turtle"),
            count("sma"),
            count("bollinger"),
            count("pairs")
        );
        if let (Some(ticks), Some(period)) = (
            summary["ticks"].as_u64(),
            summary["settings"]["five"]["earnings_cycles"]["period"].as_u64(),
        ) {
            if ticks <= 20 * period {
                println!("本局不足以完成日线策略预热，最早第 21 个交易日才可能成交。");
            } else if ticks <= 55 * period && count("turtle") > 0 {
                println!("长周期海龟需要 55 个完整交易日，最早第 56 日才可能成交。");
            }
        }
    }
    println!(
        "股票    收盘(元)    最大回撤    期末分红中心(1/{} 分)    有资格持股户/全部持股户",
        summary["scale"]
    );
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
    if let Some(gaps) = summary["sessions"].as_array() {
        let count = |k: &str| gaps.iter().map(|r| r[k].as_u64().unwrap()).sum::<u64>();
        println!("五股合计 {} 次相邻时段有成交，首笔较上段收盘跳动至少 1% 有 {} 次，整段高低区间不重叠 {} 次",
            count("observed"),count("at_least_1pct"),count("separate_ranges"));
    }
    if let Some(f) = summary["client_funds"].as_object() {
        let yuan = |k: &str| f[k].as_i64().unwrap() as f64 / 100.;
        println!(
            "资金（元）  取出分红 {:.2}，转入交易本金 {:.2}，返还本金 {:.2}，已到期未付 {:.2}，另有新人带资 {:.2}",
            yuan("harvested"),
            yuan("subscribed"),
            yuan("returned"),
            yuan("overdue"),
            yuan("admissions")
        );
    }
    let roster = &summary["roster"];
    if let Some(w) = roster["waits"].as_object() {
        println!(
            "持仓等待 {} 次，价格回升 {}，到期解除 {}，到期止损 {}，仍在等 {}",
            w["started"], w["recovered"], w["released"], w["stopped"], w["pending"]
        );
    }
    if let Some(f) = summary["outside"].as_object() {
        let yuan = |k: &str| f[k].as_i64().unwrap() as f64 / 100.;
        println!(
            "外部资金（元）  新人现金 {:.2}，带股 {} 次、折合 {:.2}，追加 {:.2}，自愿提现 {:.2}",
            yuan("admissions"),
            f["stock_entries"],
            yuan("issue_cost"),
            yuan("additions"),
            yuan("payouts")
        );
    }
    println!(
        "交易人数最低 {}，期末 {}，退出 {} 人次，补位 {} 人次",
        roster["min_trading"], roster["end_trading"], roster["exits"], roster["entries"]
    );
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn contest_zero_keeps_live_dividend_rules_without_replacement_or_capital() {
        let mut p = Options {
            revised: true,
            ticks: Some(2400),
            ..Default::default()
        };
        let mut trailing = None;
        p.world(&mut trailing);
        p.open_world(false);
        p.live_strategies(false, None, None, None);
        p.contest(0).unwrap();
        assert!(p.fixed && !p.capital_enabled());
        assert_eq!(p.role_names(), ["carry", "rotation", "discount"]);
        assert_eq!(trailing, Some(40));
        assert_eq!(p.behavior().income_ticks, 7200);
        assert_eq!(p.growth_ticks, Some(600_000));
        assert_eq!(p.ticks, Some(2400));
        assert_eq!(p.rights.map(|r| (r.pct, r.tenure)), Some((60, 12_000)));
        assert_eq!(p.sessions.unwrap().open_ticks(), 1080);
        assert!(p.contest(contest::ROUNDS + 1).is_err());
        if let Some(first_missing) =
            (1..=contest::ROUNDS).find(|&i| !bots::dividend_lab::contest::available(i))
        {
            assert!(p.contest(first_missing).is_err());
            assert!(p.contest(contest::ROUNDS).is_err());
        }
    }

    #[test]
    fn contest_role_names_cover_every_registered_and_reserved_group() {
        let p = Options {
            contest_round: Some(contest::ROUNDS),
            ..Default::default()
        };
        let names = p.role_names();
        assert_eq!(names.len(), 23);
        for group in 1..=20 {
            assert_eq!(names[2 + group], format!("A{group}"));
        }
    }

    #[test]
    fn sparse_rosters_keep_slots_and_repair_only_missing_siblings() {
        let old = Options::default();
        let current = Options {
            revised: true,
            ..Default::default()
        };
        let mut desks = [Some(1), Some(1), None, Some(2), Some(2), Some(2)];
        let initial = desks;
        old.include_both_styles(&mut desks);
        assert_eq!(desks, initial);
        current.include_both_styles(&mut desks);
        assert_eq!(desks, [Some(1), Some(0), None, Some(2), Some(3), Some(2)]);
        let repaired = desks;
        current.include_both_styles(&mut desks);
        assert_eq!(desks, repaired);
        let mut single = [None, Some(0), Some(3)];
        current.include_both_styles(&mut single);
        assert_eq!(single, [None, Some(0), Some(3)]);
    }

    #[test]
    fn live_clock_leaves_compatibility_and_explicit_sessions_alone() {
        let mut live = Options {
            revised: true,
            ..Default::default()
        };
        live.open_world(false);
        let hours = live.sessions.unwrap();
        assert_eq!(
            (hours.period, hours.open_ticks(), hours.limited_pct),
            (1200, 1080, 70)
        );
        let mut old = Options::default();
        old.open_world(false);
        assert_eq!(old.sessions.unwrap().open_ticks(), 960);
        let mut custom = Options {
            revised: true,
            sessions: Some(Sessions {
                period: 900,
                closed: 90,
                limited_pct: 20,
            }),
            ..Default::default()
        };
        let explicit = custom.sessions;
        custom.open_world(false);
        assert_eq!(custom.sessions, explicit);
    }

    #[test]
    fn evolving_defaults_enable_all_four_styles_and_preserve_explicit_zeroes() {
        let mut p = Options {
            revised: true,
            ..Default::default()
        };
        p.world(&mut None);
        p.open_world(false);
        p.live_strategies(true, None, None, None);
        assert_eq!(
            (p.classic_pct, p.classic_trail_pct, p.turtle_reset_pct),
            (60, 100, 100)
        );
        assert!(p.behavior().revised && p.maker_reserve && p.learn == LearnQuotes::Both);
        p.live_strategies(true, Some(50), Some(0), None);
        assert_eq!(
            (p.classic_pct, p.classic_trail_pct, p.turtle_reset_pct),
            (50, 0, 0)
        );
        p.live_strategies(true, Some(0), None, None);
        assert_eq!(
            (p.classic_pct, p.classic_trail_pct, p.turtle_reset_pct),
            (0, 0, 0)
        );
        p.live_strategies(false, None, None, None);
        assert_eq!(p.classic_pct, 0);
        let mut frozen = Options::default();
        frozen.world(&mut None);
        frozen.open_world(false);
        frozen.live_strategies(true, None, None, None);
        assert_eq!(frozen.classic_pct, 0);
        assert!(
            !frozen.behavior().revised && !frozen.maker_reserve && frozen.learn == LearnQuotes::Off
        );
    }

    #[test]
    fn open_defaults_keep_private_income_and_honor_explicit_zeroes() {
        let mut opts = Options::default();
        opts.world(&mut None);
        opts.open_world(false);
        assert_eq!(
            (
                opts.divisor,
                opts.stock_pct,
                opts.hold_pct,
                opts.investor_pct
            ),
            (Some(10), Some(35), Some(35), Some(70))
        );
        assert_eq!(opts.behavior().income_ticks, 7200);
        assert!(opts.harvest_pct.is_none() && opts.reinvest_pct.is_none());
        let mut opts = Options {
            income_days: Some(0),
            divisor: Some(1),
            stock_pct: Some(0),
            hold_pct: Some(0),
            investor_pct: Some(0),
            ..Default::default()
        };
        opts.world(&mut None);
        opts.open_world(false);
        assert_eq!(
            (
                opts.divisor,
                opts.stock_pct,
                opts.hold_pct,
                opts.investor_pct
            ),
            (Some(1), Some(0), Some(0), Some(0))
        );
        assert_eq!(opts.behavior().income_ticks, 0);
    }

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
        assert!(preset.sessions.is_none() && !preset.earnings_cycles);
        preset.next_world(false, true);
        assert_eq!(preset.harvest_pct, Some(70));
        assert_eq!(preset.reinvest_pct, Some(60));
        assert!(preset.earnings_cycles);
        let hours = preset.sessions.unwrap();
        assert_eq!(
            (hours.period, hours.closed, hours.limited_pct),
            (1200, 240, 70)
        );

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
        custom.harvest_pct = Some(0);
        custom.next_world(true, true);
        assert!(custom.sessions.is_none() && custom.reinvest_pct.is_none());
        assert_eq!(custom.harvest_pct, Some(0));
        let mut no_public = Options::default();
        no_public.next_world(false, false);
        assert!(no_public.reinvest_pct.is_none());
        let mut explicit = Options {
            reinvest_pct: Some(0),
            ..Options::default()
        };
        explicit.next_world(false, true);
        assert_eq!(explicit.reinvest_pct, Some(0));
    }
}
