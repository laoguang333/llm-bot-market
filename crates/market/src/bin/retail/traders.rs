//! Ordinary traders and market makers shared by the Tier 0 clock and older experiments.
//! Only the separate maker cohort observes the inside market.
use super::*;
use panel::{Allocation, Opinions, Panel};
use serde_json::json;
use std::{collections::VecDeque, fs, hint::black_box, time::Instant};
use study::{Activity, Mode};

#[path = "acceptance.rs"]
mod acceptance;
#[path = "distribution.rs"]
mod distribution;
#[path = "flow.rs"]
mod flow;
#[path = "intent.rs"]
mod intent;
#[path = "lines.rs"]
mod lines;
#[path = "quotes.rs"]
mod quotes;
#[path = "resilience.rs"]
mod resilience;

const PERIODS: [usize; 5] = [1, 5, 15, 30, 60];
const PREFIX: usize = 104 * 30 * 60;
const WARM: usize = 3300;

#[derive(Deserialize)]
pub(super) struct Model {
    code: String,
    unit: f32,
    macd: [u32; 3],
    direction: [f32; 3],
    network: net::Layer,
    horizon: Vec<usize>,
    mirror_check: [f32; 4],
    #[serde(skip)]
    weights: Vec<[f32; 30]>,
    #[serde(skip)]
    panel: Option<Panel>,
    #[serde(skip)]
    lines: Option<lines::Network>,
    #[serde(skip)]
    flow: Option<flow::Weights>,
}
impl Model {
    pub(super) fn load(dir: &Path, code: &str) -> Result<Self> {
        let mut m: Self = serde_json::from_slice(&fs::read(dir.join(format!("{code}.json")))?)?;
        ensure!(
            m.code == code
                && m.unit > 0.
                && m.macd == [24, 52, 9]
                && m.direction.iter().all(|v| (0.0..=1.).contains(v))
                && m.horizon.len() == N
                && m.horizon.iter().all(|&i| i < 3),
            "invalid v5 model"
        );
        m.network.verify(48, 32, 4)?;
        let pred = m.predict(m.network.input.as_slice().try_into().unwrap());
        ensure!(
            pred.iter()
                .zip(m.mirror_check)
                .all(|(a, b)| (a - b).abs() < 1e-4),
            "mirror parity"
        );
        let bytes = fs::read(dir.join(format!("{code}.bin")))?;
        ensure!(bytes.len() == N * 30 * 4, "invalid head count");
        m.weights = bytes
            .as_chunks::<120>()
            .0
            .iter()
            .map(|w| {
                std::array::from_fn(|n| f32::from_le_bytes(w[n * 4..n * 4 + 4].try_into().unwrap()))
            })
            .collect();
        ensure!(
            m.weights.iter().flatten().all(|v| v.is_finite()),
            "nonfinite head"
        );
        Ok(m)
    }
    fn predict(&self, mut x: [f32; 48]) -> [f32; 4] {
        let mut y = self.network.forward(&x);
        panel::reflect(&mut x);
        let mirror = self.network.forward(&x);
        for j in 0..4 {
            y[j] = 0.5 * (y[j] + if j == 3 { mirror[j] } else { -mirror[j] });
        }
        y
    }
    fn policy(&self, head: usize, x: [f32; 10]) -> [f32; 3] {
        let mut logits = [0f32; 3];
        for (&v, row) in x.iter().zip(self.weights[head].as_chunks::<3>().0) {
            for j in 0..3 {
                logits[j] += v * row[j];
            }
        }
        let peak = logits[0].max(logits[1]).max(logits[2]);
        let p = logits.map(|z| (z - peak).exp());
        let total = p[0] + p[1] + p[2];
        p.map(|z| z / total)
    }
}

#[derive(Default, Clone, Copy)]
struct Ema {
    fast: f64,
    slow: f64,
    dea: f64,
    started: bool,
}
impl Ema {
    fn push(&mut self, c: f64) -> [f32; 3] {
        if !self.started {
            self.fast = c;
            self.slow = c;
            self.started = true;
        }
        self.fast += (c - self.fast) * 2. / 25.;
        self.slow += (c - self.slow) * 2. / 53.;
        let dif = self.fast - self.slow;
        self.dea += (dif - self.dea) * 2. / 10.;
        [dif as f32, self.dea as f32, (2. * (dif - self.dea)) as f32]
    }
}

// At each scale maintain 1 + 5 + 30 interleaved recursive states, because
// each rolling close belongs to one phase of each indicator.
#[derive(Clone)]
struct Signals {
    states: [[Ema; 36]; 5],
    forecast: [[f32; 4]; 5],
    opinions: [Opinions; 5],
    lines: Vec<lines::State>,
    quote_states: [bool; 8],
    gaps: [f32; lines::GROUPS],
}
impl Signals {
    fn new() -> Self {
        Self {
            states: [[Ema::default(); 36]; 5],
            forecast: [[0.; 4]; 5],
            opinions: [[[0.; 2]; panel::COUNT]; 5],
            lines: vec![],
            quote_states: [false; 8],
            gaps: [0.; lines::GROUPS],
        }
    }
    fn push(&mut self, g: usize, t: usize, close: i64) -> [[f32; 3]; 3] {
        let s = PERIODS[g];
        let j = t / s;
        [0, 1 + j % 5, 6 + j % 30].map(|k| self.states[g][k].push(close as f64))
    }
    fn line_close(&mut self, phase: usize, price: i64, network: &lines::Network, config: Job5) {
        let line = &mut self.lines[phase];
        line.update(network, price);
        if config.line_quotes.is_some_and(quotes::Style::reads_shape) {
            line.update_quote_chance();
        }
    }
    fn update(&mut self, m: &Model, h: &[Bar], config: Job5) {
        let t = h.len() - 1;
        if let Some(network) = &m.lines {
            self.line_close(0, h[t].c, network, config);
            if matches!(config.acceptance, Some(PulseStudy::Resilience { resilience }) if resilience.uses_gap())
            {
                self.gaps = self.lines[0].gaps(m.unit);
            }
            return;
        }
        for (g, &s) in PERIODS
            .iter()
            .enumerate()
            .take(if config.mixed { 5 } else { 1 })
        {
            if !t.is_multiple_of(s) {
                continue;
            }
            let macd = self.push(g, t, h[t].c);
            let x = inputs(h, m.unit, s, macd);
            if config.allocation != Allocation::Legacy {
                let opinions = m.panel.as_ref().unwrap().predict(x);
                let mean =
                    |j: usize| opinions.iter().map(|o| o[j]).sum::<f32>() / panel::COUNT as f32;
                let d = mean(0);
                self.forecast[g] = [d, d, d, mean(1)];
                self.opinions[g] = if config.allocation == Allocation::Amplified {
                    // Sensitivity arm: hold the unweighted panel mean fixed,
                    // amplify only disagreement on direction, never volatility.
                    opinions.map(|[v, vol]| [d + 4. * (v - d), vol])
                } else {
                    opinions
                };
                continue;
            }
            let mut f = m.predict(x);
            for i in 0..3 {
                f[i] *= m.direction[i];
            }
            self.forecast[g] = f;
        }
    }
}
fn inputs(h: &[Bar], unit: f32, s: usize, macd: [[f32; 3]; 3]) -> [f32; 48] {
    let features = net::shared_features::<false>(h, unit, s);
    let mut x = [0.; 48];
    for (i, r) in x.as_chunks_mut::<16>().0.iter_mut().enumerate() {
        r[..10].copy_from_slice(&features[i][..10]);
        let divisor = unit * ((s * [1, 5, 30][i]) as f32).sqrt();
        for j in 0..3 {
            r[10 + j] = (macd[i][j] / divisor).clamp(-10., 10.);
        }
        r[13..].copy_from_slice(&features[i][12..]);
    }
    x
}

