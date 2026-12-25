//! Five-stock research world. The hidden path is entirely exogenous. Neither
//! the roster, inventories nor prices enter a center or a personal draw.
use super::{Contract, Frame, Role, Settings, RESILIENT};
use crate::{account::Account, config::Config};
use anyhow::{ensure, Result};
use bot_api::{ComboRule, DividendTurnover, Income, Money, Qty, Tick};
use rand::{seq::SliceRandom, Rng, SeedableRng};
use rand_chacha::ChaCha8Rng;
use serde::{Deserialize, Serialize};
use std::sync::atomic::{AtomicI64, Ordering};

const WIDTH: usize = 5;
pub const MAX_FIVE_TICKS: Tick = 600_000;

#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Five {
    pub regimes: Option<Regimes>,
    pub turnover: Option<DividendTurnover>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub growth: Option<Growth>,
    /// Optional growth calendar. Trading and background paths keep their full duration.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub growth_ticks: Option<Tick>,
    /// Two pauses and two declines in the low-frequency component only.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub growth_waves: bool,
    // Only the audited prefix runner can raise the horizon bound above cfg.ticks.
    // Never accepted from a scenario or included in an ordinary observation.
    #[serde(skip)]
    replay_calendar: Option<Tick>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub capital: Option<super::Capital>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub open_capital: Option<super::OpenCapital>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub reinvestment: Option<super::Reinvestment>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub earnings_cycles: Option<super::EarningsCycles>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub rights: Option<super::Rights>,
}

/// Long-run experiment. Indexed like regimes.json. Not part of Start or
/// Observation. The matched 1x path has the identical short-run disturbances.
#[derive(Clone, Copy, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Growth {
    pub stock: usize,
    pub multiple: u32,
}

impl Growth {
    fn target(self, base: i64, raw: i64, t: Tick, ticks: Tick, waves: bool) -> i64 {
        let start = ticks / 10;
        let full = ticks * 9 / 10;
        let settled = ticks * 19 / 20;
        // Separate truncation is important for identical fluctuations across
        // controls, including when a negative deviation crosses zero.
        let height = i128::from(base) * i128::from(self.multiple - 1);
        let elapsed = i128::from(t.clamp(start, full) - start);
        let span = i128::from(full - start);
        let lift = if waves {
            // Opposite knots sum to 18. The integral and both endpoints match
            // the straight ramp, before integer truncation. No extra RNG draws.
            const PATH: [i128; 9] = [0, 6, 6, 2, 9, 16, 12, 12, 18];
            let cell = (8 * elapsed / span).min(7);
            let part = 8 * elapsed - cell * span;
            let i = cell as usize;
            height * (PATH[i] * (span - part) + PATH[i + 1] * part) / (18 * span)
        } else {
            height * elapsed / span
        };
        let wave = i128::from(raw - base) * i128::from(settled - t.clamp(full, settled))
            / i128::from(settled - full);
        base + (lift + wave) as i64
    }
}

#[derive(Debug, Clone, Copy, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Regimes {
    pub duration: [Tick; 2],
    pub amplitude: i32,
    pub min_move: i32,
    pub flat_pct: u32,
    pub min_moving: usize,
}

impl Five {
    pub fn allow_book_prefix(&mut self, calendar: Tick) {
        self.replay_calendar = Some(calendar);
    }

