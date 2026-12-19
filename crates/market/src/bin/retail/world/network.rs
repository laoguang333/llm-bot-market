//! CPU inference over four separate time scales. Training examples never enter a live history.
use super::*;
const BINS: usize = 60;
const WIDTHS: [usize; 4] = [1, 6, 30, 180];
const D: usize = 36;

#[derive(Deserialize)]
pub(super) struct Layer {
    weight: Vec<f32>,
    bias: Vec<f32>,
}
impl Layer {
    pub(super) fn valid(&self, input: usize, output: usize) -> bool {
        self.bias.len() == output
            && self.weight.len() == input * output
            && self
                .weight
                .iter()
                .chain(&self.bias)
                .all(|x| x.is_finite() && x.abs() < 1e4)
    }
    pub(super) fn apply<const I: usize, const O: usize>(&self, x: &[f32; I]) -> [f32; O] {
        std::array::from_fn(|j| {
            self.weight[j * I..(j + 1) * I]
                .iter()
                .zip(x)
                .fold(self.bias[j], |s, (w, a)| s + w * a)
        })
    }
}
#[derive(Deserialize)]
struct Head {
    input: Layer,
    output: Layer,
}
#[derive(Deserialize)]
struct Check {
    x: Vec<f32>,
    logits: Vec<f32>,
}
#[derive(Deserialize)]
pub(super) struct Law {
    version: u32,
    code: String,
    pub(super) depth: i64,
    refill: [[f32; 2]; 18],
    sizes: Vec<usize>,
    scales: [Head; 4],
    bias: Vec<f32>,
    center: Vec<f32>,
    scale: Vec<f32>,
    checks: Vec<Check>,
    #[serde(skip)]
    packets: Vec<[[i32; 5]; 20]>,
}

#[derive(Clone, Copy, Debug)]
pub(super) struct Inside {
    pub bid: i64,
    pub ask: i64,
    pub bq: i64,
    pub aq: i64,
    pub last: i64,
}
impl Inside {
    pub fn read(w: &World, prev: Self) -> Self {
        let last = w.book.last;
        let (bid, bq, _) =
            w.book
                .price_levels(Buy)
                .next_back()
                .unwrap_or(((prev.bid - 1).max(1), 0, 0));
        let (ask, aq, _) = w
            .book
            .price_levels(Sell)
            .next()
            .unwrap_or((prev.ask + 1, 0, 0));
        // No orders are created by this fallback. Quantities of missing sides stay zero.
        let ask = if aq == 0 { ask.max(bid + 1) } else { ask };
        let bid = if bq == 0 { bid.min(ask - 1) } else { bid };
        Self {
            bid,
            ask,
            bq,
            aq,
            last,
        }
    }
    pub fn mid2(self) -> i64 {
        self.ask + self.bid
    }
}
#[derive(Clone)]
pub(super) struct History {
    pub inside: Inside,
    last_move: i64,
    sums: VecDeque<[f64; 8]>,
    block: [f64; 8],
}
impl History {
    pub fn new(inside: Inside) -> Self {
        Self {
            inside,
            last_move: 0,
            sums: VecDeque::from([[0.; 8]]),
            block: [0.; 8],
        }
    }
    pub fn observe(&mut self, end: Inside, lots: i64, last_side: i64) {
        let old = self.inside;
        self.last_move = (end.mid2() - old.mid2()).signum();
        let drift = (end.mid2() - old.mid2()) as f64 * 0.5;
        let mut sign = (end.last * 2 - old.mid2()).signum();
        if sign == 0 {
            sign = (end.last - old.last).signum();
        }
        if sign == 0 {
            sign = last_side;
        }
        let size = end.bq + end.aq;
        let values = [
            lots as f64,
            (sign * lots) as f64,
            drift.abs(),
            drift,
            (end.bq - end.aq) as f64 / size.max(1) as f64,
            size as f64 * 0.5,
            (end.ask - end.bid) as f64,
            f64::from(lots > 0),
        ];
        for (a, b) in self.block.iter_mut().zip(values) {
            *a += b;
        }
        self.inside = end;
    }
    pub fn finish(&mut self) {
        let last = self.sums.back().unwrap();
        let sum = std::array::from_fn(|i| last[i] + self.block[i]);
        if self.sums.len() > 180 {
            self.sums.pop_front();
        }
        self.sums.push_back(sum);
        self.block = [0.; 8];
    }
    fn input(&self, model: &Law) -> [f32; D] {
        let mut x: [f32; D] = model.center.as_slice().try_into().unwrap();
        let s = self.inside;
        x[0] = (s.bq as f32).ln_1p();
        x[1] = (s.aq as f32).ln_1p();
        x[2] = ((s.ask - s.bid) as f32).ln();
        x[3] = ((2 * s.last - s.mid2()) as f32 / (s.ask - s.bid) as f32).clamp(-1., 1.);
        let end = self.sums.len() - 1;
        let mut lo = 0;
        for (k, hi) in WIDTHS.into_iter().enumerate() {
            if end < hi {
                break;
            }
            let n = (hi - lo) as f64;
            let [v, q, path, d, skew, depth, spread, active]: [f64; 8] =
                std::array::from_fn(|i| self.sums[end - lo][i] - self.sums[end - hi][i]);
            let a = [
                (v / n).ln_1p(),
                q / v.max(1.),
                (path / n).ln_1p(),
                d / n.sqrt(),
                skew / (20. * n),
                (depth / (20. * n)).ln_1p(),
                (spread / (20. * n)).ln_1p(),
                active / (20. * n),
            ];
            x[4 + 8 * k..12 + 8 * k].copy_from_slice(&a.map(|f| f as f32));
            lo = hi;
        }
        x
    }
}
fn reflect(mut x: [f32; D]) -> [f32; D] {
    x.swap(0, 1);
    x[3] = -x[3];
    for a in x[4..].as_chunks_mut::<8>().0 {
        for i in [1, 3, 4] {
            a[i] = -a[i];
        }
    }
    x
}
fn mirror(i: usize) -> usize {
    i / 5 * 5 + 4 - i % 5
}