#[derive(Clone, Copy, Deserialize, Serialize)]
#[serde(untagged)]
enum PulseStudy {
    Three([i64; 2]),
    LineWaves {
        line_waves: i64,
    },
    Extended {
        five_waves: [i64; 2],
    },
    Resilience {
        resilience: resilience::Settings,
    },
    CoverDelay {
        delay_short_cover: i64,
    },
    Distribution {
        distribution: distribution::Settings,
    },
    BuyPace {
        buy_pace: i64,
    },
    IntentStudy {
        intent_study: i64,
    },
    IntentMixture {
        intent_mixture: i64,
    },
}

#[derive(Clone, Copy, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Job5 {
    seed: u64,
    pub(super) population: usize,
    minutes: usize,
    mixed: bool,
    market_pct: u32,
    life_seconds: usize,
    #[serde(default)]
    whale: i64,
    #[serde(default)]
    fixed: bool,
    #[serde(default)]
    shift: f32,
    #[serde(default = "direction_gain")]
    gain: f32,
    #[serde(default)]
    benchmark: bool,
    #[serde(default)]
    capture: bool,
    #[serde(default)]
    allocation: Allocation,
    #[serde(default)]
    execution: intent::Mode,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    mirror_line_prefix: bool,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    neutral_line_direction: bool,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    quote_at_live_trade: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    line_quotes: Option<quotes::Style>,
    #[serde(default = "one_phase", skip_serializing_if = "single_phase")]
    line_phases: usize,
    #[serde(default, skip_serializing_if = "default_line_prefix")]
    line_prefix: usize,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    acceptance: Option<PulseStudy>,
}
fn direction_gain() -> f32 {
    0.25
}
fn default_line_prefix(start: &usize) -> bool {
    *start == 0
}
fn one_phase() -> usize {
    1
}
fn single_phase(n: &usize) -> bool {
    *n == 1
}
impl Job5 {
    fn flow(self) -> Option<flow::Plan> {
        match self.acceptance {
            Some(PulseStudy::Resilience { resilience }) => resilience.flow,
            _ => None,
        }
    }
    pub(super) fn validate(self) -> Result<()> {
        ensure!(
            self.flow().is_none()
                || (self.line_quotes == Some(quotes::Style::ChartProtected)
                    && self.line_phases == 1
                    && self.execution == intent::Mode::Original),
            "flow study requires original two-line protected orders"
        );
        ensure!(
            (N..=100000).contains(&self.population)
                && self.population.is_multiple_of(10)
                && (1..=82800).contains(&self.minutes)
                && self.market_pct <= 100
                && (-2.0..=2.).contains(&self.shift)
                && (0.0..=1.).contains(&self.gain)
                && (1..=300).contains(&self.life_seconds)
                && (-300..=300).contains(&self.whale)
                && (self.whale == 0 || self.minutes >= 80),
            "invalid v5 job"
        );
        if let Some(plan) = self.acceptance {
            let [low, high] = match plan {
                PulseStudy::Resilience { resilience } => {
                    resilience.validate()?;
                    ensure!(
                        !resilience.uses_gap()
                            || (self.line_phases == 1
                                && self.line_quotes == Some(quotes::Style::ChartProtected)),
                        "responsive pricing requires synchronous protected quotes"
                    );
                    resilience.doses
                }
                PulseStudy::LineWaves { line_waves } => [line_waves; 2],
                PulseStudy::Three(doses) | PulseStudy::Extended { five_waves: doses } => doses,
                PulseStudy::CoverDelay {
                    delay_short_cover: dose,
                } => [dose, dose],
                PulseStudy::Distribution { distribution } => [distribution.dose; 2],
                PulseStudy::BuyPace { buy_pace } => [buy_pace; 2],
                PulseStudy::IntentStudy { intent_study }
                | PulseStudy::IntentMixture {
                    intent_mixture: intent_study,
                } => {
                    ensure!(
                        self.execution == intent::Mode::Original
                            && self.allocation == Allocation::Diverse,
                        "intent study starts from the original diverse population"
                    );
                    [intent_study; 2]
                }
            };
            ensure!(
                self.whale == 0
                    && self.minutes == 480
                    && low >= 3000
                    && high >= low
                    && high <= 100000
                    && !self.benchmark
                    && !self.capture,
                "invalid acceptance setup"
            );
        }
        Ok(())
    }
}

