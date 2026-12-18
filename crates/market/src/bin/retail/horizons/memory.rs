//! Streaming counterpart of memory_features.py. Only a native close advances the clock.
use super::*;
use network::{draw, Layer};
#[path = "outlook.rs"]
mod outlook;

const WARM: usize = 156;
const K: usize = 15;
const D: usize = 40;
type Input = [f32; D];
type Scores = [f32; K];

#[derive(Clone, Copy, Serialize, Deserialize, PartialEq, Debug)]
#[serde(rename_all = "lowercase")]
pub(in super::super) enum Policy {
    Local,
    History,
    Macd,
    Timing,
    Limits,
    Execution,
    Pressure,
    Indicator,
    Joint,
    Cascade,
    Ladder,
    #[serde(rename = "ladder_near")]
    LadderNear,
    Retrieval,
    #[serde(rename = "retrieval_random")]
    RetrievalRandom,
}
impl Policy {
    pub(in super::super) fn retrieval(self) -> bool {
        matches!(self, Self::Retrieval | Self::RetrievalRandom)
    }
    pub(in super::super) fn ladder(self) -> bool {
        self.retrieval() || matches!(self, Self::Ladder | Self::LadderNear)
    }
    fn index(self) -> usize {
        match self {
            Self::Local => 0,
            Self::History => 1,
            _ => 2,
        }
    }
    fn timing(self) -> bool {
        matches!(self, Self::Timing | Self::Execution)
    }
    fn limits(self) -> bool {
        matches!(self, Self::Limits | Self::Execution)
    }
}

#[derive(Clone, Default)]
pub(super) struct Context {
    points: VecDeque<(i64, f64, f64)>, // close, DIF, cumulative absolute change
    fast: f64,
    slow: f64,
    dea: f64,
    count: usize,
    side: i64,
    age: usize,
    peak: Option<(i64, f64)>,
    run: i64,
    since: usize,
}

impl Context {
    pub(super) fn block_lines(&self) -> [f32; 3] {
        let dif = self.fast - self.slow;
        [dif as f32, self.dea as f32, (2. * (dif - self.dea)) as f32]
    }
    pub(super) fn push(&mut self, px: i64) {
        let price = px as f64;
        if self.count == 0 {
            self.fast = price;
            self.slow = price;
        }
        self.count += 1;
        self.fast += (price - self.fast) * 2. / 25.;
        self.slow += (price - self.slow) * 2. / 53.;
        let dif = self.fast - self.slow;
        self.dea += (dif - self.dea) * 2. / 10.;
        let path = self
            .points
            .back()
            .map_or(0., |&(p, _, z)| z + (px - p).abs() as f64);
        if self.points.len() == 121 {
            self.points.pop_front();
        }
        self.points.push_back((px, dif, path));
        let side = i64::from(dif > 0.) - i64::from(dif < 0.);
        if side == 0 || side != self.side {
            self.peak = None;
            self.run = 0;
            self.age = 0;
            self.since = 0;
            self.side = side;
        }
        if side == 0 {
            return;
        }
        self.age += 1;
        self.since += usize::from(self.run != 0);
        if self.age < 5 {
            return;
        }
        let p = self.points.len() - 3;
        let high = side * self.points[p].0;
        if high >= side * self.points[p - 2].0
            && high >= side * self.points[p - 1].0
            && high > side * self.points[p + 1].0
            && high > side * self.points[p + 2].0
            && self.peak.is_none_or(|(v, _)| high > v)
        {
            let strength = side as f64 * self.points[p].1;
            if let Some((_, past)) = self.peak {
                self.run = if strength < past { self.run + 1 } else { 0 };
                self.since = 0;
            }
            self.peak = Some((high, strength));
        }
    }
    pub(super) fn block(&self) -> [f32; 16] {
        let mut out = [0.; 16];
        let (price, dif, path) = *self.points.back().unwrap();
        for (i, lag) in [6, 24, 52, 120].into_iter().enumerate() {
            let (prev, _, sum) = self.points[self.points.len() - 1 - lag];
            out[2 * i] = (price - prev) as f32;
            out[2 * i + 1] = (path - sum).ln_1p() as f32;
        }
        let hist = 2. * (dif - self.dea);
        out[8..].copy_from_slice(
            &[
                dif,
                (self.age as f64).ln_1p(),
                self.dea,
                hist.abs(),
                hist,
                dif.abs(),
                (self.side * self.run) as f64,
                (self.since as f64).ln_1p(),
            ]
            .map(|v| v as f32),
        );
        out
    }
}