pub(super) fn draw(logits: &[f32], u: f32) -> usize {
    let m = logits.iter().copied().fold(f32::NEG_INFINITY, f32::max);
    let mut p = [0.; BINS];
    let mut sum = 0.;
    for (v, &s) in p.iter_mut().zip(logits) {
        *v = (s - m).exp();
        sum += *v;
    }
    let mut left = sum * u;
    for (k, &v) in p[..logits.len()].iter().enumerate() {
        left -= v;
        if left <= 0. {
            return k;
        }
    }
    logits.len() - 1
}
pub(super) struct Packet<'a> {
    pub ticks: &'a [[i32; 5]; 20],
    pub actor: usize,
}
impl Law {
    pub fn improve(&self, h: &History, draw: f32) -> Option<usize> {
        let s = h.inside;
        if s.ask - s.bid <= 1 {
            return None;
        }
        let skew = i64::from(s.bq > 2 * s.aq) - i64::from(s.aq > 2 * s.bq);
        let key = 9 * i64::from(s.ask - s.bid >= 3) + 3 * (1 + h.last_move) + 1 + skew;
        let [bid, ask] = self.refill[key as usize];
        if draw < bid {
            Some(0)
        } else if draw < bid + ask {
            Some(1)
        } else {
            None
        }
    }
    pub fn load(dir: &Path, code: &str) -> Result<Self> {
        let mut m: Self = serde_json::from_slice(&fs::read(dir.join(format!("{code}.json")))?)?;
        ensure!(
            m.version == 1
                && m.code == code
                && m.refill
                    .iter()
                    .all(|[b, a]| *b >= 0. && *a >= 0. && b + a <= 1.00001)
                && (1..=100000).contains(&m.depth)
                && m.sizes.len() == BINS
                && m.sizes.iter().all(|n| (1..=24).contains(n))
                && m.bias.len() == BINS
                && m.center.len() == D
                && m.scale.len() == D
                && m.scale.iter().all(|&x| x > 0. && x.is_finite())
                && m.center.iter().chain(&m.bias).all(|v| v.is_finite())
                && m.scales
                    .iter()
                    .all(|h| h.input.valid(12, 16) && h.output.valid(16, BINS))
                && m.checks.len() == 2,
            "invalid horizon model"
        );
        for check in &m.checks {
            ensure!(
                check.x.len() == D && check.logits.len() == BINS,
                "invalid inference check"
            );
            let (scores, _) = m.predict(&check.x[..].try_into().unwrap(), false);
            ensure!(
                scores
                    .iter()
                    .zip(&check.logits)
                    .all(|(a, b)| (a - b).abs() < 1e-4),
                "horizon inference differs from Python"
            );
        }
        let raw = fs::read(dir.join(format!("{code}.bin")))?;
        ensure!(
            raw.len() == 400 * m.sizes.iter().sum::<usize>(),
            "invalid order library size"
        );
        for bytes in raw.as_chunks::<400>().0 {
            let packet = std::array::from_fn(|i| {
                std::array::from_fn(|j| {
                    let p = i * 20 + j * 4;
                    i32::from_le_bytes(bytes[p..p + 4].try_into().unwrap())
                })
            });
            ensure!(
                packet.iter().all(|a| a[1] > 0
                    && a[3] > 0
                    && a.iter().all(|v| v.unsigned_abs() < 1_000_000)),
                "invalid order intent"
            );
            m.packets.push(packet);
        }
        Ok(m)
    }
    fn predict(&self, x: &[f32; D], short: bool) -> ([f32; BINS], [[f32; BINS]; 4]) {
        let obs = [*x, reflect(*x)].map(|v| {
            let y: [f32; D] =
                std::array::from_fn(|i| ((v[i] - self.center[i]) / self.scale[i]).clamp(-5., 5.));
            y
        });
        let mut total: [f32; BINS] = self.bias[..].try_into().unwrap();
        let mut parts = [[0.; BINS]; 4];
        for (j, h) in self
            .scales
            .iter()
            .enumerate()
            .take(if short { 1 } else { 4 })
        {
            let [a, b] = obs.map(|v| {
                let features: [f32; 12] =
                    std::array::from_fn(|i| v[if i < 4 { i } else { i + j * 8 }]);
                let hidden: [f32; 16] = h.input.apply(&features);
                h.output.apply::<16, BINS>(&hidden.map(f32::tanh))
            });
            for k in 0..BINS {
                parts[j][k] = (a[k] + b[mirror(k)]) * 0.5;
                total[k] += parts[j][k];
            }
        }
        (total, parts)
    }
    pub fn sample(&self, history: &History, short: bool, u: [f32; 3]) -> Packet<'_> {
        let (scores, parts) = self.predict(&history.input(self), short);
        let k = draw(&scores, u[0]);
        let base = self.sizes[..k].iter().sum::<usize>();
        let slot = (self.sizes[k] as f32 * u[1]) as usize;
        // Route the single block to one of four aggressive accounts. No duplicated volume.
        let actor = if short {
            0
        } else {
            draw(&parts.map(|x| x[k]), u[2])
        };
        Packet {
            actor,
            ticks: &self.packets[base + slot.min(self.sizes[k] - 1)],
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn windows_and_mirroring() {
        let m = Law::load(
            &Path::new(env!("CARGO_MANIFEST_DIR")).join("../../models/retail-horizons"),
            "v",
        )
        .unwrap();
        let p = Inside {
            bid: 100,
            ask: 101,
            bq: 10,
            aq: 30,
            last: 100,
        };
        let mut h = History::new(p);
        for i in 0..185 {
            for _ in 0..20 {
                h.observe(p, i, 1);
            }
            h.finish();
        }
        let x = h.input(&m);
        for (j, mean) in [184., 181., 166.5, 79.5].iter().enumerate() {
            assert!((x[4 + j * 8] - (20_f32 * mean).ln_1p()).abs() < 1e-5);
        }
        let (a, _) = m.predict(&x, false);
        let (b, _) = m.predict(&reflect(x), false);
        assert!((0..BINS).all(|k| (a[k] - b[mirror(k)]).abs() < 1e-5));
    }
}
