//! Scenario TOML.

use anyhow::{bail, Context, Result};
use bot_api::{ComboRule, Money, Price, Qty, Rules, StockInfo, Tick};
use serde::Deserialize;
use std::collections::BTreeMap;
use std::path::Path;

#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    pub ticks: Tick,
    pub seed: u64,
    #[serde(default)]
    pub market: MarketCfg,
    #[serde(default)]
    pub fees: FeesCfg,
    #[serde(default)]
    pub margin: MarginCfg,
    #[serde(default)]
    pub rules: RulesCfg,
    #[serde(default)]
    pub schedule: ScheduleCfg,
    pub world: WorldCfg,
    pub stocks: Vec<StockCfg>,
    #[serde(default)]
    pub combos: Vec<ComboCfg>,
    #[serde(default)]
    pub scoring: ScoringCfg,
    pub bots: Vec<BotGroupCfg>,
    pub dividend_lab: Option<crate::dividend_lab::Settings>,
}

#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields, default)]
pub struct MarketCfg {
    pub tick_size: Price,
    pub book_depth: usize,
    pub trade_tape_limit: usize,
    /// When set, each stock opens at its expected hold value (initial dividend times in-game
    /// payments plus the midpoint of the terminal payment range) times a random factor in
    /// [1 - opening_spread, 1 + opening_spread], instead of its configured initial_price.
    pub opening_spread: Option<f64>,
}
impl Default for MarketCfg {
    fn default() -> Self {
        Self {
            tick_size: 1,
            book_depth: 10,
            trade_tape_limit: 200,
            opening_spread: None,
        }
    }
}

#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields, default)]
pub struct FeesCfg {
    pub trade_fee_bps: i64,
    pub min_fee_per_share: Money,
    pub idle_period: Tick,
    pub idle_rate: f64,
    pub credit_ratio: f64,
    pub credit_side: String,
}
impl Default for FeesCfg {
    fn default() -> Self {
        Self {
            trade_fee_bps: 5,
            min_fee_per_share: 0,
            idle_period: 50,
            idle_rate: 0.002,
            credit_ratio: 0.01,
            credit_side: "both".into(),
        }
    }
}

#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields, default)]
pub struct MarginCfg {
    pub max_leverage: f64,
    pub maintenance_leverage: f64,
    pub loan_rate: f64,
    pub interest_period: Tick,
    pub mark_window: Tick,
}
impl Default for MarginCfg {
    fn default() -> Self {
        Self {
            max_leverage: 4.0,
            maintenance_leverage: 5.0,
            loan_rate: 0.003,
            interest_period: 50,
            mark_window: 20,
        }
    }
}

#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields, default)]
pub struct RulesCfg {
    pub max_actions_per_tick: usize,
    pub max_open_orders: usize,
}
impl Default for RulesCfg {
    fn default() -> Self {
        Self {
            max_actions_per_tick: 20,
            max_open_orders: 40,
        }
    }
}

#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields, default)]
pub struct ScheduleCfg {
    /// 0 = available logical CPUs (half on Windows). Explicit values are also
    /// capped to half the available CPUs on Windows; Linux has no such cap.
    pub threads: usize,
    pub max_tick_skew: Tick,
    pub skip_decision_lag: Tick,
    /// Skip lagging bots only if at least six of their last eight decisions exceeded
    /// this wall-time allowance. 0 restores the original lag-only policy.
    pub decision_budget_us: u64,
    /// Pause and audit conservation every this many ticks of the slowest account (0 = only at the end).
    pub check_interval: Tick,
    pub mailbox_capacity: usize,
}
impl Default for ScheduleCfg {
    fn default() -> Self {
        Self {
            threads: 0,
            max_tick_skew: 16,
            skip_decision_lag: 2,
            decision_budget_us: 2000,
            check_interval: 500,
            mailbox_capacity: 100_000,
        }
    }
}

impl ScheduleCfg {
    pub fn worker_threads(&self, accounts: usize) -> usize {
        let cpus = std::thread::available_parallelism()
            .map(|n| n.get())
            .unwrap_or(1);
        worker_threads(self.threads, accounts, cpus, cfg!(windows))
    }
}

fn worker_threads(requested: usize, accounts: usize, cpus: usize, windows: bool) -> usize {
    let budget = if windows {
        (cpus / 2).max(1)
    } else {
        cpus.max(1)
    };
    let requested = if requested == 0 { budget } else { requested };
    let requested = if windows {
        requested.min(budget)
    } else {
        requested
    };
    requested.min(accounts.max(1))
}

