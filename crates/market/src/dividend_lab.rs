//! Private, noisy per-share cash flows. Exogenous values depend on the world
//! seed and personal tick, never on holdings, decision order, or worker count.
mod capital;
mod investors;
pub(crate) use capital::final_refund;
pub(crate) use capital::issued;
pub use capital::{statement, Capital};
pub use investors::OpenCapital;
mod cycles;
pub use cycles::EarningsCycles;
mod reports;
pub use reports::{ReportSink, Reports};
mod evidence;
pub use evidence::DailyTape;
mod five;
pub use five::{Five, Growth, Regimes, MAX_FIVE_TICKS};
mod learning;
mod pool;
pub use learning::LearningAudit;
pub use pool::{Member, Pool};
#[cfg(test)]
mod tests;
pub(crate) use evidence::TradeArchive;
pub use evidence::{
    enable_compaction, report, report_selected, report_with_roles, report_with_sessions, Bar, BAR,
};
mod reinvestment;
pub use reinvestment::Reinvestment;
mod rights;
pub use rights::{rights_reference, Rights, RightsReference};
mod roles;
pub use roles::RoleFlows;

use crate::{account::Account, config::Config};
use anyhow::{ensure, Context, Result};
use bot_api::{
    DividendPanel, DividendRest, DividendSample, DividendTotals, Income, Money, Qty, Tick,
};
use parking_lot::{RwLock, RwLockReadGuard, RwLockWriteGuard};
use rand::{seq::SliceRandom, Rng, SeedableRng};
use rand_chacha::ChaCha8Rng;
use serde::{Deserialize, Serialize};
use std::{
    path::Path,
    sync::atomic::{AtomicI64, Ordering},
};

/// Use the same schema and scenario validation as the workspace.
pub fn load(path: &Path) -> Result<(Config, Settings)> {
    let cfg = Config::load(path)?;
    let settings = cfg.dividend_lab.clone().context("missing [dividend_lab]")?;
    Ok((cfg, settings))
}

#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Settings {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub five: Option<Five>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub pool: Option<Pool>,
    pub centers: Vec<i32>,
    pub permanent: i32,
    pub changing: i32,
    #[serde(default)]
    pub freeze_personal: bool,
    pub reset_window: Tick,
    pub noise: i32,
    pub flat_noise: i32,
    pub resilient_bps: u32,
    pub resilient_floor: i32,
    pub early_bps: u32,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub rotation: Option<Rotation>,
    #[serde(default)]
    pub shocks: Vec<Shock>,
}

/// Gradually transfer protected status along the original shuffled order.
/// No changes to keys, personal shocks, or other stocks.
#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Rotation {
    pub stock: String,
    pub start: Tick,
    pub replace_ticks: Tick,
}

struct RotationPlan {
    stock: usize,
    start: Tick,
    replace_ticks: Tick,
    protected: usize,
    ranks: Vec<usize>,
}

impl RotationPlan {
    fn shift(&self, tick: Tick, n: usize) -> usize {
        let elapsed = u64::from((tick + 1).saturating_sub(self.start));
        ((elapsed * self.protected as u64 / u64::from(self.replace_ticks)) % n as u64) as usize
    }

    fn protected(&self, account: usize, shift: usize, n: usize) -> bool {
        (self.ranks[account] + n - shift) % n < self.protected
    }
}

/// Starting at tick, early holders change immediately. The late cohort
/// receives its first ramp increment at tick+lag. Common changes affect all.
#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Shock {
    pub stock: String,
    pub tick: Tick,
    pub delta: i32,
    #[serde(default)]
    pub lag: Tick,
    #[serde(default)]
    pub ramp: Tick,
    #[serde(default)]
    pub common: bool,
}

/// Stable index of each fund's flow in bars, independent of seat rotation.
pub const FUND_NAMES: [&str; 3] = ["fund_tide", "fund_north", "fund_south"];

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Role {
    Earner,
    Public,
    Oracle,
    Chart,
    Fund(usize),
}

const EARLY: usize = 0;
const LATE: usize = 1;
const RESILIENT: usize = 2;

#[derive(Clone, Copy, Default)]
struct Contract {
    key: u64,
    fixed: i32,
    cohort: usize,
}