#[derive(Default, Serialize)]
struct Stats {
    // Submitted limit lots at 0, 1–2, 3–5, 6–11, and 12+ quote ticks from the closed price.
    #[serde(skip)]
    quote_distances: [i64; 5],
    #[serde(skip)]
    quote_through: i64,
    #[serde(skip)]
    last_mid_twice: Option<i64>,
    // Only discretionary, target-aware accounts. Lots below are actual taker fills.
    target_active: i64,
    target_satisfied: i64,
    bull_long_sold: i64,
    bear_short_bought: i64,
    decisions: usize,
    changed_actions: usize,
    probability_delta: f64,
    goal_flow: [[i64; 6]; 2],
    market: i64,
    limit: i64,
    market_filled: i64,
    limit_crossed: i64,
    posted: i64,
    expired: i64,
    replaced: i64,
    forced: i64,
}
#[derive(Serialize, Clone, Copy)]
struct Example {
    head: usize,
    x: [f32; 10],
    prob: [f32; 3],
}
pub(super) struct Simulation<'a> {
    pub(super) w: World,
    model: &'a Model,
    activity: &'a Activity,
    pub(super) config: Job5,
    prices: Vec<intent::PriceMemo>,
    flow: Option<Box<flow::State>>,
    signals: Signals,
    noise: ChaCha8Rng,
    queue: VecDeque<(usize, u64)>,
    stats: Stats,
    samples: Vec<Example>,
    pub(super) elapsed: usize,
}
// The four-clock driver owns scheduling. Account-specific signals, budgets,
// quotes and RNG state stay here and are never shared between branches.
pub(super) fn load_models(root: &Path, code: &str) -> Result<(Model, Activity)> {
    ensure!(
        matches!(code, "v" | "l" | "pp" | "p" | "bu"),
        "unsupported product"
    );
    let mut m = Model::load(&root.join("retail-v5"), code)?;
    m.lines = Some(lines::Network::load(&root.join("retail-lines"), code)?);
    m.flow = Some(flow::Weights::load(
        &root.join("retail-flow"),
        code,
        m.unit,
    )?);
    let activity = Activity::load(&root.join("retail-v3"), code)?;
    Ok((m, activity))
}

impl Simulation<'_> {
    pub(super) fn branch(&self) -> Self {
        let w = self.w.branch();
        Self {
            w,
            model: self.model,
            activity: self.activity,
            config: self.config,
            prices: self.prices.clone(),
            flow: self.flow.clone(),
            signals: self.signals.clone(),
            noise: self.noise.clone(),
            queue: self.queue.clone(),
            stats: Stats::default(),
            samples: vec![],
            elapsed: self.elapsed,
        }
    }

    pub(super) fn calibrated_rate(&mut self, recent: &[Bar]) -> usize {
        let shock = self.noise.gen::<u8>() as usize;
        self.activity.rate(recent, Mode::Calibrated, shock)
    }

    pub(super) fn unit(&self) -> f32 {
        self.model.unit
    }

    pub(super) fn prepare_signals(&mut self) {
        self.signals
            .update(self.model, &self.w.history, self.config);
        if let Some(state) = &mut self.flow {
            state.prepare_exits(&self.w.history);
        }
    }

    pub(super) fn set_live_fraction(&mut self, pct: u32) {
        let Some(PulseStudy::Resilience { resilience }) = &mut self.config.acceptance else {
            unreachable!("validated retail mix")
        };
        resilience.live_pct = pct;
    }

    pub(super) fn maker_groups(&self) -> usize {
        self.flow.as_ref().map_or(0, |f| f.groups())
    }

    pub(super) fn quote_group(&mut self, group: usize) {
        self.flow
            .as_mut()
            .unwrap()
            .quote(&mut self.w, self.model, group);
    }
}

impl<'a> Simulation<'a> {
    pub(super) fn new(
        model: &'a Model,
        activity: &'a Activity,
        config: Job5,
        prefix: &[Bar],
    ) -> Self {
        let mut w = World::new(config.seed);
        let flow = config
            .flow()
            .map(|plan| Box::new(flow::State::new(plan, config)));
        w.population = config.population + flow.as_ref().map_or(0, |s| s.makers());
        w.a.resize(w.population + 1, Account::default());
        let mut signals = Signals::new();
        if let Some(m) = &model.lines {
            let state = lines::State::new(m, config.line_prefix, config.mirror_line_prefix);
            signals.lines = vec![state; config.line_phases];
            for phase in signals.lines.iter_mut().skip(1) {
                phase.update(m, START);
                if config.line_quotes.is_some_and(quotes::Style::reads_shape) {
                    phase.update_quote_chance();
                }
            }
        }
        if !prefix.is_empty() {
            // Preserve only endogenous history; portfolios and orders start fresh.
            assert_eq!(prefix.len(), PREFIX + 1);
            let offset = START - prefix[PREFIX].c;
            w.history = prefix.to_vec();
            for (t, b) in w.history.iter_mut().enumerate() {
                b.o += offset;
                b.h += offset;
                b.l += offset;
                b.c += offset;
                if t < PREFIX {
                    for (g, s) in PERIODS.into_iter().enumerate() {
                        if t.is_multiple_of(s) {
                            signals.push(g, t, b.c);
                        }
                    }
                }
            }
        }
        w.history.reserve(WARM + config.minutes);
        Self {
            w,
            model,
            activity,
            config,
            prices: config.execution.price_memory(config.population),
            flow,
            signals,
            noise: ChaCha8Rng::seed_from_u64(config.seed ^ 0xa9f4_b8e1_3940_122c),
            queue: VecDeque::new(),
            stats: Stats::default(),
            samples: vec![],
            elapsed: 0,
        }
    }

