//! Independent policy state. Every public-only strategy can run with the
//! dividend field erased. Holdings, pending orders and money stay in Learner.
use super::{Belief, Intent};
mod classic;
pub use classic::{Charts, Exits as ClassicExits, Reason as ClassicReason, CLASSIC_TAG};
mod cost;
mod execution;
mod feedback;
mod live;
#[cfg(feature = "dividend-motive-audit")]
pub mod motives;
mod profit;
mod quotes;
mod rush;
pub use cost::{CostLog, Episode, LockChanges, RELEASE_TAG};
pub use rush::{CHASE_TAG, EXIT_TAG};
#[cfg(test)]
mod strategy_tests;
mod trailing;
use profit::TrendLot;
pub use profit::PROFIT_TAG;
pub use trailing::TRAIL_TAG;
#[cfg(test)]
mod tests;
use bot_api::{DividendPolicy, Observation, Price, Qty, Side, Start, Tick};
use rand::{Rng, SeedableRng};
use rand_chacha::ChaCha8Rng;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Family {
    Control,
    Memory,
    Mixed,
    Adaptive(Adaptive),
}

/// Independent switches for paired research. Defaults of older populations
/// and their parameter streams do not depend on these draws.
#[derive(Clone, Copy, Debug, PartialEq, Eq, serde::Serialize)]
pub struct Adaptive {
    pub patient: bool,
    pub two_sided: bool,
    pub take_profit_bps: u32,
    pub take_profit_from: Tick,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub trail_pct: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub pressure: Option<Pressure>,
}

/// Opt-in experiments. Percentages refer to independent draws within the
/// eligible styles. The two cohorts do not overlap.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, serde::Serialize)]
pub struct Pressure {
    pub holders_pct: u32,
    pub release: bool,
    pub release_from: Tick,
    /// Research intervention restricted to already qualified shares of
    /// this stock, one instant before release_from. No cross-agent state.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub existing_stock: Option<usize>,
    pub premium_bps: u32,
    pub freeze: bool,
    pub rush_pct: u32,
    pub post_bps: u32,
    pub cap_bps: u32,
    pub ioc: bool,
    pub budget_pct: u32,
    pub breakout: bool,
    pub rush_from: Tick,
    pub fast_exit: bool,
    pub fast_exit_from: Tick,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub fast_pct: Option<u32>,
}

impl Default for Adaptive {
    fn default() -> Self {
        Self {
            patient: true,
            two_sided: true,
            take_profit_bps: 150,
            take_profit_from: 0,
            trail_pct: None,
            pressure: None,
        }
    }
}

#[derive(Clone, Copy)]
pub struct Assignment {
    pub family: Family,
    pub trading_only: bool,
    pub slot: usize,
    pub seed: u64,
    pub common_prices: bool,
    pub risk: bool,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Style {
    Control,
    Memory,
    Carry,
    Rotation,
    Discount,
    Shield,
    Trend,
    Fade,
    Spread,
    Flow,
    Classic(classic::Kind),
}
use Style::*;

#[derive(Clone, Copy, PartialEq, Eq)]
enum Source {
    Mark,
    Last,
    Midpoint,
    Recent,
}
impl Source {
    fn name(self) -> &'static str {
        match self {
            Self::Mark => "mark",
            Self::Last => "last",
            Self::Midpoint => "mid",
            Self::Recent => "recent_vwap",
        }
    }
    fn read(self, o: &Observation, s: usize) -> f64 {
        let book = &o.books[s];
        match self {
            Self::Mark => book.mark as f64,
            Self::Last => book.last.max(1) as f64,
            Self::Midpoint => match (book.best_bid(), book.best_ask()) {
                (Some(bid), Some(ask)) => 0.5 * (bid + ask) as f64,
                _ => book.last.max(1) as f64,
            },
            Self::Recent => {
                let mut value = 0.;
                let mut qty = 0.;
                for t in o.trades.get(s).into_iter().flatten() {
                    value += t.price as f64 * t.qty as f64;
                    qty += t.qty as f64;
                }
                if qty > 0. {
                    value / qty
                } else {
                    book.last.max(1) as f64
                }
            }
        }
    }
}

