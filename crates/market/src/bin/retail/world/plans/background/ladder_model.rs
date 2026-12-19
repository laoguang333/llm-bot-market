//! Closed-bar histories and a conditional joint draw. No execution state or book access here.
use super::*;
use network::Layer;

const SPANS: [usize; 16] = [1, 1, 1, 1, 1, 1, 2, 2, 4, 4, 8, 8, 15, 15, 28, 28];
const D: usize = 176;
const BINS: usize = 4;
const POOL: usize = 128;
pub(super) const WARM: usize = 156;

#[derive(Clone, Default)]
struct Block {
    change: i64,
    range: i64,
    location: f64,
    volume: i64,
    lines: [f32; 3],
}

#[derive(Clone, Default)]
pub(super) struct Window {
    context: Context,
    pub(super) count: usize,
    bars: VecDeque<Block>,
    pub(super) atr20: i64,
}

impl Window {
    // Last full interval vs earlier intervals on the same closed tape.
    pub(super) fn pulse_scale(&self) -> i64 {
        if self.bars.len() < 15 {
            return 10_000;
        }
        let mut it = self.bars.iter().rev().map(|b| b.volume);
        let latest = it.by_ref().take(3).sum::<i64>();
        let prior = it.take(12).sum::<i64>();
        let ratio = (latest as f64 + 1.) * 4. / (prior as f64 + 4.);
        ((ratio * ratio.sqrt()).clamp(0.4, 2.5) * 10_000.).round() as i64
    }

    pub(super) fn lines(&self) -> [[f32; 3]; 120] {
        std::array::from_fn(|i| self.bars[i].lines)
    }

    pub(super) fn last(&self) -> [i64; 3] {
        let b = self.bars.back().unwrap();
        [b.change, b.range, b.volume]
    }

    // For the inspection trace only. Store the first 120 closed candles and
    // one new observation per subsequent decision, never the following bar.
    pub(super) fn trace(&self, mut close: i64, first: bool) -> Vec<([i64; 5], [f32; 3])> {
        let len = if first { 120 } else { 1 };
        let mut rows = Vec::with_capacity(len);
        for b in self.bars.iter().rev().take(len) {
            let low = close - ((1. + b.location) * b.range as f64 / 2.).round() as i64;
            let open = close - b.change;
            rows.push(([open, low + b.range, low, close, b.volume], b.lines));
            close = open;
        }
        rows.reverse();
        rows
    }

    #[cfg(test)]
    pub(super) fn snapshot(&self) -> ([f32; D], i64) {
        (self.features(), self.atr20)
    }

    pub(super) fn push(&mut self, bar: &Candle, close: i64) {
        self.context.push(close);
        self.count += 1;
        let range = bar.high - bar.low;
        if self.bars.len() >= 20 {
            self.atr20 -= self.bars[self.bars.len() - 20].range;
        }
        self.atr20 += range;
        if self.bars.len() == 120 {
            self.bars.pop_front();
        }
        let m = self.context.block_lines();
        self.bars.push_back(Block {
            change: close - bar.open,
            range,
            location: (2 * close - bar.high - bar.low) as f64 / range.max(1) as f64,
            volume: bar.vol,
            lines: m,
        });
    }

    pub(super) fn features(&self) -> [f32; D] {
        let mut x = [0.; D];
        let mut right = self.bars.len();
        for (j, n) in SPANS.into_iter().enumerate() {
            let [d, a, h] = self.bars[right - 1].lines;
            let (mut change, mut range, mut loc, mut volume, mut body) = (0, 0, 0., 0, 0);
            for b in self.bars.range(right - n..right) {
                change += b.change;
                range += b.range;
                loc += b.location;
                volume += b.volume;
                body += b.change.abs();
            }
            let log_avg = |v: i64| ((v as f64 / n as f64).ln_1p()) as f32;
            x[j * 10..j * 10 + 10].copy_from_slice(&[
                change as f32,
                log_avg(range),
                (loc / n as f64) as f32,
                log_avg(volume),
                d,
                log_avg(body),
                a,
                d.abs(),
                h,
                h.abs(),
            ]);
            right -= n;
        }
        x[160..].copy_from_slice(&self.context.block());
        x
    }
}

#[derive(Clone, Default, Deserialize)]
pub(super) struct Example {
    pub(super) raw: [i64; 24],
    // quarter x distance x side. Every row sums to its passive label.
    pub(super) layers: [i64; 24],
    pub(super) profile: Vec<[i64; 2]>,
    pub(super) atr20: i64,
    pub(super) residual: [f32; 4],
}

impl Example {
    pub(super) fn valid(&self, length: usize) -> bool {
        let p = &self.raw;
        let slices = match length {
            20 => 1,
            120 => 3,
            600 => 15,
            3600 => 45,
            _ => return false,
        };
        (20..10_000_000).contains(&self.atr20)
            && self.profile.len() == 4 * slices
            && self
                .profile
                .iter()
                .flatten()
                .all(|x| (0..10_000_000).contains(x))
            && self.residual.iter().all(|x| x.is_finite() && x.abs() < 1e4)
            && p.iter().all(|x| x.unsigned_abs() < 10_000_000)
            && self.layers.iter().all(|x| (0..10_000_000).contains(x))
            && p[..16].iter().all(|x| *x >= 0)
            && p[16] > 0
            && p[17] > 0
            && p[20] > 0
            && p[21] > 0
            && p[22] >= 0
            && p[23] >= 0
            && p[22] + p[23] <= length as i64
            && (0..4).all(|q| {
                (0..2).all(|s| {
                    (0..3).map(|l| self.layers[q * 6 + l * 2 + s]).sum::<i64>() == p[q * 4 + 2 + s]
                        && self.profile[q * slices..(q + 1) * slices]
                            .iter()
                            .map(|v| v[s])
                            .sum::<i64>()
                            == p[q * 4 + s]
                })
            })
    }
}