#[cfg(test)]
mod thread_tests {
    use super::worker_threads;

    #[test]
    fn platform_cpu_budgets_apply_to_auto_and_explicit_threads() {
        assert_eq!(worker_threads(0, 100, 20, true), 10);
        assert_eq!(worker_threads(40, 100, 20, true), 10);
        assert_eq!(worker_threads(4, 100, 20, true), 4);
        assert_eq!(worker_threads(0, 100, 7, true), 3);
        assert_eq!(worker_threads(0, 100, 1, true), 1);
        assert_eq!(worker_threads(0, 100, 20, false), 20);
        assert_eq!(worker_threads(40, 100, 20, false), 40);
        assert_eq!(worker_threads(0, 2, 20, false), 2);
    }
}

#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct WorldCfg {
    #[serde(default = "default_dividend_period")]
    pub dividend_period: Tick,
    /// The active preset can change the denominator without editing the sealed scenario.
    /// Individual wallets carry signed remainders across payment ticks.
    #[serde(default = "one_qty")]
    pub dividend_scale: i64,
    /// Defaults to the ordinary payment period.
    pub combo_period: Option<Tick>,
    /// Combination payment units per cent.
    #[serde(default = "one_qty")]
    pub combo_scale: i64,
    #[serde(default)]
    pub min_dividend: Money,
    pub sectors: Vec<String>,
    // Frozen scenario files explicitly disable the former news and season channels.
    #[serde(default)]
    pub seasons: SeasonsCfg,
    #[serde(default)]
    pub news: NewsCfg,
}

fn default_dividend_period() -> Tick {
    50
}

#[derive(Debug, Clone, Default, Deserialize)]
#[serde(deny_unknown_fields, default)]
pub struct SeasonsCfg {
    pub calm_to_turbulent: f64,
    pub turbulent_to_calm: f64,
}

#[derive(Debug, Clone, Default, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct NewsCfg {
    pub market: LayerCfg,
    pub sector: LayerCfg,
    pub stock: LayerCfg,
    pub disclosure: DisclosureCfg,
}

#[derive(Debug, Clone, Default, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LayerCfg {
    /// Retained solely for reading existing scenarios. Both values must be zero.
    pub events_per_1000_ticks: f64,
    pub change_sd: f64,
}

#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct DisclosureCfg {
    pub lead_ticks: Tick,
    pub stages: Vec<(Tick, f64)>,
    #[serde(default)]
    pub range_widths: Vec<f64>,
}

impl Default for DisclosureCfg {
    fn default() -> Self {
        Self {
            lead_ticks: 0,
            stages: vec![(0, 1.)],
            range_widths: Vec::new(),
        }
    }
}

#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct StockCfg {
    pub name: String,
    pub sector: String,
    pub dividend: Money,
    pub initial_price: Price,
}

#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ComboCfg {
    pub a: String,
    #[serde(default = "one_qty")]
    pub a_units: Qty,
    pub b: String,
    #[serde(default = "one_qty")]
    pub b_units: Qty,
    pub bonus: Money,
    #[serde(default)]
    pub start_tick: Tick,
    pub end_tick: Option<Tick>,
}
fn one_qty() -> Qty {
    1
}

#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields, default)]
pub struct ScoringCfg {
    // Preserve the zero-payment sections of the sealed scenarios.
    pub terminal_ratio: f64,
    pub terminal_payments: Option<(i64, i64)>,
    pub terminal_payment_ticks: Option<Tick>,
    pub objective: String,
}
impl Default for ScoringCfg {
    fn default() -> Self {
        Self {
            terminal_ratio: 0.0,
            terminal_payments: None,
            terminal_payment_ticks: None,
            objective: "marked_excess_vs_hold".into(),
        }
    }
}

#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BotGroupCfg {
    /// Built-in bot name.
    pub bot: String,
    /// Who wrote the bot. Each owner has exactly one account; when omitted the account
    /// is named `{bot}#{i}` and is its own owner.
    pub owner: Option<String>,
    #[serde(default = "one_usize")]
    pub count: usize,
    pub cash: Money,
    /// Shares of every stock.
    #[serde(default)]
    pub shares_each: Qty,
    /// Per-stock overrides.
    #[serde(default)]
    pub shares: BTreeMap<String, Qty>,
    #[serde(default)]
    pub params: BTreeMap<String, f64>,
}
fn one_usize() -> usize {
    1
}
pub const MAX_CASH: Money = 1_000_000_000_000; // 10 billion in cents per account
pub const MAX_PRICE: Price = 100_000_000; // 1 million per share
pub const MAX_SHARES: Qty = 100_000_000;