#[derive(Default, Clone, Copy)]
struct Signal {
    slow: f64,
    fast: f64,
    spot: f64,
    income: f64,
    sustained: f64,
    flow: f64,
    flow_avg: f64,
    tape: f64,
    bias: i8,
    high: f64,
    stopped: bool,
    biased_since: Tick,
}
impl Signal {
    fn trend(self) -> f64 {
        10_000. * (self.fast / self.slow - 1.)
    }
    fn gap(self) -> f64 {
        10_000. * (self.slow / self.spot - 1.)
    }

    /// Different entry and exit bands. A reversal through the opposite
    /// entry threshold can change the target immediately.
    fn latch(&mut self, score: f64, enter: f64, exit: f64) {
        let old = self.bias;
        self.bias = if score >= enter {
            1
        } else if score <= -enter {
            -1
        } else if score * f64::from(old) <= exit {
            0
        } else {
            old
        };
        if self.bias != old {
            self.high = self.spot;
        }
        self.high = self.high.max(self.spot);
    }
}

pub(super) enum Proposal {
    Original,
    Wait,
    Limit(Side, Price, Qty),
    Cross {
        side: Side,
        limit: Price,
        qty: Qty,
        tag: u64,
        rest: bool,
    },
    TakeProfit {
        bid: Price,
        quantity: Qty,
        unit_cost: Price,
    },
    Both {
        bid: Price,
        ask: Price,
        band: Qty,
    },
}

/// A spread trader opens one working lot at a time per instrument. Store the
/// net cash of that lot (including actual partial-fill fees) until flat.
#[derive(Clone, Copy, Default)]
struct RoundTrip {
    since: Tick,
    qty: Qty,
    cash: i128,
}

#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
pub(super) struct Profile {
    #[cfg(feature = "dividend-motive-audit")]
    audit_account: usize,
    style: Style,
    classic: Option<Box<classic::Trader>>,
    rights: u8,
    pairs: Vec<(usize, usize, f64)>,
    lot: Qty,
    revised: bool,
    pub(super) guard_quotes: bool,
    feedback: Option<Box<feedback::Feedback>>,
    maker_opening: Option<i64>,
    inventory_scale: f64,
    confirm_value: bool,
    pub(super) window_left: Tick,
    protect_income: bool,
    adaptive: Option<Adaptive>,
    profit_threshold: u32,
    trailing: Option<Box<trailing::Trailing>>,
    longs: Vec<TrendLot>,
    holders: Option<Box<cost::Holder>>,
    rush: Option<Box<rush::Rush>>,
    source: Source,
    state: Vec<Signal>,
    working: Vec<RoundTrip>,
    pub stats: DividendPolicy,
    last_update: Option<Tick>,
    span: Tick,
    fast: f64,
    equity_peak: i64,
    // Distributions count for drawdown, never for buying power.
    pub(super) net_withdrawn: i64,
    opening_income: Option<[f64; 5]>,
    local_peak: i64,
    resume: Tick,
    benchmark: Option<Vec<Qty>>,
    pub defensive: bool,
    pub switched: bool,
    risk: bool,
    capital: bool,
    prefer_ask: bool,
    common: bool,
    horizon: f64,
    scale: f64,
    hurdle: f64,
    fee: i64,
    minimum: i64,
}

