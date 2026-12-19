//! Each classifier consumes its own last completed OHLCV bars only.
use super::*;
use network::{draw, Layer};

const K: usize = 15;
const D: usize = 24;

#[derive(Deserialize)]
struct Check {
    x: [f32; D],
    logits: [f32; K],
}
#[derive(Deserialize)]
struct Head {
    seconds: usize,
    history: usize,
    input: Layer,
    output: Layer,
    bias: [f32; K],
    center: [f32; D],
    scale: [f32; D],
    checks: [Check; 2],
    plans: [Vec<[i64; 24]>; K],
}
#[derive(Deserialize)]
pub(in super::super) struct Models {
    version: u32,
    code: String,
    heads: [Head; 4],
}
impl Head {
    fn scores(&self, x: [f32; D]) -> [f32; K] {
        let [a, b] = [1., -1.].map(|sign| {
            let input: [f32; D] = std::array::from_fn(|j| {
                let v = if j % 2 == 0 { x[j] * sign } else { x[j] };
                ((v - self.center[j]) / self.scale[j]).clamp(-5., 5.)
            });
            let hidden: [f32; 12] = self.input.apply(&input);
            self.output.apply::<12, K>(&hidden.map(f32::tanh))
        });
        std::array::from_fn(|k| self.bias[k] + 0.5 * (a[k] + b[k / 5 * 5 + 4 - k % 5]))
    }
}

impl Models {
    pub(in super::super) fn load(dir: &Path, code: &str) -> Result<Self> {
        let m: Self = serde_json::from_slice(&fs::read(dir.join(format!("{code}.json")))?)?;
        ensure!(m.version == 1 && m.code == code, "wrong plan model");
        for (i, h) in m.heads.iter().enumerate() {
            ensure!(
                h.seconds * 2 == LENGTH[i]
                    && h.history == [6, 5, 3, 1][i]
                    && h.input.valid(D, 12)
                    && h.output.valid(12, K)
                    && h.center.iter().chain(&h.bias).all(|x| x.is_finite())
                    && h.scale.iter().all(|&x| x > 0. && x.is_finite()),
                "invalid plan head {i}"
            );
            validate_library(&h.plans, LENGTH[i])?;
            for check in &h.checks {
                let got = h.scores(check.x);
                ensure!(
                    got.iter()
                        .zip(check.logits)
                        .all(|(a, b)| (a - b).abs() < 1e-4),
                    "native bar inference mismatch"
                );
            }
        }
        Ok(m)
    }
    pub(super) fn sample(
        &self,
        i: usize,
        bars: &VecDeque<[f32; 4]>,
        draws: [f32; 2],
    ) -> [usize; 2] {
        let h = &self.heads[i];
        let scores = if bars.len() >= h.history {
            let mut x = [0.; D];
            for (dst, b) in x
                .as_chunks_mut::<4>()
                .0
                .iter_mut()
                .zip(bars.iter().skip(bars.len() - h.history))
            {
                *dst = *b;
            }
            h.scores(x)
        } else {
            h.bias
        };
        let k = draw(&scores, draws[0]);
        [
            k,
            ((h.plans[k].len() as f32 * draws[1]) as usize).min(h.plans[k].len() - 1),
        ]
    }
    pub(super) fn get(&self, i: usize, [k, j]: [usize; 2]) -> &[i64; 24] {
        &self.heads[i].plans[k][j]
    }
}

pub(super) fn validate_library(pools: &[Vec<[i64; 24]>; K], length: usize) -> Result<()> {
    for pool in pools {
        ensure!(
            (1..=64).contains(&pool.len())
                && pool
                    .iter()
                    .all(|q| q.iter().all(|x| x.unsigned_abs() < 10_000_000)
                        && q[..16].iter().all(|&x| x >= 0)
                        && q[16] > 0
                        && q[17] > 0
                        && q[20] > 0
                        && q[21] > 0
                        && q[22] >= 0
                        && q[23] >= 0
                        && q[22] + q[23] <= length as i64),
            "invalid plan library"
        );
    }
    Ok(())
}

#[derive(Clone)]
pub(super) struct Candle {
    pub(super) open: i64,
    pub(super) high: i64,
    pub(super) low: i64,
    pub(super) vol: i64,
}
impl Candle {
    pub(super) fn new(px: i64) -> Self {
        Self {
            open: px,
            high: px,
            low: px,
            vol: 0,
        }
    }
    pub(super) fn update(&mut self, price: i64, qty: i64) {
        self.high = self.high.max(price);
        self.low = self.low.min(price);
        self.vol += qty;
    }
    pub(super) fn close(&mut self, px: i64) -> [f32; 4] {
        let range = self.high - self.low;
        let bar = [
            (px - self.open) as f32,
            (range as f32).ln_1p(),
            (2 * px - self.high - self.low) as f32 / range.max(1) as f32,
            (self.vol as f32).ln_1p(),
        ];
        *self = Self::new(px);
        bar
    }
}
