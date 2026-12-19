//! Re-rank distinct dates by past-only MACD. The only OHLCV label used at
//! selection time is the previous plan's, once its simulated candle has closed.
use super::*;
mod cohort;
pub use cohort::Coupling;
pub(super) use cohort::Scope;

pub(super) struct Query<'a> {
    pub key: &'a Key,
    pub w: &'a Window,
    pub rank: usize,
    pub mode: HistoryMode,
    pub scope: Option<Scope<'a>>,
    pub linked: bool,
}

const WIDTH: usize = 24;
const MAX_CHAIN: usize = 4;
const SAMPLES: usize = 120;
const BYTES: usize = 3 * SAMPLES;
pub(super) type Curve = [u8; BYTES];

#[derive(Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum HistoryMode {
    Curve,  // 120-sample curves, always draw a new case
    Chain,  // compact index and continuation only
    Follow, // both
}

#[derive(Clone, Copy, Default)]
pub struct Cursor {
    index: usize,
    age: usize,
    atr20: i64,
    pool: cohort::Pool,
    pub(super) activity: (usize, i64),
}

#[derive(Clone, Copy, PartialEq, Eq, Debug, Serialize)]
#[serde(rename_all = "snake_case")]
enum Reason {
    Fresh,
    Start,
    End,
    Length,
    Change,
    Range,
    Volume,
    Distance,
    Continue,
    Shared,
    Nested,
    Reopen,
}

#[derive(Clone, Copy, Serialize)]
pub struct Decision {
    reason: Reason,
    age: usize,
    compact2: i32,
    macd2: i32,
    baseline_macd2: i32,
    fresh_row: usize,
    fresh_rank: usize,
    fresh2: i32,
    cutoff2: i32,
    #[serde(skip_serializing_if = "Option::is_none")]
    link: Option<cohort::Link>,
    // Source row, gross volume and the scale frozen at the 30m boundary.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(super) activity: Option<[i64; 3]>,
}

fn encode(lines: &[[f32; 3]; SAMPLES]) -> Curve {
    // Scale each line about zero, including the most recent close. A flat
    // period should not make a fraction of a tick into a strong signal.
    let mut scale = [0_f64; 3];
    for point in lines {
        for (s, &v) in scale.iter_mut().zip(point) {
            *s += f64::from(v) * f64::from(v);
        }
    }
    let scale = scale.map(|s| (s / SAMPLES as f64).sqrt().max(1.));
    let mut curve = [0; BYTES];
    for (dst, point) in curve.as_chunks_mut::<3>().0.iter_mut().zip(lines) {
        for j in 0..3 {
            let value = f64::from(point[j]) * 24. / scale[j];
            dst[j] = (128. + quantize(value, 120)) as u8;
        }
    }
    curve
}

fn curve_distance(a: &Curve, b: &Curve) -> i32 {
    // Independent integer sums let LLVM vectorize without changing the metric.
    const { assert!(BYTES.is_multiple_of(8)) };
    let mut sums = [0; 8];
    for (xs, ys) in a.as_chunks::<8>().0.iter().zip(b.as_chunks::<8>().0) {
        for j in 0..8 {
            let d = i32::from(i16::from(xs[j]) - i16::from(ys[j]));
            sums[j] += d * d;
        }
    }
    sums.iter().sum()
}

fn total(compact: i32, curve: i32, mode: HistoryMode) -> i32 {
    if mode == HistoryMode::Chain {
        compact
    } else {
        compact + curve / 8
    }
}

// Adjust for the difference between two periods' preceding turnover.
// Never use the selected candle's outcome here. One common scale preserves
// all four relative budgets, apart from rounding to integer lots.
pub(super) fn relative_scale(now: &Key, past: &Key, beta: [f64; 3]) -> i64 {
    let change = (0..3)
        .map(|i| f64::from(now[i] - past[i]) * beta[i])
        .sum::<f64>();
    (change.exp().clamp(0.5, 2.) * 10_000.).round() as i64
}

// Share the intensity of a historical episode without sharing its side,
// price, execution calendar or MACD selection. Compute only after ranking.
pub(super) fn activity_scale(bps: i64, local: i64, common: i64, anchor: i64) -> i64 {
    if local == 0 {
        return bps;
    }
    ((bps * local + 3 * common * anchor + 2 * local) / (4 * local)).clamp(2500, 40_000)
}