impl Profile {
    pub fn legacy_anchor(&self) -> bool {
        self.style == Control || self.style == Memory && self.common
    }
    pub fn new(start: &Start, a: Assignment) -> Self {
        let adaptive = match a.family {
            Family::Adaptive(opts) => Some(opts),
            _ => None,
        };
        let style = if a.trading_only {
            match a.slot {
                0..=3 => [Trend, Fade, Spread, Flow][a.slot],
                _ => Classic(classic::Kind::from_slot(a.slot)),
            }
        } else {
            match a.family {
                Family::Control => Control,
                Family::Memory => Memory,
                Family::Mixed | Family::Adaptive(_) => [Carry, Rotation, Discount, Shield][a.slot],
            }
        };
        // No relation to the agent's world seed, private contracts or calendar.
        let mut rng = ChaCha8Rng::seed_from_u64(
            a.seed
                ^ 0xc37a_d458_aa86_9105
                ^ (start.account_index as u64).wrapping_mul(0x9e37_79b9_7f4a_7c15),
        );
        // Nominal slow memory and valuation interval (ticks), entry and
        // risk-off levels (basis points). Each account draws its own values.
        let (name, slow, interval, entry, drawdown) = match style {
            Control => ("control", 150, 1, 15, 0),
            Memory => ("memory", 150, 5, 15, 0),
            Carry => ("carry", 280, 12, 50, 700),
            Rotation => ("rotation", 110, 6, 65, 440),
            Discount => ("discount", 180, 4, 65, 500),
            Shield => ("shield", 70, 8, 60, 200),
            Trend => ("trend", 90, 3, 36, 225),
            Fade => ("fade", 55, 2, 58, 150),
            Spread => ("spread", 28, 1, 32, 90),
            Flow => ("flow", 20, 1, 32, 115),
            Classic(kind) => (kind.name(), 1, 1, 0, 450),
        };
        let heterogeneous = style != Control && !a.common_prices;
        let source = if heterogeneous {
            [Source::Last, Source::Midpoint, Source::Recent, Source::Mark][rng.gen_range(0..4)]
        } else {
            Source::Mark
        };
        let span = if heterogeneous {
            rng.gen_range(slow / 2..=slow * 2)
        } else {
            150
        };
        let cadence = if heterogeneous {
            rng.gen_range(1..=interval * 2)
        } else {
            1
        };
        // Separate parameter stream keeps risk and entry levels fixed across
        // paired tests of homogeneous versus private reference prices.
        let mut prefs = ChaCha8Rng::seed_from_u64(
            a.seed
                ^ 0x342b_e534_0450_6bf7
                ^ (start.account_index as u64).wrapping_mul(0x580c_9bfa_04ff_a339),
        );
        let enter = if matches!(style, Control | Memory) {
            15
        } else {
            prefs.gen_range(entry * 2 / 3..=entry * 4 / 3)
        };
        let leave = if matches!(style, Control | Memory) {
            15
        } else {
            prefs.gen_range(enter / 6..=enter / 2)
        };
        let limit = if drawdown == 0 {
            0
        } else {
            prefs.gen_range(drawdown * 2 / 3..=drawdown * 4 / 3)
        };
        let equity = start.cash
            + start
                .shares
                .iter()
                .zip(&start.rules.stocks)
                .map(|(&q, b)| q * b.initial_price)
                .sum::<i64>();
        let profit_threshold = if style == Trend {
            adaptive.map_or(0, |opts| {
                let bps = opts.take_profit_bps;
                if bps == 0 {
                    return 0;
                }
                let mut targets = ChaCha8Rng::seed_from_u64(
                    a.seed
                        ^ 0x1c36_8d9a_5108_aa1f
                        ^ (start.account_index as u64).wrapping_mul(0x7e7a_ccb1_00ef_46a5),
                );
                targets.gen_range((bps - bps / 3)..=bps.saturating_add(bps / 3))
            })
        } else {
            0
        };
        let pressure = adaptive.and_then(|p| p.pressure);
        let holders = pressure.and_then(|settings| cost::Holder::new(start, a, style, settings));
        // Keep old loss-lock / recovery behaviour separate from profit trailing.
        let trailing = adaptive
            .and_then(|opts| opts.trail_pct)
            .filter(|_| holders.is_none())
            .and_then(|pct| trailing::Trailing::new(start, a, pct));
        Self {
            style,
            #[cfg(feature = "dividend-motive-audit")]
            audit_account: start.account_index,
            classic: None,
            rights: u8::MAX,
            pairs: Vec::new(),
            lot: start.param("lot", 8.) as Qty,
            revised: false,
            guard_quotes: false,
            feedback: None,
            maker_opening: None,
            inventory_scale: 1.,
            confirm_value: false,
            window_left: Tick::MAX,
            protect_income: false,
            adaptive,
            profit_threshold,
            holders,
            trailing,
            rush: pressure.and_then(|settings| rush::Rush::new(start, a, style, settings)),
            longs: if profit_threshold > 0 {
                vec![TrendLot::default(); start.shares.len()]
            } else {
                Vec::new()
            },
            source,
            working: if style == Spread && !adaptive.is_some_and(|opts| opts.two_sided) {
                vec![RoundTrip::default(); start.shares.len()]
            } else {
                Vec::new()
            },
            state: start
                .rules
                .stocks
                .iter()
                .map(|b| {
                    let p = b.initial_price as f64;
                    Signal {
                        slow: p,
                        fast: p,
                        spot: p,
                        high: p,
                        ..Signal::default()
                    }
                })
                .collect(),
            stats: DividendPolicy {
                style: if style == Spread && adaptive.is_some_and(|x| x.two_sided) {
                    "maker"
                } else {
                    name
                },
                source: source.name(),
                trading_only: a.trading_only,
                price_memory: span,
                valuation_interval: cadence,
                entry_bps: enter,
                exit_bps: leave,
                drawdown_limit_bps: limit,
                relative_risk: a.trading_only,
                cooldown: if limit == 0 {
                    0
                } else {
                    prefs.gen_range(60..=180)
                },
                ..DividendPolicy::default()
            },
            last_update: None,
            span,
            fast: (span as f64 / 7.).max(2.),
            equity_peak: equity,
            net_withdrawn: 0,
            opening_income: None,
            local_peak: equity,
            resume: 0,
            benchmark: a.trading_only.then(|| start.shares.clone()),
            defensive: false,
            switched: false,
            risk: a.risk && limit > 0,
            common: !heterogeneous,
            capital: start.param("value_inventory", 0.) == 1.
                || matches!(style, Carry | Discount | Rotation | Fade),
            prefer_ask: prefs.gen(),
            horizon: start.param("horizon", 500.),
            scale: start.rules.dividend_scale as f64,
            hurdle: start.param("hurdle", 25.),
            fee: start.rules.trade_fee_bps,
            minimum: start.rules.min_fee_per_share,
        }
    }

