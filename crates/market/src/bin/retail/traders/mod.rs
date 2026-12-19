//! Ordinary traders and market makers shared by the Tier 0 clock and older experiments.
//! Only the separate maker cohort observes the inside market.
use super::*;
use panel::{Allocation, Opinions, Panel};
use serde_json::json;
use std::{collections::VecDeque, fs};
use study::{Activity, Mode};

mod acceptance;
mod decision;
mod distribution;
mod experiments;
mod flow;
mod intent;
mod lines;
mod quotes;
mod resilience;
#[cfg(test)]
mod tests;

pub(super) use experiments::run;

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
}