#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
pub(crate) struct Wallet {
    rights: u8,
    notified_rights: u8,
    remainder: Vec<i64>,
    pairs: Vec<five::Payment>,
    pub(crate) observed: Vec<Money>,
    rest_marks: Vec<Money>,
    rested: Tick,
    last_rest: Option<Tick>,
    audit: Option<Box<Audit>>,
    funding: Option<Box<capital::Funding>>,
}

#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
struct Audit {
    truth: Vec<(DividendSample, usize, bool)>,
    units: Vec<i128>,
    paid: Vec<i128>,
    pairs: Vec<i128>,
    next: Tick,
}

pub fn enable_audit(shared: &mut crate::engine::Shared<'_>) -> Result<()> {
    ensure!(shared.dividends.is_some(), "not a private market");
    let n = shared.markets.len();
    let pairs = shared.rules.combos.len();
    for lock in &mut shared.accounts {
        lock.get_mut().private.as_mut().unwrap().audit = Some(Box::new(Audit {
            truth: vec![(DividendSample::default(), 0, false); n],
            units: vec![0; n],
            paid: vec![0; n],
            pairs: vec![0; pairs],
            next: 0,
        }));
    }
    Ok(())
}

/// For the research observer, after settlement. Only accounts in the
/// private pool have a current mask. Legacy markets have no extra filter.
pub fn private_mask(a: &Account) -> Option<u8> {
    a.private
        .as_ref()
        .map(|w| w.rights)
        .filter(|&r| r != u8::MAX)
}

impl Wallet {
    pub(crate) fn new(n: usize) -> Self {
        Self {
            rights: u8::MAX,
            notified_rights: u8::MAX,
            remainder: vec![0; n],
            pairs: Vec::new(),
            observed: vec![0; n],
            rest_marks: vec![0; n],
            rested: 0,
            last_rest: None,
            audit: None,
            funding: None,
        }
    }
    fn accrue(&mut self, s: usize, qty: Qty, value: i32, scale: i64) -> Money {
        // Bounds checked once in new(): even the entire float fits in i64.
        let units = qty * i64::from(value) + self.remainder[s];
        self.remainder[s] = units % scale;
        units / scale
    }
}

/// Called after settlement and the ordinary lag check. No depth, tape or
/// observation construction on a voluntary rest. Keep pending fills and order
/// responses for the next active tick. Cash has already incorporated income.
pub(crate) fn rest(
    a: &mut Account,
    tick: Tick,
    marks: &[AtomicI64],
    panel: Option<DividendPanel<'_>>,
    treasury: &AtomicI64,
) -> bool {
    let bot = a.bot.as_mut().unwrap();
    let wallet = a.private.as_mut().unwrap();
    if wallet.rights != wallet.notified_rights {
        bot.on_dividend_rights(wallet.rights);
        wallet.notified_rights = wallet.rights;
    }
    if !bot.dividend_waiting(tick) {
        if a.private.as_ref().unwrap().funding.is_some() {
            capital::before_decision(a, treasury, tick, marks);
        }
        return false;
    }
    for (out, price) in wallet.rest_marks.iter_mut().zip(marks) {
        *out = price.load(Ordering::Relaxed);
    }
    bot.on_dividend_rest(DividendRest {
        tick,
        marks: &wallet.rest_marks,
        samples: &wallet.observed,
        panel,
    });
    wallet.rested += 1;
    wallet.last_rest = Some(tick);
    a.inbox.income.clear();
    true
}