    pub(super) fn five(&mut self, start: &Start, a: Assignment, behavior: super::five::Behavior) {
        let super::five::Behavior {
            revised,
            charts,
            aware,
            guard_quotes: guard,
            cash_rebid: _,
            maker_budget: _,
            pace_sales,
            maker_reserve,
            learn_quotes,
            confirm_pct,
            short_trend_pct,
            classic_exits,
            income_ticks,
        } = behavior;
        self.revised = revised;
        if let Classic(kind) = self.style {
            let charts = charts.expect("daily strategy without public tape");
            self.stats.source = "session_and_last";
            self.stats.valuation_interval = charts.period;
            let trader = classic::Trader::new(charts, kind, start, a, classic_exits);
            self.stats.turtle_reset = trader.turtle_reset;
            self.stats.classic_trail = trader.trail;
            self.stats.price_memory = trader.memory();
            self.classic = Some(trader);
            return;
        }
        if income_ticks > 0 && !self.stats.trading_only {
            // Investment horizons differ even within a strategy. The calendar
            // is public; a future personal loss of income rights is not.
            let (lo, hi) = match self.style {
                Carry => (6, 12),
                Rotation => (2, 6),
                Discount => (4, 10),
                Shield => (1, 4),
                _ => (0, 0),
            };
            if hi > 0 {
                let mut term = ChaCha8Rng::seed_from_u64(
                    a.seed
                        ^ 0x3a8a_4719_141f_208b
                        ^ (start.account_index as u64).wrapping_mul(0x7448_fc7a_e331_da97),
                );
                self.stats.income_horizon = Some(
                    term.gen_range(income_ticks * lo / 12..=income_ticks * hi / 12)
                        .max(1),
                );
                for x in &mut self.state {
                    x.sustained = self.hurdle;
                }
            }
        }
        if aware && !self.stats.trading_only {
            self.pairs = start
                .rules
                .combos
                .iter()
                .map(|c| (c.a, c.b, c.bonus as f64))
                .collect();
        }
        self.guard_quotes = guard && self.style == Spread;
        self.stats.paced_sells = pace_sales.then_some(0);
        // five() is called on construction, before the first price update.
        self.maker_opening =
            (maker_reserve && self.guard_quotes && self.bilateral()).then_some(self.equity_peak);
        if self.guard_quotes && learn_quotes.applies(self.bilateral()) {
            self.feedback = Some(Box::new(feedback::Feedback::new(
                self.state.len(),
                learn_quotes == super::five::LearnQuotes::Horizon,
            )));
        }
        if matches!(self.style, Discount | Fade) {
            let mut draw = ChaCha8Rng::seed_from_u64(
                a.seed
                    ^ 0x6674_029e_6f0f_faa7
                    ^ (start.account_index as u64).wrapping_mul(0x888f_31dc_f8d4_84af),
            );
            self.confirm_value = draw.gen_range(0u32..100) < confirm_pct;
            self.stats.confirm_value = Some(self.confirm_value);
        }
        self.protect_income = self.style == Shield;
        if self.style == Trend {
            let mut draw = ChaCha8Rng::seed_from_u64(
                a.seed
                    ^ 0x3194_5ee7_18de_a48b
                    ^ (start.account_index as u64).wrapping_mul(0x4212_a576_0089_4247),
            );
            self.stats.short_trend = Some(draw.gen_range(0u32..100) < short_trend_pct);
        }
        if let Some(rush) = &mut self.rush {
            rush.rolling = true;
            rush.revised = revised;
        }
    }

