//! Construct the complete program at the native boundary. No order book here.
use super::*;
use ladder_model::Example;

/// Quantities are in lots, prices in ticks, times in half seconds from open.
/// slow/release/prices alternate bid, ask at the near, middle and far levels.
#[derive(Clone, Debug, Default, PartialEq, Serialize)]
pub(super) struct Schedule {
    pub(super) atr20: i64, // sum of twenty true ranges, with a one tick ATR floor
    pub(super) radius20: i64,
    pub(super) total: [i64; 4],
    pub(super) limit: [i64; 2],
    pub(super) prices: [i64; 6],
    pub(super) display: [i64; 2],
    pub(super) fast: [[i64; 2]; 4],
    pub(super) slow: [[i64; 6]; 4],
    pub(super) release: [[usize; 6]; 4],
    // [time, side, cumulative eligibility]. Last two opportunities are retries.
    pub(super) ioc: Vec<[i64; 3]>,
    pub(super) first_side: usize,
    // Distances for passive slices relative to the latest print, still
    // subject to separate precommitted absolute limits in prices.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(super) peg: Option<[i64; 3]>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(super) chase: Option<[i64; 2]>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(super) terms: Option<tasks::Terms>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(super) curve: Option<curve::Curve>,
}

// Split even tiny integer budgets without rounding away the last lots.
fn split<const N: usize>(lots: i64, weights: [i64; N]) -> [i64; N] {
    let sum: i64 = weights.iter().sum();
    let (mut seen, mut given) = (0, 0);
    std::array::from_fn(|i| {
        seen += weights[i];
        let (num, den) = if sum == 0 {
            ((i + 1) as i64, N as i64)
        } else {
            (seen, sum)
        };
        let due = (lots * num + den / 2) / den;
        let add = due - given;
        given = due;
        add
    })
}

impl Schedule {
    pub(super) fn execution(&mut self, rule: Rule, source_atr20: i64) {
        if rule == Rule::Original {
            return;
        }
        // Each tier has its own capacity and release clock. Repricing may
        // improve the quote but must respect its original absolute bound.
        let offsets = [0, 1, 2];
        for (j, px) in self.prices.iter_mut().enumerate() {
            *px = (self.limit[j % 2] - SIGNS[j % 2] * offsets[j / 2]).max(1);
        }
        self.peg = Some(offsets);
        // At most one tick through the latest trade, including the deadline.
        self.chase = Some([1, 1]);
        let delta = self.total[0] - self.total[1];
        if (rule == Rule::Recover || rule.tasks()) && delta != 0 {
            // Only the larger side has a reserve. Execution::limit locks it
            // whenever that side's fill fraction is at least the other's.
            let s = usize::from(delta < 0);
            let fraction = delta.abs() as f64 / (self.total[0] + self.total[1]) as f64;
            let ticks = (source_atr20 as f64 * fraction / 20.).round() as i64;
            self.limit[s] = (self.limit[s] + SIGNS[s] * ticks).max(1);
        }
    }