fn divergence(last: [i64; 3], previous: [i64; 5], atr20: i64) -> Option<Reason> {
    let [change, range, volume] = last;
    let [o, h, l, c, v] = previous;
    // Use the ATR that was known *before* the new bar. A shock cannot grow
    // its own tolerance. Allow one tick and one lot for integer rounding.
    if 40 * (change - (c - o)).abs() > 40 + atr20 {
        Some(Reason::Change)
    } else if 20 * (range - (h - l)).abs() > 20 + atr20 {
        Some(Reason::Range)
    } else if volume.max(v) + 1 > 2 * (volume.min(v) + 1) {
        Some(Reason::Volume)
    } else {
        None
    }
}

impl Head {
    pub(super) fn load_curves(&mut self, dir: &Path, code: &str) -> Result<()> {
        let path = dir.join(format!("{code}-{}.curves", self.seconds));
        self.curves = fs::read(&path)?;
        ensure!(
            self.curves.len() == BYTES * self.len()
                && (self.packed.is_some() || self.next.len() == self.len())
                && self.turnover.iter().all(|b| b.is_finite() && b.abs() <= 1.)
                && self.turnover != [0.; 3],
            "bad trajectory book {}",
            path.display()
        );
        // Most curve reads are of the small coarse index. Keep its curves
        // adjacent in root order, so reranking does not scatter 24 lookups
        // across the whole training file. Linked children and continuations
        // still use the original archive, addressed by physical row.
        let curves = self.curves.as_chunks::<BYTES>().0;
        self.root_curves = self.root_ids.iter().map(|&i| curves[i]).collect();
        // v3 row ids are the physical indices. Only JSON books provide
        // externally assigned ids which can have duplicates.
        let mut seen = std::collections::HashSet::new();
        for i in 0..self.len() {
            let a = self.source(i);
            ensure!(
                self.packed.is_some() || seen.insert(a.row),
                "duplicate historical row"
            );
            if let Some(j) = self.successor(i) {
                ensure!(j < self.len(), "invalid successor");
                let b = self.source(j);
                ensure!(
                    a.row < b.row && b.follows(&a, self.seconds as i32 * 1000),
                    "nonconsecutive historical cases {i} and {j}"
                );
            }
        }
        for check in &self.checks {
            let key = self.key(check.x.as_slice().try_into()?);
            let curve = encode(check.lines.as_slice().try_into()?);
            let (hits, _) = self.rerank(&key, &curve, HistoryMode::Curve, 0);
            ensure!(
                hits.map(|h| h.1)[..K] == check.ranked && hits.map(|h| h.0)[..K] == check.cost,
                "trajectory mismatch at {} seconds",
                self.seconds
            );
        }
        Ok(())
    }

    fn macd2(&self, q: &Curve, i: usize) -> i32 {
        curve_distance(q, &self.curves.as_chunks::<BYTES>().0[i])
    }

    fn rerank(&self, key: &Key, q: &Curve, mode: HistoryMode, rank: usize) -> ([Hit; WIDTH], i32) {
        // find has already enforced unique dates. Only scores change.
        let mut best = self.index.roots::<WIDTH>(&self.centers, key);
        let mut original = 0;
        for (r, hit) in best.iter_mut().enumerate() {
            if hit.1 == usize::MAX {
                break;
            }
            let m = curve_distance(q, &self.root_curves[hit.1]);
            hit.1 = self.root_ids[hit.1];
            if r == rank {
                original = m;
            }
            hit.0 = total(hit.0, m, mode);
        }
        best.sort_unstable();
        (best, original)
    }