#[derive(Deserialize)]
struct Check {
    x: Vec<f32>,
    mean: [f32; 4],
    log_sd: [f32; 4],
}

#[derive(Deserialize)]
struct Head {
    seconds: usize,
    input: Layer,
    output: Layer,
    center: Vec<f32>,
    scale: Vec<f32>,
    y_center: [f32; 4],
    y_scale: [f32; 4],
    cap: [i64; 2],
    cuts: [f32; 3],
    library: [Vec<Example>; BINS],
    checks: [Check; 2],
}

impl Head {
    fn predict(&self, x: &[f32; D]) -> ([f32; 4], [f32; 4]) {
        let [a, b] = [1., -1.].map(|sign| {
            let z: [f32; D] = std::array::from_fn(|i| {
                let v = if i % 2 == 0 { x[i] * sign } else { x[i] };
                ((v - self.center[i]) / self.scale[i]).clamp(-5., 5.)
            });
            let hidden: [f32; 32] = self.input.apply(&z);
            self.output.apply::<32, 8>(&hidden.map(f32::tanh))
        });
        let mean = std::array::from_fn(|i| (a[i] + if i % 2 == 0 { b[i] } else { -b[i] }) * 0.5);
        let log_sd = std::array::from_fn(|i| ((a[i + 4] + b[i + 4]) * 0.5).clamp(-2., 1.));
        (mean, log_sd)
    }
    fn check(&self, length: usize) -> Result<()> {
        ensure!(
            self.seconds == length / 2
                && self.input.valid(D, 32)
                && self.output.valid(32, 8)
                && self.center.len() == D
                && self.scale.len() == D
                && self
                    .center
                    .iter()
                    .chain(&self.y_center)
                    .chain(&self.cuts)
                    .all(|v| v.is_finite())
                && self
                    .scale
                    .iter()
                    .chain(&self.y_scale)
                    .all(|v| v.is_finite() && *v > 0.)
                && self.cap.iter().all(|v| (1..20_000_000).contains(v))
                && self.cuts.windows(2).all(|p| p[0] <= p[1])
                && self
                    .library
                    .iter()
                    .all(|p| p.len() == POOL && p.iter().all(|e| e.valid(length))),
            "invalid joint budget model"
        );
        for check in &self.checks {
            let (mean, sd) = self.predict(check.x.as_slice().try_into()?);
            ensure!(
                mean.iter()
                    .chain(&sd)
                    .zip(check.mean.iter().chain(&check.log_sd))
                    .all(|(x, y)| (x - y).abs() < 1e-4),
                "ladder prediction mismatch"
            );
        }
        Ok(())
    }
}

#[derive(Deserialize)]
pub(in super::super::super) struct Models {
    version: usize,
    code: String,
    warm: usize,
    spans: [usize; 16],
    heads: [Head; 4],
}

impl Models {
    pub(in super::super::super) fn load(dir: &Path, code: &str) -> Result<Self> {
        let m: Self = serde_json::from_slice(&fs::read(dir.join(format!("{code}.json")))?)?;
        ensure!(
            m.version == 1 && m.code == code && m.warm == WARM && m.spans == SPANS,
            "wrong ladder model"
        );
        for (head, h) in m.heads.iter().zip(LENGTH) {
            head.check(h)?;
        }
        Ok(m)
    }
    pub(super) fn example(&self, i: usize, pick: &Draw) -> &Example {
        &self.heads[i].library[pick.group][pick.index]
    }
    pub(super) fn sample(&self, i: usize, w: &Window, rng: &mut ChaCha8Rng) -> Draw {
        // Exactly one random packet per native boundary. A separate seed fixes
        // the execution calendar, also on counterfactual branches.
        let (bits, seed): (u32, u64) = rng.gen();
        let mut pick = Draw {
            seed,
            index: bits as usize % POOL,
            flip: ((bits >> 8) & 1) as usize,
            group: ((bits >> 16) as usize) % BINS,
            ..Draw::default()
        };
        if w.count < WARM {
            let e = self.example(i, &pick);
            pick.atr20 = e.atr20;
            pick.amount =
                std::array::from_fn(|r| (0..4).map(|q| e.raw[4 * q + (r ^ pick.flip)]).sum());
            return pick;
        }
        let x = w.features();
        let head = &self.heads[i];
        let (mean, log_sd) = head.predict(&x);
        pick.group = head.cuts.partition_point(|cut| *cut < mean[0]);
        pick.signal = [x[168], x[170], x[174], pick.group as f32];
        pick.atr20 = w.atr20.max(20);
        let e = self.example(i, &pick);
        let y: [f64; 4] = std::array::from_fn(|r| {
            let sign = if r % 2 == 1 && pick.flip != 0 {
                -1.
            } else {
                1.
            };
            (head.y_center[r]
                + head.y_scale[r] * (mean[r] + sign * log_sd[r].exp() * e.residual[r]))
                as f64
        });
        for j in 0..2 {
            let total = y[j * 2]
                .clamp(0., (head.cap[j] as f64).ln_1p())
                .exp_m1()
                .round() as i64;
            let buy = (total as f64 * (1. + y[j * 2 + 1].clamp(-1., 1.)) * 0.5).round() as i64;
            pick.amount[2 * j] = buy;
            pick.amount[2 * j + 1] = total - buy;
        }
        pick
    }
}