    pub(super) fn decide(&mut self, now: usize) {
        let w = &mut self.w;
        let m = self.model;
        w.clock += 1;
        let r: [u32; 6] = w.rng.gen();
        let u = |i: usize| (r[i] >> 8) as f32 / 16777216.;
        let n = self.config.population;
        let i = 1 + r[0] as usize % if r[1].is_multiple_of(2) { n / 10 } else { n };
        let a = &mut w.a[i];
        if a.order != 0 {
            self.stats.replaced += w.book.cancel(std::mem::take(&mut a.order));
        }
        let last = w.book.last;
        let pos = a.pos;
        if let Some(state) = &mut self.flow {
            state.settle(i, pos);
        }
        let cap = ((40000 + last * pos - a.ledger) / (last / 10).max(1)).clamp(0, 36);
        if pos.abs() > cap {
            // Diagnostic branch only. Over-limit shorts remain barred from taking risk.
            if pos < 0
                && matches!(self.config.acceptance, Some(PulseStudy::CoverDelay { .. }))
                && acceptance::fifth_pause(self.elapsed)
            {
                return;
            }
            let liquidation = match self.config.acceptance {
                Some(PulseStudy::Resilience { resilience }) if resilience.trim => {
                    resilience::margin_order(pos, cap)
                }
                _ => -pos,
            };
            self.stats.forced += liquidation.abs();
            w.submit(
                i,
                liquidation,
                if pos < 0 { i64::MAX } else { 1 },
                false,
                Reason::Margin,
            );
            return;
        }
        let g = if self.config.mixed { (i - 1) % 5 } else { 0 };
        let s = PERIODS[g] as f32;
        if let Some(PulseStudy::Resilience { resilience }) = self.config.acceptance {
            if resilience.harvest(i, a, &w.history, m.unit) {
                let lots = ((pos.abs() + 2) / 3).min(3);
                w.submit(
                    i,
                    -pos.signum() * lots,
                    if pos > 0 { 1 } else { i64::MAX },
                    false,
                    Reason::Profit,
                );
                return;
            }
        }
        if let Some(PulseStudy::Distribution {
            distribution: settings,
        }) = self.config.acceptance
        {
            let gains_active = settings.bank_gains
                && (!settings.gains_from_third || self.elapsed >= WARM + distribution::THIRD_START);
            let reduction = if gains_active && distribution::take_gain(i, a, last, s, m.unit) {
                Some((3, Reason::Profit))
            } else if settings.responsive
                && distribution::reduce_loss(i, a, last, &w.history, s, m.unit)
            {
                Some((4, Reason::Guard))
            } else {
                None
            };
            if let Some((max_lots, reason)) = reduction {
                let lots = ((pos.abs() + 2) / 3).min(max_lots);
                w.submit(
                    i,
                    -pos.signum() * lots,
                    if pos > 0 { 1 } else { i64::MAX },
                    false,
                    reason,
                );
                return;
            }
        }
        let head = (i - 1) % N;
        let f = self.signals.forecast[g];
        let diverse = matches!(
            self.config.allocation,
            Allocation::Diverse | Allocation::Amplified
        );
        let mut x = [0.; 10];
        let phase = quotes::phase(i, self.config.line_phases);
        let (prob, opinion) = if let Some(network) = &m.lines {
            let mut prob = network.action(&self.signals.lines[phase], i);
            if self.config.neutral_line_direction {
                let each = 0.5 * (prob[0] + prob[2]);
                prob = [each, prob[1], each];
            }
            (prob, [0.; 2])
        } else {
            let opinion = if diverse {
                self.signals.opinions[g][panel::member(i)]
            } else {
                [f[m.horizon[head]], f[3]]
            };
            x = a.private(last, w.history.len(), m.unit * s.sqrt(), s);
            x[7] = (self.config.gain * opinion[0]).clamp(-1., 1.);
            x[8] = x[1] * opinion[1].clamp(0.1, 2.);
            (m.policy(head, x), opinion)
        };
        if self.config.capture && self.elapsed >= WARM && self.samples.len() < 32768 {
            self.samples.push(Example { head, x, prob });
        }
        self.stats.decisions += 1;
        let draw = |p: [f32; 3]| {
            if u(2) < p[0] {
                -1i64
            } else if u(2) < p[0] + p[1] {
                0
            } else {
                1
            }
        };
        let sampled = draw(prob);
        if let Some(state) = &mut self.flow {
            if let Some(lots) = state.response(i, a, &w.history, m, prob, u(2), sampled) {
                if lots != 0 {
                    let reason = if a.pnl(w.history.last().unwrap().c) > 0. {
                        Reason::Profit
                    } else {
                        Reason::Guard
                    };
                    w.submit(i, lots, if lots > 0 { i64::MAX } else { 1 }, false, reason);
                }
                return;
            }
        }
        let execution = self.config.execution.account(i);
        let goal_gap = |score| intent::target(i, cap, score) - pos;
        if diverse && !self.config.benchmark && self.elapsed >= WARM {
            // Shadow computation only. Same state, same uniform draw, no extra order.
            let mut common = x;
            common[7] = (self.config.gain * f[0]).clamp(-1., 1.);
            common[8] = x[1] * f[3].clamp(0.1, 2.);
            let other = m.policy(head, common);
            let changed = if execution.has_target() {
                let action = |choice, score| {
                    if choice == 0 {
                        0
                    } else {
                        goal_gap(score).signum()
                    }
                };
                action(draw(other), f[0]) != action(sampled, opinion[0])
            } else {
                draw(other) != sampled
            };
            self.stats.changed_actions += usize::from(changed);
            self.stats.probability_delta +=
                f64::from(((prob[2] - prob[0]) - (other[2] - other[0])).abs());
        }
        if sampled == 0 {
            return;
        }
        let gap = if execution.has_target() {
            self.stats.target_active += 1;
            let gap = goal_gap(opinion[0]);
            self.stats.target_satisfied += i64::from(gap == 0);
            gap
        } else {
            sampled * (cap - sampled * pos)
        };
        let sign = gap.signum();
        if sign == 0 {
            return;
        }
        // Use conditional conviction (given a trade), with idiosyncratic
        // sizing and reservation-price noise. These are execution rules,
        // not an estimate of real traders' unobserved orders.
        let conviction = prob[if sign > 0 { 2 } else { 0 }] / (prob[0] + prob[2]).max(1e-8);
        let clip = 1 + (u(3) * 4. + conviction) as i64;
        let qty = if execution == intent::Mode::LineBudget {
            lines::available_clip(clip, sign, pos)
        } else {
            clip
        }
        .min(gap.abs());
        let qty = if let Some(state) = &mut self.flow {
            state.limit(i, self.elapsed, pos, sign, qty)
        } else {
            qty
        };
        if qty <= 0 {
            return;
        }
        // The quote uses the strategy's price reference and never peeks at the opposite book.
        let (market_pct, distance) = if let Some(style) = self.config.line_quotes {
            let mut chance = self.signals.lines[phase].quote_chance(i);
            if let Some(PulseStudy::Resilience { resilience }) = self.config.acceptance {
                if resilience.responsive_pct > 0 {
                    chance = resilience.urgency(
                        i,
                        sign,
                        self.signals.gaps[(i - 1) % lines::GROUPS],
                        chance,
                    );
                }
            }
            if let Some(fast) = style.liquidity(i, r[1], &self.signals.quote_states, chance) {
                quotes::liquidity_terms(
                    style,
                    fast,
                    self.config.market_pct,
                    m.unit,
                    u(5),
                    u(4) * 100.,
                )
            } else {
                style.terms(i, r[1], self.config.market_pct, m.unit, conviction, u(5))
            }
        } else {
            (
                self.config.market_pct as f32,
                (u(5) * m.unit * (1. - 0.5 * conviction)) as i64,
            )
        };
        let market = u(4) * 100. < market_pct;
        let limit = if execution.has_price() {
            let fair = self.prices[i].fair(i, PERIODS[g], &w.history, opinion[0], m.unit);
            let offset = if market {
                0.5 * m.unit
            } else {
                -u(5) * m.unit * (1. - 0.5 * conviction)
            };
            (fair + sign * offset.round() as i64).max(1)
        } else if market {
            if sign > 0 {
                i64::MAX
            } else {
                1
            }
        } else {
            let live = self.config.quote_at_live_trade
                || matches!(self.config.acceptance, Some(PulseStudy::Resilience { resilience }) if resilience.live(i));
            let anchor = if m.lines.is_some() && !live {
                self.signals.lines[phase].last_close()
            } else {
                last
            };
            let distance = match self.config.acceptance {
                Some(PulseStudy::Resilience { resilience }) if resilience.value_pct > 0 => {
                    resilience.distance(
                        i,
                        sign,
                        self.signals.gaps[(i - 1) % lines::GROUPS],
                        m.unit,
                        distance,
                    )
                }
                _ => distance,
            };
            (anchor - sign * distance).max(1)
        };
        if self.config.line_quotes.is_some() && !market && w.measured.is_some() {
            let offset = sign * (limit - self.signals.lines[phase].last_close());
            self.stats.quote_through += i64::from(offset > 0) * qty;
            let ticks = offset.abs();
            self.stats.quote_distances[match ticks {
                0 => 0,
                1..=2 => 1,
                3..=5 => 2,
                6..=11 => 3,
                _ => 4,
            }] += qty;
        }
        if diverse && (WARM + 10..WARM + 60).contains(&self.elapsed) {
            self.stats.goal_flow[usize::from(self.elapsed >= WARM + 20)][panel::member(i) / 20] +=
                sign * qty;
        }
        let volume = w.bar.v;
        w.submit(i, sign * qty, limit, !market, Reason::Normal);
        let filled = w.bar.v - volume;
        if execution.has_target() {
            if opinion[0] > 0. && sign < 0 && pos > 0 {
                self.stats.bull_long_sold += filled.min(pos);
            } else if opinion[0] < 0. && sign > 0 && pos < 0 {
                self.stats.bear_short_bought += filled.min(-pos);
            }
        }
        if market {
            self.stats.market += qty;
            self.stats.market_filled += filled;
        } else {
            self.stats.limit += qty;
            self.stats.limit_crossed += filled;
            if filled < qty {
                self.stats.posted += qty - filled;
                self.queue
                    .push_back((now + self.config.life_seconds * 1000, w.seq));
            }
        }
    }
    pub(super) fn expire(&mut self, now: usize) {
        while self.queue.front().is_some_and(|&(at, _)| at <= now) {
            let (_, id) = self.queue.pop_front().unwrap();
            self.stats.expired += self.w.book.cancel(id);
        }
    }
    fn step(&mut self, whale: i64) -> [i64; 13] {
        self.step_with(whale, None)
    }
    fn step_with(&mut self, whale: i64, instruction: Option<strategies::Instruction>) -> [i64; 13] {
        let trader_before = self.w.trader_volume - self.w.trader_passive;
        let t = self.elapsed;
        let n = self.config.population;
        let rate = self.activity.adjusted_rate(
            &self.w.history,
            if self.config.fixed {
                Mode::Fixed
            } else {
                Mode::Calibrated
            },
            self.noise.gen::<u8>() as usize,
            0.5,
            self.config.shift,
        ) * n
            / N;
        self.w.rng.set_word_pos((t * RATE * 4 * 6 * n / N) as u128);
        self.prepare_signals();
        self.w.bar = Bar::new(self.w.book.last);
        let start = self.w.a[0].pos;
        let mut next_phase = 1;
        if matches!(
            self.config.line_quotes,
            Some(quotes::Style::LiquidityCommon | quotes::Style::LiquidityGroups)
        ) {
            quotes::refresh(&mut self.signals.quote_states, self.config.seed, t);
        }
        self.stats.last_mid_twice = None;
        let groups = self.flow.as_ref().map_or(0, |s| s.groups());
        for slice in 0..30 {
            let begin = slice * rate / 30;
            let span = (slice + 1) * rate / 30 - begin;
            let mut group = 0;
            let mut next = if groups > 1 {
                begin + span / (2 * groups)
            } else {
                usize::MAX
            };
            for j in slice * rate / 30..(slice + 1) * rate / 30 {
                if next_phase < self.config.line_phases
                    && j * self.config.line_phases >= next_phase * rate
                {
                    // Sample only prints from strictly earlier opportunities. Each cohort
                    // gets one new completed minute per minute; never an intra-bar signal.
                    if t > 0 {
                        self.signals.line_close(
                            next_phase,
                            self.w.book.last,
                            self.model.lines.as_ref().unwrap(),
                            self.config,
                        );
                    }
                    next_phase += 1;
                }
                let now = t * 60000 + j * 60000 / rate;
                self.expire(now);
                if j == 0 {
                    if let Some(action) = instruction {
                        action.execute(&mut self.w);
                    }
                }
                if self.w.grid_expiry != 0 && self.w.grid_expiry == self.w.clock {
                    strategies::cancel_grid(&mut self.w);
                }
                if whale != 0 && j == slice * rate / 30 {
                    if self.config.acceptance.is_some() {
                        let due = start + whale * (slice + 1) as i64 / 30 - self.w.a[0].pos;
                        if due != 0 {
                            self.w.submit(
                                0,
                                due,
                                if due > 0 { i64::MAX } else { 1 },
                                false,
                                Reason::Normal,
                            );
                        }
                    } else {
                        study::Order::sweep(whale).execute(&mut self.w, start, slice);
                    }
                }
                self.decide(now);
                if j == next {
                    self.flow
                        .as_mut()
                        .unwrap()
                        .quote(&mut self.w, self.model, group);
                    group += 1;
                    next = begin + (2 * group + 1) * span / (2 * groups);
                }
            }
            if groups == 1 {
                self.flow
                    .as_mut()
                    .unwrap()
                    .quote(&mut self.w, self.model, 0);
            }
            // Read-only telemetry after decisions. This data never enters a model.
            let best_ask = self.w.book.price_levels(Sell).next();
            if let Some(episode) = self.w.measured.as_mut().and_then(|f| f.episode.as_mut()) {
                if let Some((_, qty, _)) = best_ask {
                    episode.ask_samples += 1;
                    episode.ask_lots += qty;
                }
            }
            if let (Some((bid, bq, _)), Some((ask, aq, _))) =
                (self.w.book.price_levels(Buy).next_back(), best_ask)
            {
                assert!(ask > bid);
                if slice == 29 && self.config.line_quotes.is_some() {
                    self.stats.last_mid_twice = Some(ask + bid);
                }
                if let Some(flow) = &mut self.w.measured {
                    flow.quotes.push([bq, aq, ask - bid]);
                }
                self.w.bar.quotes += 1;
                self.w.bar.spread += ask - bid;
                self.w.bar.depth[0] += bq;
                self.w.bar.depth[1] += aq;
            }
        }
        let w = &mut self.w;
        let mut b = std::mem::take(&mut w.bar);
        let row = [
            b.o,
            b.h,
            b.l,
            b.c,
            b.v,
            b.quotes,
            b.spread,
            b.depth[0] + b.depth[1],
            rate as i64,
            b.whale,
            b.open[0],
            b.open[1],
            b.forced[0] + b.forced[1],
        ];
        assert_eq!(
            b.v,
            b.whale.abs()
                + b.open.iter().sum::<i64>()
                + b.close.iter().sum::<i64>()
                + (w.trader_volume - w.trader_passive - trader_before)
        );
        // Actual volume remains in the output. Normalize only model history.
        b.v = (b.v * N as i64 + n as i64 / 2) / n as i64;
        w.history.push(b);
        w.book.tape.clear();
        self.elapsed += 1;
        row
    }
}