    pub(super) fn choose(&self, query: Query<'_>, cursor: &mut Cursor, pick: &mut Draw) {
        let Query {
            key,
            w,
            rank,
            mode,
            scope,
            linked,
        } = query;
        // Always query the newly closed history, even when following an episode.
        let q = encode(&w.lines());
        let (hits, baseline_macd2) = self.rerank(key, &q, mode, rank);
        let (fresh2, fresh, _) = hits[rank];
        let cutoff2 = hits[K - 1].0 * 2;
        let mut index = fresh;
        let mut reason = if mode == HistoryMode::Curve {
            Reason::Fresh
        } else if cursor.age == 0 {
            Reason::Start
        } else if cursor.age >= MAX_CHAIN {
            Reason::Length
        } else if let Some(r) = divergence(w.last(), self.source(cursor.index).ohlcv, cursor.atr20)
        {
            r
        } else if let Some(next) = self.successor(cursor.index) {
            if total(
                distance(key, &self.stored_key(next)),
                self.macd2(&q, next),
                mode,
            ) <= cutoff2
            {
                index = next;
                Reason::Continue
            } else {
                Reason::Distance
            }
        } else {
            Reason::End
        };
        let mut link = None;
        let mut pool = cohort::Pool::default();
        if linked {
            let mut choices = hits;
            if let Some(scope) = scope {
                let local = scope.candidates(self, key, &q, mode, w.last(), cursor.atr20);
                let result =
                    local.choose(rank, cutoff2, (reason == Reason::Continue).then_some(index));
                if let Some((row, why)) = result {
                    choices = local.hits;
                    index = row;
                    reason = why;
                } else {
                    index = fresh;
                    reason = Reason::Reopen;
                }
                link = Some(local.describe(index, reason));
            }
            pool = cohort::Pool::new(self, index, &choices);
        }
        let follows = reason == Reason::Continue;
        let age = if follows { cursor.age + 1 } else { 1 };
        let compact2 = distance(key, &self.stored_key(index));
        let macd2 = self.macd2(&q, index);
        pick.index = index;
        pick.group = if matches!(reason, Reason::Shared | Reason::Nested | Reason::Continue) {
            0
        } else {
            rank + 1
        };
        pick.distance2 = total(compact2, macd2, mode);
        pick.search = Some(Decision {
            reason,
            age,
            compact2,
            macd2,
            baseline_macd2,
            fresh_row: self.source(fresh).row,
            fresh_rank: rank + 1,
            fresh2,
            cutoff2,
            link,
            activity: None,
        });
        *cursor = Cursor {
            index,
            age,
            atr20: w.atr20.max(20),
            pool,
            activity: (0, 0),
        };
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn quantization_preserves_sign_time_and_quiet_periods() {
        let mut a = [[0.; 3]; SAMPLES];
        a[0] = [1., -0.5, 0.125];
        a[119] = [-1., 0.5, -0.125];
        let v = encode(&a);
        assert_eq!(&v[..3], &[152, 116, 131]);
        assert_eq!(&v[BYTES - 3..], &[104, 140, 125]);
        assert!(v[3..BYTES - 3].iter().all(|&z| z == 128));
        a.reverse();
        assert!(curve_distance(&v, &encode(&a)) > 0);
        assert_eq!(curve_distance(&v, &v), 0);
    }

    #[test]
    fn optimized_curves_match_scalar_reference_for_mixed_scales() {
        let mut rng = ChaCha8Rng::seed_from_u64(24917);
        for _ in 0..64 {
            let lines: [[f32; 3]; SAMPLES] = std::array::from_fn(|_| {
                [
                    rng.gen_range(-1.0..1.0),
                    rng.gen_range(-1000.0..1000.0),
                    rng.gen_range(-70000.0..70000.0),
                ]
            });
            let actual = encode(&lines);
            for j in 0..3 {
                let ss = lines
                    .iter()
                    .map(|p| f64::from(p[j]) * f64::from(p[j]))
                    .sum::<f64>();
                let norm = (ss / SAMPLES as f64).sqrt().max(1.);
                for i in 0..SAMPLES {
                    let v = f64::from(lines[i][j]) * 24. / norm;
                    assert_eq!(
                        actual[3 * i + j],
                        (128. + v.round_ties_even().clamp(-120., 120.)) as u8
                    );
                }
            }
            let other: Curve = std::array::from_fn(|_| rng.gen());
            let expected = actual
                .iter()
                .zip(other)
                .map(|(&x, y)| (i32::from(x) - i32::from(y)).pow(2))
                .sum::<i32>();
            assert_eq!(curve_distance(&actual, &other), expected);
        }
        assert_eq!(
            curve_distance(&[0; BYTES], &[255; BYTES]),
            BYTES as i32 * 255 * 255
        );
    }

    #[test]
    fn scale_ignores_price_and_preserves_identical_history() {
        let mut key = [0; D];
        key[8] = 280;
        let beta = [0.01, 0.002, 0.];
        assert_eq!(relative_scale(&key, &[0; D], beta), 10_000);
        key[0] = 100;
        assert_eq!(relative_scale(&key, &[0; D], beta), 20_000);
        assert_eq!(relative_scale(&[0; D], &key, beta), 5_000);
        key[0] = 12;
        key[1] = -60;
        assert_eq!(relative_scale(&key, &[0; D], beta), 10_000);
    }

    #[test]
    fn observed_shocks_invalidate_a_continuation_on_either_side() {
        let source = [100, 104, 98, 102, 99];
        assert_eq!(divergence([2, 6, 99], source, 100), None);
        for change in [6, -2] {
            assert_eq!(
                divergence([change, 6, 99], source, 100),
                Some(Reason::Change)
            );
        }
        assert_eq!(divergence([2, 13, 99], source, 100), Some(Reason::Range));
        for volume in [48, 200] {
            assert_eq!(
                divergence([2, 6, volume], source, 100),
                Some(Reason::Volume)
            );
        }
        assert_eq!(total(6, 40, HistoryMode::Chain), 6);
        assert_eq!(total(6, 40, HistoryMode::Follow), 11);
    }
}