/// SplitMix64 finalizer on distinct counter streams. No mutable RNG in workers.
/// Ranges use multiply-high, with triangular noise symmetric by construction.
fn bits(key: u64, t: Tick, channel: u64) -> u64 {
    let mut z =
        key.wrapping_add((u64::from(t) | (channel << 32)).wrapping_mul(0x9e37_79b9_7f4a_7c15));
    z = (z ^ (z >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
    z ^ (z >> 31)
}
fn bounded(source: u32, n: u32) -> u32 {
    ((u64::from(source) * u64::from(n)) >> 32) as u32
}
fn noise(key: u64, t: Tick, stream: u64, width: i32) -> i32 {
    if width == 0 {
        return 0;
    }
    let x = bits(key, t, stream);
    let n = width as u32 + 1;
    bounded(x as u32, n) as i32 - bounded((x >> 32) as u32, n) as i32
}

pub(crate) struct Frame {
    tick: Tick,
    earners: usize,
    totals: Vec<DividendTotals>,
    rows: Vec<DividendSample>,
    rights: Vec<u8>,
}
impl Frame {
    pub(crate) fn panel(&self) -> DividendPanel<'_> {
        DividendPanel {
            tick: self.tick,
            earners: self.earners,
            totals: &self.totals,
            rows: &self.rows,
        }
    }
}

pub(crate) struct DividendWorld {
    settings: Settings,
    five: Option<five::Path>,
    pub(crate) daily: Option<std::sync::Arc<DailyTape>>,
    flow_slot: Option<Vec<Option<usize>>>,
    scale: i64,
    roles: Vec<Role>,
    width: usize,
    contracts: Vec<Contract>,
    paths: Vec<[i32; 3]>,
    earners: usize,
    rotation: Option<RotationPlan>,
    frames: Vec<RwLock<Frame>>,
}

struct Layout {
    paths: Vec<[i32; 3]>,
    roles: Vec<Role>,
    ids: Vec<usize>,
    members: Option<Vec<Option<Member>>>,
    slots: usize,
}

impl Settings {
    pub(crate) fn validate(&self, cfg: &Config) -> Result<()> {
        self.layout(cfg).map(|_| ())
    }
    fn layout(&self, cfg: &Config) -> Result<Layout> {
        let s = self;
        let width = cfg.stocks.len();
        let news = &cfg.world.news;
        ensure!(cfg.market.tick_size == 1 && cfg.margin.max_leverage == 1.0
            && cfg.inventory_market.is_none() && cfg.capital_redistribution.is_none()
            && cfg.market.opening_spread.is_none() && cfg.world.dividend_period == 1
            && cfg.world.dividend_risk.is_none() && !cfg.world.dragon.enabled
            && cfg.stocks.iter().all(|st| st.dividend == 0)
            && (s.five.is_some() || cfg.combos.is_empty()) && cfg.fees.idle_rate == 0.0
            && cfg.terminal_payments_range() == (0,0) && cfg.terminal_hints().is_empty()
            && [&news.market,&news.sector,&news.stock].iter().all(|n| n.events_per_1000_ticks == 0.0),
            "dividend-lab requires one-cent ticks, no borrowing, fixed openings, per-tick private payments only, no news, idle fees, redistribution or terminal payment; combos require five");
        ensure!(
            s.centers.len() == width
                && (1..=64).contains(&width)
                && cfg.ticks
                    <= if s.five.is_some() {
                        MAX_FIVE_TICKS
                    } else {
                        100_000
                    }
                && cfg.schedule.max_tick_skew <= 64
                && cfg.world.dividend_scale <= 1_000_000_000,
            "check stock count, centers, tick, skew and scale limits"
        );
        ensure!(
            s.early_bps <= 10_000
                && (1..=10_000 - s.early_bps).contains(&s.resilient_bps)
                && s.reset_window > 0
                && s.resilient_floor > 0
                && [s.permanent, s.changing, s.noise, s.flat_noise]
                    .iter()
                    .all(|&v| (0..=1_000_000).contains(&v)),
            "invalid cohort shares, floor, personal range or noise"
        );
        let mut roles = Vec::new();
        let mut float = vec![0_i64; width];
        let mut cash = 0_i128;
        for group in &cfg.bots {
            ensure!(
                group.count_max.is_none()
                    && group.social_group.is_none()
                    && group.forecast_access.horizon == 0
                    && group.count <= 100_000 - roles.len(),
                "use fixed counts, at most 100000 seats, no social or forecast channels"
            );
            let role = match group.bot.as_str() {
                "learner" => Role::Earner,
                "oracle" => Role::Oracle,
                "chart" => Role::Chart,
                name if s.five.is_some() => Role::Fund(
                    FUND_NAMES
                        .iter()
                        .position(|&v| v == name)
                        .with_context(|| format!("unknown dividend-lab role {name}"))?,
                ),
                _ => anyhow::bail!("unknown dividend-lab role {}", group.bot),
            };
            for (name, &value) in &group.params {
                let valid = match (role, name.as_str()) {
                    (Role::Earner, "memory" | "horizon") => (1.0..=100_000.0).contains(&value),
                    (Role::Earner, "every" | "lot") => {
                        value.fract() == 0.0 && (1.0..=100_000.0).contains(&value)
                    }
                    (Role::Earner, "hurdle") => value.abs() <= 1_000_000.0,
                    (Role::Earner, "yield_hurdle" | "value_inventory") => {
                        value == 0. || value == 1.
                    }
                    (Role::Chart | Role::Oracle, "offset") => {
                        value.fract() == 0.0 && (0.0..width as f64).contains(&value)
                    }
                    (Role::Oracle, "use_samples") => value == 0. || value == 1.,
                    _ => false,
                };
                ensure!(valid, "invalid {} parameter {name}", group.bot);
            }
            roles.extend(std::iter::repeat_n(role, group.count));
            cash += i128::from(group.cash) * group.count as i128;
            for (i, st) in cfg.stocks.iter().enumerate() {
                float[i] += group
                    .shares
                    .get(&st.name)
                    .copied()
                    .unwrap_or(group.shares_each)
                    * group.count as i64;
            }
        }
        let ids: Vec<usize> = (0..roles.len())
            .filter(|&a| roles[a] == Role::Earner)
            .collect();
        let members = s.pool.map(|p| p.members(cfg)).transpose()?;
        if let Some(plan) = &members {
            for &a in &ids {
                if plan[a].unwrap().trading_only {
                    roles[a] = Role::Public;
                }
            }
        }
        let earners = roles.iter().filter(|&&r| r == Role::Earner).count();
        ensure!(
            earners > 0 && float.iter().all(|&q| q > 0),
            "need earners and positive float in each stock"
        );
        let slots = cfg.schedule.max_tick_skew.min(cfg.ticks) as usize;
        ensure!(
            slots * roles.len() * width <= 16_000_000 && s.shocks.len() <= 1024,
            "excessive panel or shock count"
        );
        let mut paths: Vec<[i32; 3]> = s
            .centers
            .iter()
            .cycle()
            .take(cfg.ticks as usize * width)
            .map(|&v| [v; 3])
            .collect();
        for shock in &s.shocks {
            let stock = cfg.stock_index(&shock.stock)?;
            ensure!(
                shock.tick > 0
                    && shock.tick < cfg.ticks
                    && shock.lag <= cfg.ticks
                    && shock.ramp <= cfg.ticks
                    && (!shock.common || (shock.lag == 0 && shock.ramp == 0)),
                "invalid shock timing for {}",
                shock.stock
            );
            for t in shock.tick..cfg.ticks {
                let row = &mut paths[t as usize * width + stock];
                let elapsed = (t - shock.tick + 1).saturating_sub(shock.lag);
                let duration = shock.ramp.max(1);
                let late = (i64::from(shock.delta) * i64::from(elapsed.min(duration))
                    / i64::from(duration)) as i32;
                let impacts = if shock.common {
                    [shock.delta; 3]
                } else {
                    [shock.delta, late, 0]
                };
                for (v, d) in row.iter_mut().zip(impacts) {
                    *v = v.checked_add(d).context("shock overflow")?;
                }
            }
        }
        if let Some(r) = &s.rotation {
            let stock = cfg.stock_index(&r.stock)?;
            ensure!(
                r.start > 0 && r.start < cfg.ticks && r.replace_ticks > 0
                    && (r.start..cfg.ticks).all(|t| {
                        let path = paths[t as usize * width + stock];
                        path[EARLY] == path[LATE]
                    }),
                "rotation requires positive duration and coincident early and late paths from its start"
            );
        }
        let peak = paths
            .iter()
            .flatten()
            .map(|&v| i128::from(v).abs())
            .max()
            .unwrap()
            .max(i128::from(s.resilient_floor))
            + i128::from(s.permanent + s.changing + s.noise);
        let peak = if let Some(v) = &s.five {
            v.validate(cfg, s, earners, peak)?
        } else {
            peak
        };
        let mut supply = i128::from(float.iter().sum::<i64>());
        // Admissions must follow an entire tenure, confirmation and vacancy.
        // Include all possible issues even if a single desk buys the lot.
        if let Some(v) = self.five.as_ref().filter(|v| v.open_capital.is_some()) {
            let rule = v.turnover.unwrap();
            let duration = i128::from(rule.min_tenure)
                + i128::from(rule.confirm_ticks)
                + i128::from(rule.vacancy_ticks[0]);
            let admissions = i128::from(cfg.ticks) / duration * ids.len() as i128;
            supply += admissions * i128::from(investors::SHARE_LIMIT);
        }
        // At most one admission or investor contribution per personal tick.
        let subscriptions = self.five.as_ref().and_then(|x| x.capital).map_or(0, |c| {
            i128::from(c.entry_cents)
                * i128::from(cfg.ticks)
                * cfg.bots.iter().map(|g| g.count as i128).sum::<i128>()
        });
        let scale = i128::from(cfg.world.dividend_scale);
        ensure!(
            peak < scale * i128::from(cfg.fees.min_fee_per_share),
            "per-share payment must be smaller than one side's minimum fee"
        );
        ensure!(
            peak + i128::from(s.flat_noise) < i128::from(i32::MAX)
                && supply * peak + scale <= i128::from(i64::MAX)
                && cash
                    + subscriptions
                    + supply
                        * (peak * i128::from(cfg.ticks) / scale
                            + i128::from(crate::config::MAX_PRICE))
                    < i128::from(i64::MAX) / 4,
            "unsafe payment or account bounds"
        );
        Ok(Layout {
            paths,
            roles,
            ids,
            members,
            slots,
        })
    }
}

impl DividendWorld {
    pub(crate) fn new(cfg: &Config, s: &Settings, seed: u64) -> Result<Self> {
        let Layout {
            mut paths,
            roles,
            mut ids,
            members,
            slots,
        } = s.layout(cfg)?;
        let width = cfg.stocks.len();
        let earners = roles.iter().filter(|&&r| r == Role::Earner).count();
        let mut rng = ChaCha8Rng::seed_from_u64(seed ^ 0x521c_b1d8_fcaa_1023);
        let mut contracts = vec![Contract::default(); width * roles.len()];
        let resilient = (earners * s.resilient_bps as usize).div_ceil(10_000);
        let early = earners * s.early_bps as usize / 10_000;
        let mut rotation = None;
        for stock in 0..width {
            ids.shuffle(&mut rng);
            let mut quotas = members.as_ref().map(|list| pool::Quotas::new(list, s));
            for (rank, &a) in ids.iter().enumerate() {
                let cohort = if let (Some(plan), Some(allocator)) = (&members, &mut quotas) {
                    allocator.next(plan[a].unwrap())
                } else if rank < resilient {
                    RESILIENT
                } else if rank < resilient + early {
                    EARLY
                } else {
                    LATE
                };
                // Draw in the original full-population order. Ineligible rows
                // remain zero in every frame, including oracle observations.
                let key = rng.gen();
                contracts[a * width + stock] = Contract {
                    key,
                    fixed: noise(key, 0, 1, s.permanent),
                    cohort,
                };
            }
            if let Some(r) = s
                .rotation
                .as_ref()
                .filter(|r| r.stock == cfg.stocks[stock].name)
            {
                let mut ranks = vec![0; roles.len()];
                let mut order: Vec<_> = ids
                    .iter()
                    .copied()
                    .filter(|&a| roles[a] == Role::Earner)
                    .collect();
                order.sort_by_key(|&a| contracts[a * width + stock].cohort != RESILIENT);
                for (rank, a) in order.into_iter().enumerate() {
                    ranks[a] = rank;
                }
                rotation = Some(RotationPlan {
                    stock,
                    start: r.start,
                    replace_ticks: r.replace_ticks,
                    protected: resilient,
                    ranks,
                });
            }
        }
        let five = s
            .five
            .as_ref()
            .map(|v| five::Path::new(cfg, s, v, &roles, &contracts, seed, &mut paths));
        let frames = (0..slots)
            .map(|_| {
                RwLock::new(Frame {
                    tick: Tick::MAX,
                    earners,
                    totals: vec![DividendTotals::default(); width],
                    rows: vec![DividendSample::default(); contracts.len()],
                    rights: Vec::new(),
                })
            })
            .collect();
        Ok(Self {
            settings: s.clone(),
            five,
            daily: None,
            flow_slot: members.map(|list| {
                list.into_iter()
                    .map(|m| m.map(|x| x.style_slot + 4 * usize::from(x.trading_only)))
                    .collect()
            }),
            scale: cfg.world.dividend_scale,
            roles,
            width,
            contracts,
            paths,
            earners,
            rotation,
            frames,
        })
    }

    #[cfg(feature = "dividend-branch-audit")]
    pub(crate) fn batch_balances(&self) -> Vec<[Money; 3]> {
        self.five
            .as_ref()
            .and_then(|f| f.reinvestment.as_ref())
            .map_or_else(Vec::new, |plan| plan.balances())
    }

    #[cfg(feature = "dividend-branch-audit")]
    pub(crate) fn restore_batches(&mut self, saved: &[[Money; 3]]) {
        if let Some(p) = self.five.as_mut().and_then(|f| f.reinvestment.as_mut()) {
            p.restore(saved);
        }
    }

    pub(crate) fn is_oracle(&self, idx: usize) -> bool {
        self.roles[idx] == Role::Oracle
    }

    fn sample(&self, c: Contract, t: Tick, path: [i32; 3]) -> DividendSample {
        let s = &self.settings;
        // One independently timed redraw in each window, never a market-wide reset.
        let clock = if s.freeze_personal { 0 } else { t };
        let epoch = clock / s.reset_window;
        let when = bounded(bits(c.key, epoch, 2) as u32, s.reset_window);
        let change = epoch + u32::from(clock % s.reset_window >= when);
        let mut center = path[c.cohort] + c.fixed + noise(c.key, change, 3, s.changing);
        if c.cohort == RESILIENT {
            center = center.max(s.resilient_floor);
        }
        DividendSample {
            center,
            realized: center + noise(c.key, t, 4, s.noise),
        }
    }

    fn fill(&self, f: &mut Frame, t: Tick) {
        let path = &self.paths[t as usize * self.width..][..self.width];
        let rotation = self
            .rotation
            .as_ref()
            .filter(|r| t >= r.start)
            .map(|r| (r, r.shift(t, self.earners)));
        if let Some(r) = self.five.as_ref().and_then(|p| p.rights.as_ref()) {
            r.prepare(f, t);
        }
        f.totals.fill(DividendTotals::default());
        for (a, row) in f.rows.chunks_exact_mut(self.width).enumerate() {
            if self.roles[a] != Role::Earner {
                continue;
            }
            for (stock, cell) in row.iter_mut().enumerate() {
                if !f.rights.is_empty() && f.rights[a] & (1 << stock) == 0 {
                    *cell = DividendSample::default();
                    continue;
                }
                let mut contract = self.contracts[a * self.width + stock];
                if let Some((r, shift)) = rotation {
                    if r.stock == stock {
                        // Early and late cash flows coincide here. Leave the original
                        // labels intact for measuring trades of a fixed set of people.
                        contract.cohort = if r.protected(a, shift, self.earners) {
                            RESILIENT
                        } else {
                            LATE
                        };
                    }
                }
                *cell = self.sample(contract, t, path[stock]);
                let totals = &mut f.totals[stock];
                totals.positive += usize::from(cell.center > 0);
                totals.centers += i64::from(cell.center);
                totals.realized += i64::from(cell.realized);
            }
        }
        if let Some(path) = &self.five {
            path.center(f, t);
        }
        f.tick = t;
    }

    /// The scheduler permits at most max_tick_skew consecutive ticks in flight.
    /// The first reader builds a ring slot from exogenous inputs only. No waiting
    /// for other accounts to decide or settle, and no access to their locks.
    pub(crate) fn frame(&self, t: Tick) -> RwLockReadGuard<'_, Frame> {
        let slot = &self.frames[t as usize % self.frames.len()];
        let f = slot.read();
        if f.tick == t {
            return f;
        }
        drop(f);
        let mut f = slot.write();
        if f.tick != t {
            self.fill(&mut f, t);
        }
        RwLockWriteGuard::downgrade(f)
    }

    pub(crate) fn settle(&self, a: &mut Account, f: &Frame, treasury: &AtomicI64) {
        let tick = f.tick;
        let wallet = a.private.as_mut().unwrap();
        if tick == 0 {
            wallet.funding = self
                .settings
                .five
                .as_ref()
                .and_then(|x| x.capital)
                .map(|rules| {
                    let mut funds = capital::Funding::new(rules);
                    if matches!(self.roles[a.idx], Role::Earner | Role::Public) {
                        if let Some(open) = self.settings.five.as_ref().unwrap().open_capital {
                            funds.owner = Some(Box::new(investors::Investor::new(
                                open,
                                self.settings.pool.map_or(0, |p| p.seed),
                                a.idx,
                                rules.entry_cents,
                            )));
                        }
                    }
                    if let Some(plan) = self.five.as_ref().and_then(|p| p.reinvestment.as_ref()) {
                        funds.mandate = plan.start(self.roles[a.idx]);
                    }
                    Box::new(funds)
                });
        }
        let before = a.inbox.income.len();
        let mut total = 0;
        let eligible = self.roles[a.idx] == Role::Earner;
        if eligible && !f.rights.is_empty() {
            wallet.rights = f.rights[a.idx];
        }
        let start = a.idx * self.width;
        for (s, sample) in f.rows[start..start + self.width].iter().enumerate() {
            if wallet.rights != u8::MAX && wallet.rights & (1 << s) == 0 {
                wallet.observed[s] = 0;
                continue;
            }
            let q = a.shares[s];
            let extra = if q == 0 && eligible {
                noise(
                    self.contracts[start + s].key,
                    tick,
                    5,
                    self.settings.flat_noise,
                )
            } else {
                0
            };
            wallet.observed[s] = i64::from(sample.realized + extra);
            if tick == 0 || q == 0 || !eligible {
                continue;
            }
            let amount = wallet.accrue(s, q, sample.realized, self.scale);
            if amount != 0 {
                if let Some(f) = &mut wallet.funding {
                    f.by_stock[s] += amount;
                }
                total += amount;
                a.inbox.income.push(Income::Dividend { stock: s, amount });
            }
        }
        if let Some(audit) = &mut wallet.audit {
            assert_eq!(audit.next, tick);
            audit.next += 1;
            for income in &a.inbox.income[before..] {
                if let Income::Dividend { stock, amount } = *income {
                    audit.paid[stock] += i128::from(amount);
                }
            }
            for (s, &qty) in a.shares.iter().enumerate() {
                let sample = f.rows[start + s];
                audit.truth[s] = (sample, self.contracts[start + s].cohort, qty > 0);
                if tick > 0 {
                    audit.units[s] += i128::from(qty) * i128::from(sample.realized);
                }
                assert_eq!(
                    audit.units[s],
                    audit.paid[s] * i128::from(self.scale) + i128::from(wallet.remainder[s])
                );
                assert!(wallet.remainder[s].abs() < self.scale);
                if qty > 0 {
                    assert_eq!(wallet.observed[s], i64::from(sample.realized));
                }
                if !eligible || (wallet.rights != u8::MAX && wallet.rights & (1 << s) == 0) {
                    assert_eq!(wallet.observed[s], 0);
                    assert_eq!(sample, DividendSample::default());
                }
            }
            assert_eq!(
                audit.paid.iter().sum::<i128>(),
                i128::from(a.stats.dividends) + i128::from(total)
            );
        }
        if total != 0 {
            a.cash += total;
            a.stats.dividends += total;
            treasury.fetch_sub(total, Ordering::Relaxed);
        }
        if let Some(path) = &self.five {
            path.pay(a, tick, eligible, self.scale, treasury);
            if a.private.as_ref().unwrap().funding.is_some() {
                capital::settle(a, treasury, tick, path.reinvestment.as_ref());
            }
        }
    }
}