    pub(super) fn new(
        draw: &Draw,
        e: &Example,
        anchor: i64,
        length: usize,
        bps: [i64; 3],
        near: bool,
    ) -> Self {
        let mut rng = ChaCha8Rng::seed_from_u64(draw.seed);
        // Independent response of compulsory lots, optional lots and
        // the size of a single visible slice. All are fixed at entry.
        let scaled = |v, group: usize| (v * bps[group] + 5000) / 10000;
        // A thin book can push the rolling range far outside the observed
        // regime. Do not widen the ladder indefinitely after a single sweep.
        let atr20 = draw.atr20.min(2 * e.atr20);
        let middle = ((7 * atr20 + 200) / 400).max(1);
        let far = ((atr20 + 10) / 20).max(middle + 1);
        let mut p = Self {
            atr20: draw.atr20,
            radius20: atr20,
            total: std::array::from_fn(|j| scaled(draw.amount[j], j / 2)),
            first_side: rng.gen_range(0..2),
            ..Default::default()
        };
        let q = length / 4;
        let third = q / 3;
        for (s, sign) in SIGNS.into_iter().enumerate() {
            let source = s ^ draw.flip;
            let raw = &e.raw;
            // ATR sets passive distances only. Scaling the IOC's historical
            // tolerance with it would amplify the last bar's price shock.
            p.limit[s] = (anchor + sign * raw[16 + source]).max(1);
            let cap = raw[18 + source].clamp(1 - middle, middle);
            p.display[s] = scaled(raw[20 + source], 2).max(1);
            for (level, offset) in [cap, -middle, -far].into_iter().enumerate() {
                p.prices[2 * level + s] = (anchor + sign * if near { cap } else { offset }).max(1);
            }
            let fast = split::<4>(p.total[s], std::array::from_fn(|k| raw[4 * k + source]));
            let slow = split::<12>(
                p.total[s + 2],
                std::array::from_fn(|k| e.layers[2 * k + source]),
            );
            for k in 0..4 {
                p.fast[k][s] = fast[k];
                for level in 0..3 {
                    let leg = level * 2 + s;
                    p.slow[k][leg] = slow[3 * k + level];
                    p.release[k][leg] = k * q
                        + match level {
                            0 => 0,
                            1 => rng.gen_range(1..=third),
                            _ => rng.gen_range(third + 1..=2 * third + 1),
                        };
                }
            }
        }
        p.calendar(draw, e, length, &mut rng);
        p
    }

    fn calendar(&mut self, draw: &Draw, e: &Example, length: usize, rng: &mut ChaCha8Rng) {
        // Use the same observed print counts for both price variants. Reserve
        // one last chance per side, in random order, even if Q4 was empty.
        let mut before = [0; 2];
        let slices = e.profile.len() / 4;
        let width = length / e.profile.len();
        let mut slots = Vec::with_capacity(width);
        let mut acc = [0; 2];
        let mut prev = [0; 2];
        for j in 0..4 * slices {
            let k = j / slices;
            let local = j % slices;
            if local == 0 {
                acc = [0; 2];
                prev = [0; 2];
            }
            let size: [i64; 2] = std::array::from_fn(|s| {
                let role = s ^ draw.flip;
                let sum = e.raw[4 * k + role];
                let (weight, den) = if sum == 0 {
                    (1, slices as i64)
                } else {
                    (e.profile[j][role], sum)
                };
                acc[s] += weight;
                let eligible = (self.fast[k][s] * acc[s] + den / 2) / den;
                let amount = eligible - prev[s];
                prev[s] = eligible;
                amount
            });
            let n = width - if j == 4 * slices - 1 { 2 } else { 0 };
            slots.clear();
            let mut count: [usize; 2] = std::array::from_fn(|s| {
                let prints = e.raw[22 + (s ^ draw.flip)] as usize;
                ((prints + 2 * slices) / (4 * slices))
                    .clamp(1, n - 1)
                    .min(size[s] as usize)
            });
            if count[0] + count[1] > n {
                let sum = count[0] + count[1];
                count[0] = ((n * count[0] + sum / 2) / sum).clamp(1, n - 1);
                count[1] = n - count[0];
            }
            slots.resize(count[0], 0);
            slots.resize(count[0] + count[1], 1);
            slots.resize(n, 2);
            slots.shuffle(rng);
            let mut visits = [0; 2];
            for (time, &s) in slots.iter().enumerate() {
                if s < 2 {
                    visits[s] += 1;
                    let due = before[s] + size[s] * visits[s] / count[s] as i64;
                    self.ioc.push([(j * width + time) as i64, s as i64, due]);
                }
            }
            for (s, b) in before.iter_mut().enumerate() {
                *b += size[s];
            }
        }
        let mut tail = [0, 1];
        tail.shuffle(rng);
        for (k, s) in tail.into_iter().enumerate() {
            if self.total[s] > 0 {
                self.ioc
                    .push([(length - 2 + k) as i64, s as i64, self.total[s]]);
            }
        }
    }
}