    #[cfg(test)]
    pub(super) fn forecast(&self, s: usize) -> f64 {
        self.state[s].income
    }

    pub(super) fn retire(&mut self, tick: Tick) {
        if let Some(h) = &mut self.holders {
            h.retire(tick);
        }
    }

    pub(super) fn receive(&mut self, o: &Observation) {
        if let Some(trader) = &mut self.classic {
            trader.receive(o);
        } else {
            self.fills(&o.fills);
        }
    }

    pub fn fills(&mut self, fills: &[bot_api::Fill]) {
        if let Some(trail) = &mut self.trailing {
            trail.receive(fills);
        }
        if let Some(feedback) = &mut self.feedback {
            feedback.fills(fills);
        }
        if let Some(holder) = &mut self.holders {
            for fill in fills {
                holder.fill(fill);
            }
        }
        if !self.longs.is_empty() {
            for fill in fills {
                self.longs[fill.stock].fill(fill);
            }
        }
        if self.working.is_empty() {
            return;
        }
        for fill in fills {
            let lot = &mut self.working[fill.stock];
            if lot.qty == 0 {
                lot.since = fill.tick;
                lot.cash = 0;
            }
            let q = if fill.side == Side::Buy {
                fill.qty
            } else {
                -fill.qty
            };
            lot.qty += q;
            lot.cash -= i128::from(q) * i128::from(fill.price) + i128::from(fill.fee);
        }
    }

    pub(super) fn log_costs(&mut self, log: &std::sync::Arc<CostLog>) {
        log.register(
            self.holders.is_some(),
            self.rush.is_some(),
            self.rush.as_ref().is_some_and(|r| r.fast_exit()),
        );
        if let Some(rush) = &mut self.rush {
            rush.log = Some(std::sync::Arc::clone(log));
        }
        if let Some(holder) = &mut self.holders {
            holder.log = Some(std::sync::Arc::clone(log));
        }
    }

    pub(super) fn cost_decision(
        &mut self,
        o: &Observation,
        s: usize,
        ordinary: Proposal,
    ) -> Proposal {
        if let Some(holder) = &mut self.holders {
            holder.decide(o, s, self.defensive, ordinary)
        } else if let Some(trail) = &mut self.trailing {
            trail.decide(o, s, ordinary, self.defensive, self.fee, self.minimum)
        } else {
            ordinary
        }
    }