    pub(super) fn validate(
        &self,
        cfg: &Config,
        s: &Settings,
        earners: usize,
        peak: i128,
    ) -> Result<i128> {
        ensure!(
            cfg.stocks.len() == WIDTH && s.shocks.is_empty() && s.rotation.is_none(),
            "five requires five stocks and its own regime process, no shocks or cohort rotation"
        );
        if let Some(c) = self.earnings_cycles {
            ensure!(
                self.regimes.is_some()
                    && (100..=60_000).contains(&c.period)
                    && c.closed <= c.period / 2,
                "earnings cycles need regimes and a valid session calendar"
            );
        }
        if let Some(c) = self.capital {
            ensure!(
                self.turnover.is_some()
                    && (0..=1_000_000).contains(&c.entry_cents)
                    && c.withdraw_pct <= 100
                    && c.refund_pct <= 100,
                "capital requires turnover, entry 0..10000 yuan and percentages in 0..100"
            );
        }
        if let Some(v) = self.open_capital {
            ensure!(
                self.capital.is_some_and(|c| c.withdraw_pct == 0)
                && self.reinvestment.is_none()
                && (100..=60_000).contains(&v.period)
                && v.stock_pct <= 100 && v.hold_pct <= 100 && v.investor_pct <= 100,
                "open capital needs turnover, no pooled withdrawals, a valid period and percentages in 0..100"
            );
        }
        if let Some(r) = self.reinvestment {
            let ordinary: usize = cfg
                .bots
                .iter()
                .filter(|g| g.bot == "learner")
                .map(|g| g.count)
                .sum();
            ensure!(
                self.capital.is_some_and(|c| c.withdraw_pct>0) && earners < ordinary
                && (1..=100).contains(&r.pct) && r.redeem_pct <= 100
                && (100..=MAX_FIVE_TICKS).contains(&r.period)
                && r.period > cfg.schedule.max_tick_skew + 1,
                "reinvestment needs harvested cash, trading-only desks, a 100..600000 tick period and valid percentages"
            );
        }
        let protected = (earners * s.resilient_bps as usize).div_ceil(10_000);
        ensure!(
            protected < earners,
            "five needs non-protected earners to distribute the common move"
        );
        ensure!(
            cfg.combo_period() == 1
                && cfg.world.combo_scale == cfg.world.dividend_scale
                && cfg.combos.len() <= 10,
            "five uses per-tick pairs at dividend_scale"
        );
        let mut seen = std::collections::BTreeSet::new();
        let mut extra = 0i128;
        let calendar = self.replay_calendar.unwrap_or(cfg.ticks);
        ensure!(
            (cfg.ticks..=MAX_FIVE_TICKS).contains(&calendar)
                && self
                    .growth_ticks
                    .is_none_or(|n| self.growth.is_some() && (100..=calendar).contains(&n)),
            "growth_ticks requires growth and 100..=calendar"
        );
        ensure!(
            !self.growth_waves || self.growth.is_some(),
            "growth_waves requires growth"
        );
        if let Some(g) = self.growth {
            ensure!(
                g.stock < WIDTH && s.centers[g.stock] > 0
                    && (1..=10).contains(&g.multiple)
                    && cfg.ticks >= 100
                    && self.regimes.is_some_and(|r| r.min_moving < WIDTH),
                "growth requires 100+ ticks, a positive initial center, 1..10x and moving background stocks"
            );
            extra += i128::from(s.centers[g.stock]) * i128::from(g.multiple - 1);
        }
        for pair in &cfg.combos {
            let (a, b) = (cfg.stock_index(&pair.a)?, cfg.stock_index(&pair.b)?);
            ensure!(
                a != b
                    && seen.insert((a.min(b), a.max(b)))
                    && pair.start_tick == 0
                    && pair.end_tick.is_none()
                    && pair.bonus != 0
                    && pair.a_units == 1
                    && pair.b_units == 1,
                "five requires distinct permanent 1:1 pairs with a nonzero signed bonus"
            );
            extra += i128::from(pair.bonus).abs();
        }
        if let Some(c) = self.regimes {
            let [lo, hi] = c.duration;
            ensure!(
                lo >= 20
                    && lo <= hi
                    && hi <= 100_000
                    && (1..=WIDTH).contains(&c.min_moving)
                    && c.flat_pct <= 100
                    && (1..=1_000_000).contains(&c.amplitude)
                    && (1..=c.amplitude).contains(&c.min_move),
                "invalid five-stock regime parameters"
            );
        }
        if let Some(c) = self.turnover {
            let [low, high] = c.loss_bps;
            let [min, max] = c.vacancy_ticks;
            ensure!(
                (1..100).contains(&c.floor_pct)
                    && low > 0
                    && low <= high
                    && high < 10_000
                    && c.active_loss_bps
                        .is_none_or(|[a, b]| a > 0 && a <= b && b < low)
                    && c.review_ticks
                        .is_none_or(|[a, b]| c.active_loss_bps.is_some()
                            && a > c.min_tenure.saturating_add(c.confirm_ticks)
                            && a <= b
                            && b <= 100_000)
                    && c.min_tenure > 0
                    && c.confirm_ticks > 0
                    && c.unwind_ticks > 0
                    && c.unwind_pct <= 100
                    && min > 0
                    && min <= max
                    && max <= 100_000,
                "invalid roster floor, loss, confirmation, unwind or vacancy"
            );
        }
        // Include the worst possible cross-sectional centering correction
        // (also for tiny populations), the floor and all incident pair payments.
        let (active, flexible) = if let Some(r) = self.rights {
            let quotas = r.quotas(earners, protected)?;
            if r.tenure > 0 {
                let upper =
                    10 + (2 * WIDTH * quotas.0) as u64 * u64::from(cfg.ticks) / u64::from(r.tenure);
                ensure!(
                    upper <= 8_000_000,
                    "too many rights transfers, increase tenure or reduce population"
                );
            }
            quotas
        } else {
            (earners, earners - protected)
        };
        let amplitude = i128::from(self.regimes.map_or(0, |c| c.amplitude))
            + i128::from(self.earnings_cycles.map_or(0, |_| super::cycles::BOUND));
        let low = i128::from(*s.centers.iter().min().unwrap()) - amplitude;
        let offset = i128::from(s.permanent) + i128::from(s.changing) + 1;
        let bound = offset.max(i128::from(s.resilient_floor) - low);
        Ok(peak + amplitude + 1 + bound * active as i128 / flexible as i128 + 1 + extra)
    }
}