fn simulate(m: &Model, activity: &Activity, job: Job5, prefix: &[Bar]) -> serde_json::Value {
    let mut sim = Simulation::new(m, activity, job, prefix);
    for _ in 0..WARM {
        sim.step(0);
    }
    sim.w.audit();
    if let Some(plan) = job.acceptance {
        let mut result = acceptance::suite(&sim, plan);
        if matches!(
            plan,
            PulseStudy::LineWaves { .. } | PulseStudy::Resilience { .. }
        ) {
            let warm = &sim.w.history[sim.w.history.len() - WARM..];
            result["warm"] = json!({
                "close": ([1,60,480,1440,WARM].map(|t| warm[t-1].c)),
                "min":warm.iter().map(|b| b.l).min(),
                "max":warm.iter().map(|b| b.h).max(),
                "floor_minutes":warm.iter().filter(|b| b.l==1).count()
            });
        }
        return result;
    }
    sim.stats = Stats::default();
    let initial = sim.w.clock;
    let mut rows = Vec::new();
    let mut volume = 0;
    let mut checkpoints = vec![];
    let timer = Instant::now();
    for t in 0..job.minutes {
        // Keep trying to flatten any residual inventory after minute 70.
        let whale = if (10..20).contains(&t) {
            job.whale * ((t - 9) as i64) / 10 - job.whale * ((t - 10) as i64) / 10
        } else if (60..).contains(&t) && job.whale != 0 {
            let p = sim.w.a[0].pos;
            -p.signum() * p.abs().min((job.whale.abs() + 9) / 10)
        } else {
            0
        };
        let b = sim.step(whale);
        volume += b[4];
        if !job.benchmark {
            rows.push(b);
        }
        if matches!(t + 1, 345 | 1035 | 6900 | 82800) {
            checkpoints.push(timer.elapsed().as_secs_f64());
        }
    }
    let elapsed = timer.elapsed().as_secs_f64();
    sim.w.audit();
    let mut timings = vec![];
    if job.capture {
        for _ in 0..3 {
            let timer = Instant::now();
            for _ in 0..128 {
                for e in &sim.samples {
                    black_box(m.policy(black_box(e.head), black_box(e.x)));
                }
            }
            timings.push(timer.elapsed().as_secs_f64());
        }
    }
    let a = &sim.w.a[0];
    json!({"job":job,"volume":volume,"seconds":elapsed,"checkpoints":checkpoints,"opportunities":sim.w.clock-initial,
        "summary":sim.stats,"last":sim.w.book.last,"whale_position":a.pos,"whale_pnl":sim.w.book.last*a.pos-a.ledger,
        "bars":rows,"trace":sim.samples,"policy_seconds_128":timings})
}
pub fn run(
    root: &Path,
    code: &str,
    activity: &Path,
    panel: Option<&Path>,
    two_lines: Option<&Path>,
) -> Result<()> {
    let mut m = Model::load(root, code)?;
    if let Some(path) = panel {
        m.panel = Some(Panel::load(path, code, m.unit)?);
    }
    if let Some(path) = two_lines {
        m.lines = Some(lines::Network::load(path, code)?);
    }
    let activity = Activity::load(activity, code)?;
    let mut history = vec![];
    for line in io::stdin().lock().lines() {
        let j: Job5 = serde_json::from_str(&line?)?;
        j.validate()?;
        if j.flow().is_some() && m.flow.is_none() {
            let path = two_lines.ok_or_else(|| anyhow::anyhow!("missing two-line directory"))?;
            m.flow = Some(flow::Weights::load(
                &path.with_file_name("retail-flow"),
                code,
                m.unit,
            )?);
        }
        if m.lines.is_some() {
            ensure!(
                j.fixed
                    && !j.mixed
                    && !(j.line_quotes.is_some() && j.quote_at_live_trade)
                    && (1..=30).contains(&j.line_phases)
                    && (j.line_phases == 1 || (j.line_quotes.is_some() && 30%j.line_phases==0))
                    && j.line_prefix <= 4
                    && j.allocation == Allocation::Legacy
                    && matches!(
                        j.execution,
                        intent::Mode::Original | intent::Mode::LineBudget
                    )
                    && !j.capture
                    && matches!(j.acceptance, None | Some(PulseStudy::LineWaves { .. } | PulseStudy::Resilience { .. })),
                "two-lines requires fixed opportunities, mixed=false, a valid training prefix and compatible execution"
            );
        } else {
            ensure!(
                j.line_prefix == 0
                    && !matches!(j.acceptance, Some(PulseStudy::Resilience { resilience }) if resilience.live_pct > 0)
                    && j.line_phases == 1
                    && j.line_quotes.is_none()
                    && !j.mirror_line_prefix
                    && !j.neutral_line_direction
                    && !j.quote_at_live_trade
                    && j.execution != intent::Mode::LineBudget,
                "line options require two-lines"
            );
        }
        ensure!(
            j.allocation == Allocation::Legacy || m.panel.is_some(),
            "missing v6 models"
        );
        if j.mixed && history.is_empty() {
            let config = Job5 {
                fixed: true,
                shift: 0.,
                gain: 0.25,
                population: N,
                seed: 90100,
                mixed: false,
                market_pct: 25,
                life_seconds: 16,
                minutes: 3600,
                capture: false,
                allocation: Allocation::Legacy,
                execution: intent::Mode::Original,
                mirror_line_prefix: false,
                neutral_line_direction: false,
                quote_at_live_trade: false,
                line_quotes: None,
                line_phases: 1,
                line_prefix: 0,
                acceptance: None,
                benchmark: false,
                whale: 0,
            };
            // Seed indicators with independent blocks. Carry price differences
            // across joins, never exhausted portfolios or stale resting orders.
            history.reserve(PREFIX + 1);
            history.push(Bar::new(START));
            for block in 0..PREFIX / config.minutes {
                let cfg = Job5 {
                    seed: config.seed + block as u64,
                    ..config
                };
                let mut base = Simulation::new(&m, &activity, cfg, &[]);
                for _ in 0..cfg.minutes {
                    base.step(0);
                }
                base.w.audit();
                let offset = history.last().unwrap().c - START;
                for mut b in base.w.history.into_iter().skip(1) {
                    ensure!(b.l > 1, "prehistory hit the floor");
                    b.o += offset;
                    b.h += offset;
                    b.l += offset;
                    b.c += offset;
                    history.push(b);
                }
            }
            let offset = START - history[PREFIX].c;
            eprintln!(
                "{} mixed prehistory relative to launch, min/max {}/{}",
                code,
                history.iter().map(|b| b.l).min().unwrap() + offset,
                history.iter().map(|b| b.h).max().unwrap() + offset
            );
        }
        println!(
            "{}",
            simulate(&m, &activity, j, if j.mixed { &history } else { &[] })
        );
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    fn models() -> (Model, Activity, Job5) {
        let dir = Path::new(concat!(env!("CARGO_MANIFEST_DIR"), "/../../models"));
        let job: Job5 = serde_json::from_value(json!({
            "seed": 18,"population":4000,"mixed":false,"minutes":100,
            "life_seconds":16,"market_pct":25,"capture":true
        }))
        .unwrap();
        (
            Model::load(&dir.join("retail-v5"), "v").unwrap(),
            Activity::load(&dir.join("retail-v3"), "v").unwrap(),
            job,
        )
    }

    #[test]
    fn two_line_flow_forks_replay_and_keep_retail_lotteries() {
        let (mut m, activity, mut job) = models();
        let dir = Path::new(concat!(env!("CARGO_MANIFEST_DIR"), "/../../models"));
        m.lines = Some(lines::Network::load(&dir.join("retail-lines"), "v").unwrap());
        m.flow = Some(flow::Weights::load(&dir.join("retail-flow"), "v", m.unit).unwrap());
        job.capture = false;
        job.minutes = 480;
        job.fixed = true;
        job.line_quotes = Some(quotes::Style::ChartProtected);
        let plan = |opts| {
            Some(
                serde_json::from_value(json!({"resilience":{
                    "doses":[5000,10000],"flow":opts
                }}))
                .unwrap(),
            )
        };
        job.acceptance =
            Some(serde_json::from_value(json!({"resilience":{"doses":[5000,10000]}})).unwrap());
        let mut old = Simulation::new(&m, &activity, job, &[]);
        job.acceptance = plan(json!({}));
        let mut neutral = Simulation::new(&m, &activity, job, &[]);
        job.acceptance =
            plan(json!({"makers_per_4000":6,"stagger":true,"budget_pct":100,"exit":"fitted"}));
        job.validate().unwrap();
        let mut study = Simulation::new(&m, &activity, job, &[]);
        assert_eq!(study.w.population, job.population + 6);
        for _ in 0..12 {
            assert_eq!(old.step(0), neutral.step(0));
            study.step(0);
            assert_eq!(old.w.clock, study.w.clock);
            assert_eq!(old.w.rng.get_word_pos(), study.w.rng.get_word_pos());
        }
        let mut child = study.fork();
        for _ in 0..10 {
            assert_eq!(study.step(50), child.step(50));
        }
        assert!(study.w.a[job.population + 1..]
            .iter()
            .all(|a| a.pos.abs() <= 3));
        assert!(study.w.a[job.population + 1..]
            .iter()
            .any(|a| a.ledger != 0));
        child.w.audit();
        study.w.audit();
    }

    #[test]
    fn python_macd_windows_and_private_quote_isolation() {
        let mut h = vec![];
        let mut indicators = Signals::new();
        let mut values = [[0.; 3]; 3];
        let mut o = START;
        for i in 0..3507i64 {
            let c = START + i % 97 - 3 * (i % 13) + i / 80;
            h.push(Bar {
                o,
                h: c.max(o) + i % 4,
                l: c.min(o) - i % 5,
                c,
                v: 23 + i % 31,
                ..Default::default()
            });
            o = c;
            values = indicators.push(0, i as usize, c);
        }
        // Independent NumPy macd_data.features fixture: three trailing periods.
        let expected = [
            -0.5, 1., 0.25, -0.5, -0.5, -0.44895, -0.28924, 10., -1.225, -2.64865, -3.52375,
            -2.59976, -1.84798, -4.9375, -10., 5.25, -1.11803, 1.34164, 0.11180, 3.24230, -10.,
            -0.22525, -0.64127, 10., -0.12857, 0.50587, 0.09108, 0.37326, -0.56435, -0.80498, -10.,
            2.34787, -3.60584, 4.70129, 0.95851, 0.82158, 2.64733, 0.00828, -0.56782, 6.31914,
            -0.17801, 0.07242, 0.24978, 0.27221, -0.04486, 0.20311, -4.97515, 1.41495,
        ];
        let x = inputs(&h, 4., 1, values);
        for (a, b) in x.into_iter().zip(expected) {
            assert!((a - b).abs() < 0.0005, "{a} {b}");
        }
        for b in &mut h {
            b.quotes = 23;
            b.spread = 734;
            b.depth = [499, 8];
            b.open = [0, 400];
        }
        assert_eq!(x, inputs(&h, 4., 1, values));
    }

    #[test]
    fn amplified_preserves_panel_average_and_shadow_does_not_trade() {
        let (mut model, activity, mut job) = models();
        let path = Path::new(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../../models/retail-v6"
        ));
        model.panel = Some(Panel::load(path, "v", model.unit).unwrap());
        job.allocation = Allocation::Diverse;
        job.capture = false;
        let mut normal = Simulation::new(&model, &activity, job, &[]);
        job.allocation = Allocation::Amplified;
        let mut stress = Simulation::new(&model, &activity, job, &[]);
        job.benchmark = true;
        let mut plain = Simulation::new(&model, &activity, job, &[]);
        for sim in [&mut normal, &mut stress, &mut plain] {
            sim.elapsed = WARM;
            sim.w.history.push(Bar::new(START + 6));
        }
        normal.step(0);
        assert_eq!(stress.step(0), plain.step(0));
        let original = normal.signals.opinions[0];
        let amplified = stress.signals.opinions[0];
        let avg = |a: &Opinions| a.iter().map(|v| v[0]).sum::<f32>() / panel::COUNT as f32;
        assert!((avg(&original) - avg(&amplified)).abs() < 1e-6);
        for (a, b) in original.iter().zip(amplified) {
            assert_eq!(a[1], b[1]);
            assert!((b[0] - avg(&original) - 4. * (a[0] - avg(&original))).abs() < 1e-6);
        }
        for _ in 0..30 {
            assert_eq!(stress.step(0), plain.step(0));
        }
        assert!(stress.stats.changed_actions > 0);
        assert_eq!(plain.stats.changed_actions, 0);
        stress.w.audit();
        plain.w.audit();
    }

    #[test]
    fn identical_decision_with_different_books() {
        let (model, activity, job) = models();
        let mut a = Simulation::new(&model, &activity, job, &[]);
        let mut b = Simulation::new(&model, &activity, job, &[]);
        a.elapsed = WARM;
        b.elapsed = WARM;
        b.w.submit(4000, -5, START + 1, true, Reason::Normal);
        b.w.submit(3999, 3, START - 20, true, Reason::Normal);
        a.decide(0);
        b.decide(0);
        assert_eq!(a.samples.len(), 1);
        assert_eq!(a.samples[0].x, b.samples[0].x);
        assert_eq!(a.samples[0].prob, b.samples[0].prob);
        assert_eq!(
            (a.stats.limit, a.stats.market),
            (b.stats.limit, b.stats.market)
        );
        a.w.audit();
        b.w.audit();
    }

    #[test]
    fn two_lines_quote_from_closed_history_even_when_last_trade_differs() {
        let (mut model, activity, mut job) = models();
        let dir = Path::new(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../../models/retail-lines"
        ));
        model.lines = Some(lines::Network::load(dir, "v").unwrap());
        job.capture = false;
        job.fixed = true;
        job.market_pct = 0;
        let mut a = Simulation::new(&model, &activity, job, &[]);
        let mut b = Simulation::new(&model, &activity, job, &[]);
        a.signals.update(&model, &a.w.history, job);
        b.signals.update(&model, &b.w.history, job);
        b.w.book.last = START + 100;
        for t in 0..15 {
            a.decide(t);
            b.decide(t);
        }
        let orders = |s: &Simulation| {
            let mut rows: Vec<_> =
                s.w.book
                    .resting_orders()
                    .map(|o| (o.id, o.account, o.price, o.qty))
                    .collect();
            rows.sort_unstable();
            rows
        };
        assert!(!orders(&a).is_empty());
        assert_eq!(orders(&a), orders(&b));
    }

    #[test]
    fn staggered_charts_use_only_completed_closes_and_keep_decision_count() {
        let (mut model, activity, mut job) = models();
        let dir = Path::new(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../../models/retail-lines"
        ));
        model.lines = Some(lines::Network::load(dir, "v").unwrap());
        job.fixed = true;
        job.capture = false;
        job.line_quotes = Some(quotes::Style::Baseline);
        job.line_phases = 6;
        job.market_pct = 100;
        let mut sim = Simulation::new(&model, &activity, job, &[]);
        sim.step(0);
        for (old, price) in [(START, START + 17), (START + 17, START + 31)] {
            // No other resting orders. The first buy in this minute hits this offer.
            sim.w.submit(0, -1, price, true, Reason::Normal);
            let before = sim.w.clock;
            let b = sim.step(0);
            assert_eq!(sim.w.clock - before, RATE);
            assert_eq!(b[3], price);
            assert_eq!(sim.signals.lines[0].last_close(), old);
            assert!(sim.signals.lines[1..]
                .iter()
                .all(|s| s.last_close() == price));
        }
        sim.w.audit();
    }

    #[test]
    fn expiry_at_time_boundary_and_market_remainder() {
        let (model, activity, job) = models();
        let mut s = Simulation::new(&model, &activity, job, &[]);
        s.w.bar = Bar::new(START);
        s.w.submit(1, -2, START + 1, true, Reason::Normal);
        s.queue.push_back((16000, s.w.seq));
        s.w.submit(2, -3, START + 1, true, Reason::Normal);
        s.queue.push_back((17000, s.w.seq));
        s.expire(15999);
        s.w.submit(3, 1, i64::MAX, false, Reason::Normal);
        assert_eq!(s.w.a[1].pos, -1);
        s.expire(16000);
        assert_eq!(s.stats.expired, 1);
        s.w.submit(4, -2, START + 3, true, Reason::Normal);
        s.w.submit(5, 7, i64::MAX, false, Reason::Normal);
        assert_eq!(
            (s.w.a[5].pos, s.w.a[5].order, s.w.book.last),
            (5, 0, START + 3)
        );
        assert_eq!(s.w.book.resting_orders().count(), 0);
        s.expire(17000);
        assert_eq!(s.stats.expired, 1);
        s.w.audit();
    }
}