#[derive(Deserialize)]
struct Network {
    input: Layer,
    output: Layer,
}
impl Network {
    fn valid(&self, width: usize, out: usize) -> bool {
        self.input.valid(width, 16) && self.output.valid(16, out)
    }
    fn apply<const N: usize, const M: usize>(&self, x: &[f32; N]) -> [f32; M] {
        let hidden: [f32; 16] = self.input.apply(x);
        self.output.apply(&hidden.map(f32::tanh))
    }
}

#[derive(Deserialize)]
struct Execution {
    #[serde(flatten)]
    net: Network,
    scale: [f32; 20],
}
#[derive(Deserialize)]
struct Check {
    x: Vec<f32>,
    k: usize,
    logits: [Scores; 3],
    adjustment: [f32; 20],
}
#[derive(Deserialize)]
struct Head {
    seconds: usize,
    history: usize,
    bias: Scores,
    center: Vec<f32>,
    scale: Vec<f32>,
    nets: [Network; 3],
    execution: Execution,
    checks: [Check; 2],
    plans: [Vec<[i64; 24]>; K],
}
#[derive(Deserialize)]
pub(in super::super) struct Learned {
    version: u32,
    code: String,
    warm: usize,
    heads: [Head; 4],
    #[serde(skip)]
    outlook: Option<Box<outlook::Bundle>>,
}

fn reverse(k: usize) -> usize {
    k / 5 * 5 + 4 - k % 5
}

impl Head {
    fn normalize(&self, x: &Input, index: usize) -> [Input; 2] {
        [1., -1.].map(|sign| {
            std::array::from_fn(|j| {
                if j >= [24, 32, 40][index] {
                    return 0.;
                }
                let v = if j % 2 == 0 { x[j] * sign } else { x[j] };
                ((v - self.center[j]) / self.scale[j]).clamp(-5., 5.)
            })
        })
    }
    fn logits(&self, x: &[Input; 2], index: usize) -> Scores {
        let [a, b] = x.each_ref().map(|v| self.nets[index].apply::<D, K>(v));
        std::array::from_fn(|k| self.bias[k] + (a[k] + b[reverse(k)]) * 0.5)
    }
    fn adjustment(&self, x: &[Input; 2], k: usize) -> [f32; 20] {
        let [a, b] = [0, 1].map(|i| {
            let mut v = [0.; D + K];
            v[..D].copy_from_slice(&x[i]);
            v[D + if i == 0 { k } else { reverse(k) }] = 1.;
            self.execution.net.apply::<{ D + K }, 20>(&v)
        });
        std::array::from_fn(|j| ((a[j] + b[j ^ 1]) * 0.5).clamp(-2., 2.) * self.execution.scale[j])
    }
    fn check(&self, i: usize) -> Result<()> {
        ensure!(
            self.seconds == LENGTH[i] / 2
                && self.history == [6, 5, 3, 1][i]
                && self.center.len() == D
                && self.scale.len() == D
                && self.center.iter().chain(&self.bias).all(|v| v.is_finite())
                && self
                    .scale
                    .iter()
                    .chain(&self.execution.scale)
                    .all(|v| v.is_finite() && *v > 0. && *v < 1e7)
                && self.nets.iter().all(|n| n.valid(D, K))
                && self.execution.net.valid(D + K, 20),
            "invalid history model {i}"
        );
        plan_model::validate_library(&self.plans, LENGTH[i])?;
        for c in &self.checks {
            let x: &Input = c.x.as_slice().try_into()?;
            ensure!(c.k < K, "invalid class");
            for (idx, expected) in c.logits.iter().enumerate() {
                let normalized = self.normalize(x, idx);
                let logits = self.logits(&normalized, idx);
                ensure!(
                    logits
                        .iter()
                        .zip(expected)
                        .all(|(a, b)| (a - b).abs() < 1e-4),
                    "history logits mismatch"
                );
                if idx == 2 {
                    ensure!(
                        self.adjustment(&normalized, c.k)
                            .iter()
                            .zip(c.adjustment)
                            .all(|(a, b)| (a - b).abs() < 1e-4 * (1. + b.abs())),
                        "execution mismatch"
                    );
                }
            }
        }
        Ok(())
    }
}