#[derive(Clone, Copy, Default, Serialize)]
pub(super) struct Segment {
    stock: usize, // zero based
    start: Tick,
    end: Tick, // target reached here; not clipped at the simulation boundary
    from: i32,
    to: i32,
}

impl Regimes {
    fn target(self, rng: &mut ChaCha8Rng, base: i32, from: i32) -> i32 {
        // Draw uniformly from both allowed intervals. There is always room
        // on at least one side, even at the extremes. No rejection loop.
        let offset = from - base;
        let left = (offset - self.min_move + self.amplitude + 1).max(0);
        let right = (self.amplitude - offset - self.min_move + 1).max(0);
        let draw = rng.gen_range(0..left + right);
        if draw < left {
            base - self.amplitude + draw
        } else {
            base + (offset + self.min_move + draw - left)
        }
    }
}

/// Each clock changes direction or rests only at its own segment boundary.
/// No pricing target, period relative to the end, or market-wide reset.
fn timeline(
    s: &Settings,
    spec: Option<Regimes>,
    seed: u64,
    n: i64,
    paths: &mut [[i32; 3]],
) -> (
    Vec<Segment>,
    Vec<[i64; WIDTH]>,
    Option<super::cycles::Factors>,
) {
    let mut rng = ChaCha8Rng::seed_from_u64(seed ^ 0x7254_198d_0c33_f839);
    let waves = s.five.as_ref().is_some_and(|f| f.growth_waves);
    let mut segments = Vec::new();
    let mut current = [Segment::default(); WIDTH];
    let ticks = (paths.len() / WIDTH) as Tick;
    let factors = s
        .five
        .as_ref()
        .and_then(|f| f.earnings_cycles)
        .map(|r| r.draw(seed, ticks));
    let mut cursor = [0; 7];
    let growth = s.five.as_ref().and_then(|f| f.growth);
    let calendar = s
        .five
        .as_ref()
        .and_then(|f| f.growth_ticks)
        .unwrap_or(ticks);
    let mut sums = Vec::with_capacity(paths.len() / WIDTH);
    for (t, row) in paths.as_chunks_mut::<WIDTH>().0.iter_mut().enumerate() {
        let t = t as Tick;
        let offsets = factors
            .as_ref()
            .map_or([0; WIDTH], |v| v.offsets(t, n, &mut cursor));
        let mut levels = [0; WIDTH];
        for i in 0..WIDTH {
            let base = s.centers[i];
            if t == current[i].end {
                let from = if t == 0 { base } else { current[i].to };
                let (to, length) = if let Some(c) = spec {
                    let others = current
                        .iter()
                        .filter(|r| {
                            r.end > t && r.to != r.from && growth.is_none_or(|g| r.stock != g.stock)
                        })
                        .count();
                    let pause =
                        t > 0 && others >= c.min_moving && rng.gen_range(0..100) < c.flat_pct;
                    let to = if pause {
                        from
                    } else {
                        c.target(&mut rng, base, from)
                    };
                    (to, rng.gen_range(c.duration[0]..=c.duration[1]))
                } else {
                    (from, Tick::MAX)
                };
                current[i] = Segment {
                    stock: i,
                    start: t,
                    end: t + length,
                    from,
                    to,
                };
                segments.push(current[i]);
            }
            let r = current[i];
            let step = i64::from(r.to - r.from) * i64::from(t - r.start) * n;
            levels[i] = n * i64::from(r.from) + step / i64::from(r.end - r.start) + offsets[i];
            if let Some(g) = growth.filter(|g| g.stock == i) {
                levels[i] = g.target(n * i64::from(base), levels[i], t, calendar, waves);
            }
            row[i] = [levels[i].div_euclid(n) as i32; 3];
        }
        sums.push(levels);
    }
    (segments, sums, factors)
}