impl Config {
    pub fn load(path: &Path) -> Result<Config> {
        let text =
            std::fs::read_to_string(path).with_context(|| format!("reading {}", path.display()))?;
        let cfg: Config =
            toml::from_str(&text).with_context(|| format!("parsing {}", path.display()))?;
        cfg.validate()?;
        Ok(cfg)
    }

    pub fn stock_index(&self, name: &str) -> Result<usize> {
        self.stocks
            .iter()
            .position(|s| s.name == name)
            .with_context(|| format!("unknown stock {name}"))
    }

    /// Reserve each anonymous group's range to keep the account names unique.
    pub(crate) fn auto_owner_offsets(&self) -> Result<Vec<usize>> {
        let mut next = BTreeMap::<&str, usize>::new();
        self.bots
            .iter()
            .map(|g| {
                if g.owner.is_some() {
                    return Ok(0);
                }
                let slot = next.entry(&g.bot).or_default();
                let base = *slot;
                *slot = slot
                    .checked_add(g.count)
                    .context("bot population overflow")?;
                Ok(base)
            })
            .collect()
    }

    pub fn validate(&self) -> Result<()> {
        if self.ticks == 0
            || self.ticks == Tick::MAX
            || self.stocks.is_empty()
            || self.bots.is_empty()
        {
            bail!("ticks, stocks and bots must be non-empty");
        }
        if !(1..=MAX_PRICE).contains(&self.market.tick_size) {
            bail!("market.tick_size must be in 1..={MAX_PRICE}");
        }
        if self
            .market
            .opening_spread
            .is_some_and(|x| !x.is_finite() || !(0.0..=1.0).contains(&x))
        {
            bail!("market.opening_spread must be finite and in 0..=1");
        }
        if !(0..=10_000).contains(&self.fees.trade_fee_bps) {
            bail!("fees.trade_fee_bps must be in 0..=10000");
        }
        for (name, value) in [
            ("fees.idle_rate", self.fees.idle_rate),
            ("fees.credit_ratio", self.fees.credit_ratio),
            ("margin.loan_rate", self.margin.loan_rate),
        ] {
            if !value.is_finite() || value < 0.0 {
                bail!("{name} must be finite and non-negative");
            }
        }
        if !matches!(self.fees.credit_side.as_str(), "both" | "maker" | "taker") {
            bail!("fees.credit_side must be both, maker or taker");
        }
        if !self.margin.max_leverage.is_finite()
            || !self.margin.maintenance_leverage.is_finite()
            || self.margin.max_leverage < 1.0
            || self.margin.maintenance_leverage < self.margin.max_leverage
        {
            bail!("margin: need 1 <= max_leverage <= maintenance_leverage");
        }
        if self.world.dividend_period == 0
            || self.combo_period() == 0
            || self.fees.idle_period == 0
            || self.margin.interest_period == 0
            || self.margin.mark_window == 0
            || self.schedule.max_tick_skew == 0
        {
            bail!("periods must be positive");
        }
        if self.world.dividend_scale <= 0 || self.world.combo_scale <= 0 {
            bail!("dividend and combo scales must be positive");
        }
        if self.scoring.terminal_ratio != 0.
            || self.scoring.terminal_payments.is_some_and(|v| v != (0, 0))
            || self.scoring.terminal_payment_ticks == Some(0)
        {
            bail!("terminal payments are not part of the private dividend market");
        }
        let w = &self.world;
        if w.seasons.calm_to_turbulent != 0.
            || w.seasons.turbulent_to_calm != 0.
            || [&w.news.market, &w.news.sector, &w.news.stock]
                .iter()
                .any(|layer| layer.events_per_1000_ticks != 0. || layer.change_sd != 0.)
        {
            bail!("private dividend markets cannot enable external news or seasons");
        }
        let disclosure = &w.news.disclosure;
        if disclosure.stages.as_slice() != [(0, 1.0)] || !disclosure.range_widths.is_empty() {
            bail!("private dividend markets cannot enable staged news");
        }
        let mut names = std::collections::HashSet::new();
        if self.world.min_dividend < 0 {
            bail!("world.min_dividend must be non-negative");
        }
        for s in &self.stocks {
            if s.name.is_empty() || !names.insert(&s.name) {
                bail!("stock names must be non-empty and unique");
            }
            if !self.world.sectors.contains(&s.sector) {
                bail!("stock {} has unknown sector {}", s.name, s.sector);
            }
            if s.initial_price <= 0 || s.initial_price > MAX_PRICE || s.dividend < 0 {
                bail!(
                    "stock {}: price must be in 1..={MAX_PRICE}, dividend >= 0",
                    s.name
                );
            }
        }
        for c in &self.combos {
            self.stock_index(&c.a)?;
            self.stock_index(&c.b)?;
            if c.a_units <= 0 || c.b_units <= 0 {
                bail!("combo units must be positive");
            }
        }
        let mut owners = std::collections::HashSet::new();
        for g in &self.bots {
            if let Some(o) = &g.owner {
                if g.count != 1 || !owners.insert(o.clone()) {
                    bail!("owner {o}: each owner has exactly one account (count = 1, owner names unique)");
                }
            }
            if g.cash < 0 || g.cash > MAX_CASH || g.shares_each < 0 || g.shares_each > MAX_SHARES {
                bail!("bot group {}: cash or shares out of range", g.bot);
            }
            for (name, q) in &g.shares {
                self.stock_index(name)?;
                if *q < 0 || *q > MAX_SHARES {
                    bail!("bot group {}: shares out of range", g.bot);
                }
            }
        }
        let offsets = self.auto_owner_offsets()?;
        let mut max_accounts = 0usize;
        for (g, base) in self.bots.iter().zip(offsets) {
            let count = g.count;
            max_accounts = max_accounts
                .checked_add(count)
                .context("bot population overflow")?;
            if g.owner.is_none() {
                for owner in &owners {
                    if let Some((bot, suffix)) = owner.rsplit_once('#') {
                        if let Ok(i) = suffix.parse::<usize>() {
                            if bot == g.bot
                                && suffix == i.to_string()
                                && (base..base + count).contains(&i)
                            {
                                bail!("owner {owner} conflicts with an automatically generated account");
                            }
                        }
                    }
                }
            }
        }
        if max_accounts == 0 || max_accounts > u32::MAX as usize {
            bail!("total bot population must be in 1..=u32::MAX");
        }
        if !(0..=MAX_PRICE).contains(&self.fees.min_fee_per_share) {
            bail!("fees.min_fee_per_share out of range");
        }
        if let Some(settings) = &self.dividend_lab {
            settings.validate(self)?;
        }
        Ok(())
    }