    pub(super) fn focus(
        &mut self,
        o: &Observation,
        left: Tick,
        s: usize,
    ) -> Option<(usize, Proposal)> {
        if let Some(trader) = &mut self.classic {
            return Some(trader.decide(o, s, self.defensive));
        }
        self.rush.as_mut()?.decide(o, left, self.defensive)
    }

    fn risk_check(&mut self, t: Tick, equity: i64, benchmark_pnl: i64) {
        self.switched = false;
        let dd = |peak: i64, equity: i64| -> u32 {
            if peak <= 0 || equity >= peak {
                0
            } else {
                ((i128::from(peak) - i128::from(equity)) * 10_000 / i128::from(peak))
                    .min(u32::MAX as i128) as u32
            }
        };
        self.equity_peak = self.equity_peak.max(equity);
        self.stats.worst_drawdown_bps = self
            .stats
            .worst_drawdown_bps
            .max(dd(self.equity_peak, equity));
        if !self.risk {
            return;
        }
        // Trading-only accounts have no yield to estimate. They can mark
        // their own buy-and-hold benchmark exactly from the public book.
        let equity = equity - benchmark_pnl;
        if self.defensive && t >= self.resume {
            self.local_peak = equity;
            self.defensive = false;
        }
        self.local_peak = self.local_peak.max(equity);
        if !self.defensive && dd(self.local_peak, equity) >= self.stats.drawdown_limit_bps {
            self.stats.risk_events += 1;
            self.switched = true;
            self.defensive = true;
            self.resume = t.saturating_add(self.stats.cooldown);
        }
        self.stats.defensive_ticks += u32::from(self.defensive);
    }

    pub(super) fn set_opening(&mut self, active: bool) {
        if active && self.opening_income.is_none() {
            // Freeze only the trader's own last estimates. Public desks do
            // not have income estimates and never see the current panel.
            self.opening_income = Some(std::array::from_fn(|s| {
                self.state.get(s).map_or(0., |x| x.income)
            }));
        } else if !active {
            self.opening_income = None;
        }
    }

    fn revision(&self, s: usize) -> f64 {
        let Some(before) = &self.opening_income else {
            return 0.;
        };
        let x = self.state[s];
        let private = if self.stats.trading_only {
            0.
        } else {
            before.get(s).map_or(0., |prior| x.income - prior)
        };
        (0.65 * private + 0.20 * x.trend() + 20. * x.flow).clamp(-225., 225.)
    }

    pub(super) fn rights_changed(&mut self, mask: u8) {
        if self.stats.income_horizon.is_some() {
            let changed = self.rights ^ mask;
            for (s, x) in self.state.iter_mut().enumerate() {
                if changed & (1 << s) != 0 {
                    x.sustained = if mask & (1 << s) == 0 {
                        0.
                    } else {
                        self.hurdle
                    };
                }
            }
        }
        self.rights = mask;
        // Reprice at the next self-scheduled valuation, never wake a resting bot.
        self.last_update = None;
    }