pub(super) struct Path {
    pub(super) reinvestment: Option<super::reinvestment::Plan>,
    pub(super) rights: Option<super::rights::Plan>,
    pub(super) segments: Vec<Segment>,
    pub(super) factors: Option<super::cycles::Factors>,
    targets: Vec<[i64; WIDTH]>,
    flexible: i64,
    // Stable random ranks for integer rounding, excluding protected contracts.
    ranks: Vec<(usize, [i64; WIDTH])>,
    pub(super) pairs: Vec<ComboRule>,
}

impl Path {
    pub(super) fn new(
        cfg: &Config,
        s: &Settings,
        spec: &Five,
        roles: &[Role],
        contracts: &[Contract],
        seed: u64,
        paths: &mut [[i32; 3]],
    ) -> Self {
        let mut ranks: Vec<_> = roles
            .iter()
            .enumerate()
            .filter(|(_, r)| **r == Role::Earner)
            .map(|(id, _)| (id * WIDTH, [-1; WIDTH]))
            .collect();
        let mut rng = ChaCha8Rng::seed_from_u64(seed ^ 0xcd88_6c81_02de_6b1f);
        let n = ranks.len();
        let flexible = (n - (n * s.resilient_bps as usize).div_ceil(10_000)) as i64;
        let mut order: Vec<_> = (0..n).collect();
        for stock in 0..WIDTH {
            order.shuffle(&mut rng);
            let mut next = 0;
            for &i in &order {
                if contracts[ranks[i].0 + stock].cohort != RESILIENT {
                    ranks[i].1[stock] = next;
                    next += 1;
                }
            }
            assert_eq!(next, flexible);
        }
        let pairs = cfg.rules(&[0; WIDTH]).combos;
        let rights = spec
            .rights
            .map(|r| super::rights::Plan::new(r, roles, contracts, &pairs, cfg.ticks, seed));
        let (active, flexible) = spec.rights.map_or((n, flexible as usize), |r| {
            r.quotas(n, n - flexible as usize).unwrap()
        });
        let (segments, targets, factors) = timeline(s, spec.regimes, seed, active as i64, paths);
        Self {
            reinvestment: spec.reinvestment.map(|r| {
                super::reinvestment::Plan::new(
                    r,
                    roles,
                    seed,
                    cfg.schedule.max_tick_skew,
                    cfg.ticks,
                )
            }),
            segments,
            factors,
            targets,
            flexible: flexible as i64,
            ranks,
            pairs,
            rights,
        }
    }