// Reweight quarters, never the budget. Rounding cumulative totals also handles
// one-lot plans. Sampled limits remain relative to the decision-time price.
fn adjust(raw: &mut [i64; 24], delta: [f32; 20], policy: Policy) {
    for j in 0..4 {
        if policy.timing() {
            let total: i64 = (0..4).map(|q| raw[q * 4 + j]).sum();
            if total > 0 {
                let weights: [f64; 4] = std::array::from_fn(|q| {
                    let r = q * 4 + j;
                    (raw[r] as f64 / total as f64 + delta[r] as f64).max(0.)
                });
                let sum: f64 = weights.iter().sum();
                if sum > 0. {
                    let mut acc = 0.;
                    let mut used = 0;
                    for (q, w) in weights.into_iter().enumerate() {
                        acc += w;
                        let due = if q == 3 {
                            total
                        } else {
                            (acc / sum * total as f64).round() as i64
                        };
                        raw[q * 4 + j] = due - used;
                        used = due;
                    }
                }
            }
        }
        if policy.limits() {
            raw[16 + j] += delta[16 + j].round() as i64;
            if j < 2 {
                raw[16 + j] = raw[16 + j].max(1);
            }
        }
    }
}

impl Learned {
    pub(in super::super) fn prepare_policy(&mut self, root: &Path, policy: Policy) -> Result<()> {
        if !self.supports(policy) {
            self.outlook = Some(outlook::Bundle::load(&root.join("retail-outlook"), self)?);
        }
        Ok(())
    }
    pub(super) fn supports(&self, policy: Policy) -> bool {
        !policy.forecast() || self.outlook.is_some()
    }
    pub(in super::super) fn load(dir: &Path, code: &str) -> Result<Self> {
        let m: Self = serde_json::from_slice(&fs::read(dir.join(format!("{code}.json")))?)?;
        ensure!(
            m.version == 2 && m.code == code && m.warm == WARM,
            "wrong history model"
        );
        for (i, h) in m.heads.iter().enumerate() {
            h.check(i)?;
        }
        Ok(m)
    }
    pub(super) fn sample(
        &self,
        i: usize,
        bars: &VecDeque<[f32; 4]>,
        ctx: &Context,
        policy: Policy,
        draws: [f32; 2],
    ) -> Choice {
        let h = &self.heads[i];
        let mut x = [0.; D];
        for (dst, b) in x
            .as_chunks_mut::<4>()
            .0
            .iter_mut()
            .zip(bars.iter().skip(bars.len().saturating_sub(h.history)))
        {
            dst.copy_from_slice(b);
        }
        let warm = ctx.count >= WARM;
        if warm {
            x[24..].copy_from_slice(&ctx.block());
        }
        // Identical short model until this clock, independently, has 156 closes.
        let index = if warm { policy.index() } else { 0 };
        let inputs = h.normalize(&x, index);
        let (scores, trend) = if warm && policy.forecast() {
            self.outlook.as_ref().unwrap().clocks[i].predict(&inputs, h.bias, policy)
        } else if bars.len() >= h.history {
            (h.logits(&inputs, index), None)
        } else {
            (h.bias, None)
        };
        let k = draw(&scores, draws[0]);
        let pool = &h.plans[k];
        let j = ((pool.len() as f32 * draws[1]) as usize).min(pool.len() - 1);
        let mut raw = pool[j];
        if warm && (policy.timing() || policy.limits()) {
            adjust(&mut raw, h.adjustment(&inputs, k), policy);
        }
        Choice {
            raw,
            signal: [x[32], x[34], x[38], k as f32],
            trend: trend.map(|p| p.map(|v| (10000. * v).round() as u16)),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn delayed_extrema_and_ema_match_training_in_both_directions() {
        // Same hand-defined staircase as test_memory.py. The latest high is
        // unconfirmed until the second lower close. No future candle is read.
        for s in [1, -1] {
            let mut ctx = Context::default();
            for _ in 0..WARM {
                ctx.push(10000);
            }
            for i in 1..=40 {
                ctx.push(10000 + s * 4 * i);
            }
            for i in 1..=10 {
                for dip in [9, 16, 18, 14, 7, 4, 0] {
                    ctx.push(10000 + s * (160 + 2 * i - dip));
                }
            }
            ctx.push(10000 + s * 165);
            assert_eq!(ctx.run, 9);
            ctx.push(10000 + s * 163);
            let expected = [
                1., 3.583519, -7., 4.820282, 1., 5.560682, 163., 6.249975, 7.63294, 4.727388,
                8.609607, 1.953334, -1.953334, 7.63294, 10., 0.,
            ];
            for (i, (x, y)) in ctx.block().into_iter().zip(expected).enumerate() {
                let sign = if i % 2 == 0 { s as f32 } else { 1. };
                assert!((x - sign * y).abs() < 1e-5, "feature {i}");
            }
            for _ in 0..80 {
                ctx.push(10000 - s * 500);
            }
            assert_eq!(ctx.run, 0);
            assert_eq!(ctx.side, -s);
        }
    }

    #[test]
    fn execution_keeps_each_budget_including_empty_and_one_lot_sides() {
        let mut raw = [0; 24];
        raw[0] = 3;
        raw[4] = 11;
        raw[6] = 1;
        raw[15] = 8;
        raw[16..20].copy_from_slice(&[2, 4, 0, -1]);
        let mut drift = [0.; 20];
        drift[0] = -0.5;
        drift[2] = 1.;
        drift[6] = -1.;
        drift[8] = 0.75;
        drift[16..].copy_from_slice(&[-5., 1.1, 1.7, -0.8]);
        for mode in [Policy::Timing, Policy::Limits, Policy::Execution] {
            let mut actual = raw;
            adjust(&mut actual, drift, mode);
            assert_eq!(actual[..16] == raw[..16], !mode.timing());
            assert_eq!(actual[16..20] == [1, 5, 2, -2], mode.limits());
            assert!(actual[..16].iter().all(|&k| k >= 0));
            for j in 0..4 {
                let count = |p: &[i64]| p[j..16].iter().step_by(4).sum::<i64>();
                assert_eq!(count(&actual), count(&raw));
            }
        }
    }

    #[test]
    fn histories_are_masked_before_inference_and_each_clock_has_its_own_warmup() -> Result<()> {
        let m = Learned::load(
            &Path::new(env!("CARGO_MANIFEST_DIR")).join("../../models/retail-memory"),
            "p",
        )?;
        let h = &m.heads[3];
        let mut x = [0.; 40];
        let local = h.normalize(&x, 0);
        let history = h.normalize(&x, 1);
        let signal = h.normalize(&x, 2);
        x[32..].fill(1.);
        assert_eq!(h.normalize(&x, 1), history);
        assert_ne!(h.normalize(&x, 2), signal);
        x[24..].fill(2.);
        assert_eq!(h.normalize(&x, 0), local);
        let mut ctx = Context::default();
        for n in 1..WARM {
            ctx.push(10000 + n as i64);
        }
        let bars = VecDeque::from([[1., 1., 0., 1.]; 6]);
        let sample = |ctx: &Context, policy| m.sample(3, &bars, ctx, policy, [0.5, 0.5]);
        assert_eq!(
            sample(&ctx, Policy::Local).raw,
            sample(&ctx, Policy::Execution).raw
        );
        assert_eq!(sample(&ctx, Policy::Macd).signal[0], 0.);
        ctx.push(10156);
        assert!(sample(&ctx, Policy::Macd).signal[0] > 0.);
        Ok(())
    }
}
