//! Two completed close-derived lines. No order-book or private features enter inference.
use super::*;

pub(super) const GROUPS: usize = 10;
const HEADS: usize = N / GROUPS;
const INPUT: usize = 288;
const HIDDEN: usize = 12;
const SPAN: usize = 2048;
const PERIODS: [usize; GROUPS] = [5, 10, 20, 40, 80, 125, 200, 320, 600, 1000];

// An impulse for four lots can add up to four if flat, or one if already long three.
// An opposite-side inventory never increases the original order size.
pub(super) fn available_clip(clip: i64, sign: i64, position: i64) -> i64 {
    (clip - (sign * position).max(0)).max(0)
}

#[derive(Deserialize)]
struct Check {
    head: usize,
    sign: i64,
    prob: [f32; 3],
}
#[derive(Deserialize)]
pub(super) struct Network {
    version: usize,
    code: String,
    periods: Vec<usize>,
    widths: Vec<usize>,
    hidden: usize,
    heads: usize,
    prefix: Vec<i64>,
    other_starts: Vec<Vec<i64>>,
    checks: Vec<Check>,
    #[serde(skip)]
    groups: Vec<Group>,
}
struct Group {
    encoder: Vec<[f32; HIDDEN]>,
    bias: [f32; HIDDEN],
    policy: Vec<[[f32; HIDDEN + 1]; 3]>,
}

impl Network {
    pub(super) fn load(dir: &Path, code: &str) -> Result<Self> {
        let mut model: Self = serde_json::from_slice(&fs::read(dir.join(format!("{code}.json")))?)?;
        let widths: Vec<_> = [(1, 64), (4, 16), (8, 16), (16, 16), (32, 16), (64, 16)]
            .into_iter()
            .flat_map(|(width, n)| std::iter::repeat_n(width, n))
            .collect();
        ensure!(
            model.version == 1
                && model.code == code
                && model.periods == PERIODS
                && model.widths == widths
                && model.hidden == HIDDEN
                && model.heads == HEADS
                && model.prefix.len() == SPAN + PERIODS[GROUPS - 1] - 1
                && model.prefix.last() == Some(&0)
                && model.checks.len() == GROUPS
                && model.other_starts.len() == 4
                && model
                    .other_starts
                    .iter()
                    .all(|s| s.len() == model.prefix.len() && s.last() == Some(&0)),
            "invalid two-line weights layout"
        );
        let raw = fs::read(dir.join(format!("{code}.bin")))?;
        let count = GROUPS * (HIDDEN * INPUT + HIDDEN + HEADS * 3 * (HIDDEN + 1));
        ensure!(raw.len() == 4 * count, "incomplete two-line weights");
        let values: Vec<_> = raw
            .as_chunks::<4>()
            .0
            .iter()
            .map(|v| f32::from_le_bytes(*v))
            .collect();
        ensure!(
            values.iter().all(|v| v.is_finite()),
            "nonfinite two-line weights"
        );
        let mut chunks = values.into_iter();
        for _ in 0..GROUPS {
            let mut next = || chunks.next().unwrap();
            // Transpose once on load. Each input then updates 12 independent
            // neurons at once, preserving the exact order of every dot product.
            let mut encoder = vec![[0.; HIDDEN]; INPUT];
            for j in 0..HIDDEN {
                for weights in &mut encoder {
                    weights[j] = next();
                }
            }
            model.groups.push(Group {
                encoder,
                bias: std::array::from_fn(|_| next()),
                policy: (0..HEADS)
                    .map(|_| std::array::from_fn(|_| std::array::from_fn(|_| next())))
                    .collect(),
            });
        }
        let mut state = State::new(&model, 0, false);
        state.update(&model, START);
        for (g, check) in model.checks.iter().enumerate() {
            ensure!(
                check.head < HEADS && state.sign[g] == check.sign,
                "two-line orientation mismatch"
            );
            let p = model.prob(&state, g, check.head);
            ensure!(
                p.iter().zip(check.prob).all(|(a, b)| (a - b).abs() < 2e-5),
                "two-line Python parity mismatch"
            );
        }
        Ok(model)
    }
    fn prob(&self, state: &State, g: usize, head: usize) -> [f32; 3] {
        let logits = self.groups[g].policy[head].map(|w| {
            w[..HIDDEN]
                .iter()
                .zip(state.hidden[g])
                .fold(w[HIDDEN], |v, (a, b)| v + a * b)
        });
        let peak = logits.into_iter().fold(f32::NEG_INFINITY, f32::max);
        let p = logits.map(|v| (v - peak).exp());
        let total = p.iter().sum::<f32>();
        p.map(|v| v / total)
    }
    pub(super) fn action(&self, state: &State, account: usize) -> [f32; 3] {
        let i = (account - 1) % N;
        let g = i % GROUPS;
        let [toward, wait, away] = self.prob(state, g, i / GROUPS);
        match state.sign[g] {
            1 => [toward, wait, away],
            -1 => [away, wait, toward],
            _ => [(toward + away) * 0.5, wait, (toward + away) * 0.5],
        }
    }
}