    /// Project the mean of private centers onto the hidden trajectory to
    /// within one rate unit *in the sum*. Payment noise remains untouched.
    /// Only the current panel is read. No account locks or holdings here.
    pub(super) fn center(&self, frame: &mut Frame, t: Tick) {
        if let Some(plan) = &self.rights {
            plan.project(frame, self.targets[t as usize], self.flexible);
            return;
        }
        let mut split = [(0, 0); WIDTH];
        for (s, x) in frame.totals.iter_mut().enumerate() {
            let gap = self.targets[t as usize][s] - x.centers;
            split[s] = (
                gap.div_euclid(self.flexible) as i32,
                gap.rem_euclid(self.flexible),
            );
            x.centers += gap;
            x.realized += gap;
            x.positive = 0;
        }
        for &(offset, ranks) in &self.ranks {
            for s in 0..WIDTH {
                let x = &mut frame.rows[offset + s];
                if ranks[s] >= 0 {
                    let (common, residual) = split[s];
                    let change = common + i32::from(ranks[s] < residual);
                    x.center += change;
                    x.realized += change;
                }
                frame.totals[s].positive += usize::from(x.center > 0);
            }
        }
    }

    pub(super) fn pay(
        &self,
        a: &mut Account,
        tick: Tick,
        eligible: bool,
        scale: i64,
        treasury: &AtomicI64,
    ) {
        if !eligible || self.pairs.is_empty() {
            return;
        }
        let wallet = a.private.as_mut().unwrap();
        if wallet.pairs.is_empty() {
            wallet.pairs.resize(self.pairs.len(), Payment::default());
        }
        if tick == 0 {
            return;
        }
        let mut total = 0;
        for (i, (rule, entry)) in self.pairs.iter().zip(&mut wallet.pairs).enumerate() {
            let both = (1 << rule.a) | (1 << rule.b);
            if wallet.rights & both != both {
                continue;
            }
            let sets = rule.sets(&a.shares);
            let amount = entry.accrue(sets, rule.bonus, scale);
            if amount != 0 {
                total += amount;
                a.inbox.income.push(Income::Combo { rule: i, amount });
            }
            if let Some(audit) = &mut wallet.audit {
                audit.pairs[i] += i128::from(sets) * i128::from(rule.bonus);
                assert_eq!(
                    audit.pairs[i],
                    i128::from(entry.paid) * i128::from(scale) + i128::from(entry.remainder)
                );
                assert!(entry.remainder.abs() < scale);
            }
        }
        a.stats.combo_dividends += total;
        if total != 0 {
            a.cash += total;
            treasury.fetch_sub(total, Ordering::Relaxed);
        }
        if wallet.audit.is_some() {
            assert_eq!(
                a.stats.combo_dividends,
                wallet.pairs.iter().map(|r| r.paid).sum::<Money>()
            );
        }
    }
}

#[cfg(test)]
#[path = "five_tests.rs"]
mod tests;

#[derive(Default, Clone, Copy, Serialize)]
pub(super) struct Payment {
    pub(super) paid: Money,
    pub(super) remainder: Money,
    pub(super) set_ticks: Qty,
}

impl Payment {
    fn accrue(&mut self, sets: Qty, rate: Money, scale: i64) -> Money {
        let units = self.remainder + sets * rate;
        self.set_ticks += sets;
        self.remainder = units % scale;
        let amount = units / scale;
        self.paid += amount;
        amount
    }

    // For an unchanged position and a time-constant signed rate there
    // are no sign flips, so this equals the per-tick truncation with carry.
    pub(super) fn passive(sets: Qty, rate: Money, count: Tick, scale: i64) -> Self {
        let set_ticks = sets * i64::from(count);
        let units = i128::from(set_ticks) * i128::from(rate);
        Self {
            set_ticks,
            paid: (units / i128::from(scale)) as Money,
            remainder: (units % i128::from(scale)) as Money,
        }
    }
}