    pub fn combo_period(&self) -> Tick {
        self.world
            .combo_period
            .unwrap_or(self.world.dividend_period)
    }

    pub fn rules(&self, shares_outstanding: &[Qty]) -> Rules {
        let sector_of = |name: &str| self.world.sectors.iter().position(|s| s == name).unwrap();
        Rules {
            stocks: self
                .stocks
                .iter()
                .zip(shares_outstanding)
                .map(|(s, &n)| StockInfo {
                    name: s.name.clone(),
                    sector: sector_of(&s.sector),
                    shares_outstanding: n,
                    initial_dividend: s.dividend,
                    initial_price: s.initial_price,
                })
                .collect(),
            sectors: self.world.sectors.clone(),
            combos: self
                .combos
                .iter()
                .map(|c| ComboRule {
                    a: self.stock_index(&c.a).unwrap(),
                    a_units: c.a_units,
                    b: self.stock_index(&c.b).unwrap(),
                    b_units: c.b_units,
                    bonus: c.bonus,
                    start_tick: c.start_tick,
                    end_tick: c.end_tick.unwrap_or(Tick::MAX),
                })
                .collect(),
            ticks_total: self.ticks,
            tick_size: self.market.tick_size,
            dividend_period: self.world.dividend_period,
            dividend_scale: self.world.dividend_scale,
            combo_period: self.combo_period(),
            combo_scale: self.world.combo_scale,
            min_dividend: self.world.min_dividend,
            trade_fee_bps: self.fees.trade_fee_bps,
            min_fee_per_share: self.fees.min_fee_per_share,
            idle_period: self.fees.idle_period,
            idle_rate: self.fees.idle_rate,
            credit_ratio: self.fees.credit_ratio,
            credit_side: self.fees.credit_side.clone(),
            max_leverage: self.margin.max_leverage,
            maintenance_leverage: self.margin.maintenance_leverage,
            loan_rate: self.margin.loan_rate,
            interest_period: self.margin.interest_period,
            mark_window: self.margin.mark_window,
            max_actions_per_tick: self.rules.max_actions_per_tick,
            max_open_orders: self.rules.max_open_orders,
            book_depth: self.market.book_depth,
            max_tick_skew: self.schedule.max_tick_skew,
            skip_decision_lag: self.schedule.skip_decision_lag,
            decision_budget_us: self.schedule.decision_budget_us,
            objective: self.scoring.objective.clone(),
        }
    }
}