    /// All signals are current or historical and local to the decision.
    /// Valuation is sample-and-hold. A long absence never replays missed books.
    pub fn update(&mut self, o: &Observation, assets: &mut [Belief]) {
        if let Some(feedback) = &mut self.feedback {
            feedback.update(o);
        }
        let benchmark_pnl = self
            .benchmark
            .as_ref()
            .filter(|_| self.risk)
            .map_or(0, |shares| {
                shares
                    .iter()
                    .zip(assets.iter().zip(&o.books))
                    .map(|(&q, (b, book))| q * (book.mark - b.opening))
                    .sum()
            });
        self.risk_check(o.tick, o.account.equity + self.net_withdrawn, benchmark_pnl);
        if let Some(trader) = &mut self.classic {
            self.stats.updates += u32::from(trader.refresh(o.tick));
            return;
        }
        if self.legacy_anchor() {
            self.stats.updates += 1;
            return;
        }
        let age = self.last_update.map_or(1, |last| o.tick - last);
        if self.last_update.is_none() || age >= self.stats.valuation_interval {
            self.last_update = Some(o.tick);
            self.stats.updates += 1;
            // Discount by elapsed personal time, using only the new observation.
            let weight = |memory: f64| {
                if age == 1 {
                    1. / memory
                } else {
                    1. - (1. - 1. / memory).powi(age.min(i32::MAX as Tick) as i32)
                }
            };
            let slow = weight(self.span as f64);
            let flow_weight = if self.revised { weight(6.) } else { 1. };
            let fast = weight(self.fast);
            let horizon = self.stats.income_horizon.map_or(self.horizon, f64::from);
            let near = self.horizon.min(horizon);
            let distant = horizon - near;
            // Do not extrapolate a noisy recent sample over a multi-day hold.
            // Only evidence that lasts through a slower personal average
            // contributes to cash flows beyond the short estimate.
            let persistence = if distant > 0. {
                weight((horizon / 10.).clamp(80., 600.))
            } else {
                0.
            };
            for (s, x) in self.state.iter_mut().enumerate() {
                x.spot = self.source.read(o, s);
                x.slow += slow * (x.spot - x.slow);
                x.fast += fast * (x.spot - x.fast);
                if !self.stats.trading_only {
                    let hurdle = self.hurdle * x.slow / assets[s].opening as f64;
                    let mut expected = (assets[s].mean - hurdle) * near;
                    if distant > 0. {
                        x.sustained += persistence * (assets[s].mean - x.sustained);
                        expected += (x.sustained - hurdle) * distant;
                    }
                    x.income = expected / self.scale / x.slow * 10_000.;
                }
                if self.style == Flow
                    || (self.revised && matches!(self.style, Discount | Fade | Trend))
                    || self.guard_quotes
                    || self.confirm_value
                    || self.stats.short_trend == Some(true)
                {
                    let b = &o.books[s];
                    let bid = b.bids.iter().map(|l| l.qty as f64).sum::<f64>();
                    let ask = b.asks.iter().map(|l| l.qty as f64).sum::<f64>();
                    let (bid, ask) = if self.revised {
                        live::outside_depth(o, s, bid, ask)
                    } else {
                        (bid, ask)
                    };
                    let (mut net, mut vol) = (0., 0.);
                    for fill in o.trades.get(s).into_iter().flatten() {
                        vol += fill.qty as f64;
                        net += if fill.aggressor == Side::Buy {
                            fill.qty as f64
                        } else {
                            -(fill.qty as f64)
                        };
                    }
                    x.flow = 0.55 * net / vol.max(1.) + 0.45 * (bid - ask) / (bid + ask).max(1.);
                    if self.revised {
                        x.tape = net / vol.max(1.);
                        // Silence ages the old signal. A single fresh snapshot
                        // after a break is still only one observation.
                        x.flow_avg =
                            (1. - flow_weight) * x.flow_avg + flow_weight.min(1. / 3.) * x.flow;
                    }
                }
            }
            // The smaller leg earns (or costs) the next set. Average the two
            // one-lot marginal values around a tie, so a single fill does
            // not switch the full premium from one stock to its partner.
            for &(a, b, rate) in &self.pairs {
                let both = (1 << a) | (1 << b);
                if self.rights & both != both {
                    continue;
                }
                let diff = (o.account.shares[b] - o.account.shares[a]).clamp(-self.lot, self.lot);
                let weight = 0.5 + 0.5 * diff as f64 / self.lot as f64;
                let premium = rate * horizon / self.scale * 10_000.;
                self.state[a].income += weight * premium / self.state[a].slow;
                self.state[b].income += (1. - weight) * premium / self.state[b].slow;
            }
        }
        if self.style == Memory && !self.common {
            for (b, x) in assets.iter_mut().zip(&self.state) {
                b.anchor = x.slow;
            }
        }
    }
}