#[derive(Clone)]
pub(super) struct State {
    closes: Vec<i64>,
    sums: [Vec<i64>; GROUPS],
    hidden: [[f32; HIDDEN]; GROUPS],
    sign: [i64; GROUPS],
    fast_quote_chance: [f32; GROUPS],
}
impl State {
    pub(super) fn last_close(&self) -> i64 {
        let n = self.closes.len();
        self.closes[n - 1] - self.closes[n - 2]
    }
    pub(super) fn gaps(&self, unit: f32) -> [f32; GROUPS] {
        let n = self.closes.len() - 1;
        std::array::from_fn(|g| {
            let p = PERIODS[g];
            let gap = self.last_close() * p as i64 - (self.closes[n] - self.closes[n - p]);
            gap as f32 / (p as f32 * unit * (p as f32).sqrt())
        })
    }
    pub(super) fn quote_chance(&self, account: usize) -> f32 {
        self.fast_quote_chance[(account - 1) % GROUPS]
    }
    // Rank the absolute one-minute change of (fast line - personal SMA) against
    // its preceding 64 samples. The common period denominator cancels.
    pub(super) fn update_quote_chance(&mut self) {
        let t = self.closes.len() - 1;
        let close = |j: usize| self.closes[j] - self.closes[j - 1];
        for (g, &p) in PERIODS.iter().enumerate() {
            let movement =
                |j: usize| (p as i64 * (close(j) - close(j - 1)) - (close(j) - close(j - p))).abs();
            let recent = movement(t);
            let mut rank2 = 0;
            for j in t - 64..t {
                let prior = movement(j);
                rank2 += i32::from(prior < recent) * 2 + i32::from(prior == recent);
            }
            self.fast_quote_chance[g] = (rank2 as f32 / 128.).powi(3);
        }
    }
    pub(super) fn new(model: &Network, start: usize, mirror: bool) -> Self {
        let mut state = Self {
            closes: vec![0],
            sums: std::array::from_fn(|_| vec![0]),
            hidden: [[0.; HIDDEN]; GROUPS],
            sign: [0; GROUPS],
            fast_quote_chance: [0.125; GROUPS],
        };
        let prefix = if start == 0 {
            &model.prefix
        } else {
            &model.other_starts[start - 1]
        };
        for offset in &prefix[..prefix.len() - 1] {
            state.push(if mirror {
                START - offset
            } else {
                START + offset
            });
        }
        state
    }
    fn push(&mut self, close: i64) {
        self.closes.push(self.closes.last().unwrap() + close);
        let end = self.closes.len() - 1;
        for (g, &period) in PERIODS.iter().enumerate() {
            let sum = self.closes[end] - self.closes[end.saturating_sub(period)];
            self.sums[g].push(self.sums[g].last().unwrap() + sum);
        }
    }
    pub(super) fn update(&mut self, model: &Network, close: i64) {
        self.push(close);
        let end = self.closes.len() - 1;
        for (g, &period) in PERIODS.iter().enumerate() {
            let sum = self.closes[end] - self.closes[end - period];
            self.sign[g] = (close * period as i64 - sum).signum();
            let orientation = if self.sign[g] < 0 { -1. } else { 1. };
            let anchor = sum as f64 / period as f64;
            let mut x = [0f64; INPUT];
            let mut right = end;
            for (bin, &width) in x.as_chunks_mut::<2>().0.iter_mut().zip(&model.widths) {
                let left = right - width;
                bin[0] = ((self.closes[right] - self.closes[left]) as f64 / width as f64 - anchor)
                    * orientation;
                bin[1] = ((self.sums[g][right] - self.sums[g][left]) as f64
                    / (period * width) as f64
                    - anchor)
                    * orientation;
                right = left;
            }
            let scale = (x.iter().map(|v| v * v).sum::<f64>() / INPUT as f64)
                .sqrt()
                .max(1e-9);
            let input = x.map(|v| (v / (scale + v.abs())) as f32);
            let group = &model.groups[g];
            let mut hidden = group.bias;
            for (weights, &value) in group.encoder.iter().zip(&input) {
                for (sum, &weight) in hidden.iter_mut().zip(weights) {
                    *sum += weight * value;
                }
            }
            self.hidden[g] = hidden.map(f32::tanh);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn impulse_budget_only_consumes_same_side_holdings() {
        for side in [-1, 1] {
            assert_eq!(available_clip(4, side, 0), 4);
            assert_eq!(available_clip(4, side, 3 * side), 1);
            assert_eq!(available_clip(4, side, 8 * side), 0);
            assert_eq!(available_clip(4, side, -8 * side), 4);
        }
    }

    #[test]
    fn mirrored_nonflat_charts_reverse_buy_and_sell_for_every_personal_head() {
        let dir = Path::new(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../../models/retail-lines"
        ));
        let model = Network::load(dir, "v").unwrap();
        let mut up = State::new(&model, 1, false);
        let mut down = State::new(&model, 1, true);
        for offset in [11, 3, -17, 35] {
            up.update(&model, START + offset);
            down.update(&model, START - offset);
        }
        for i in 1..=N {
            let p = model.action(&up, i);
            let q = model.action(&down, i);
            assert!((p.iter().sum::<f32>() - 1.).abs() < 1e-5);
            assert!((p[0] - q[2]).abs() < 1e-5 && (p[1] - q[1]).abs() < 1e-5);
        }
    }
}
