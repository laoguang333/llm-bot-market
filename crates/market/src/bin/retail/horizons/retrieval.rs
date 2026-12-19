//! Read-only L1 history. The search only sees feature keys and dates, never labels.
use super::*;
use ladder_model::{Example, WARM};
#[path = "cohort_archive.rs"]
mod archive;
#[path = "trajectory.rs"]
mod trajectory;
pub(in super::super::super) use trajectory::{Coupling, HistoryMode};
pub(super) use trajectory::{Cursor, Decision};

const D: usize = 24;
const K: usize = 8;
const CAP: i32 = 384;
type Key = [i32; D];
type Hit = (i32, usize, i32); // squared distance, stable case index, date
const EMPTY: Hit = (i32::MAX, usize::MAX, -1);

#[derive(Deserialize)]
struct Case {
    row: usize,
    day: i32,
    contract: String,
    ms: i32,
    ohlcv: [i64; 5],
    plan: Example,
}

#[derive(Serialize)]
pub(super) struct Origin {
    row: usize,
    day: i32,
    contract: String,
    ms: i32,
    ohlcv: [i64; 5],
    proxy: [i64; 4],
    rank: usize, // 0 for unconditional draws
    distance2: Option<i32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    search: Option<Decision>,
    #[serde(skip_serializing_if = "Option::is_none")]
    participation_bps: Option<i64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    session: Option<calendar::Target>,
}

#[derive(Deserialize)]
struct Check {
    x: Vec<f32>,
    indices: [usize; K],
    distance: [i32; K],
    #[serde(default)]
    lines: Vec<[f32; 3]>,
    #[serde(default)]
    ranked: Vec<usize>,
    #[serde(default)]
    cost: Vec<i32>,
}

#[derive(Deserialize)]
struct Head {
    seconds: usize,
    center: [f64; D],
    multiplier: [f64; D],
    centers: Vec<Key>,
    labels: Vec<usize>,
    #[serde(default)]
    keys: Vec<Key>,
    #[serde(default)]
    cases: Vec<Case>,
    #[serde(default)]
    root_ids: Vec<usize>,
    #[serde(default)]
    count: usize,
    #[serde(skip)]
    children: Vec<[usize; 6]>,
    checks: [Check; 4],
    #[serde(skip)]
    buckets: Vec<Vec<Point>>,
    #[serde(default)]
    next: Vec<Option<usize>>,
    #[serde(default)]
    turnover: [f64; 3],
    #[serde(skip)]
    curves: Vec<u8>,
    #[serde(skip)]
    roots: usize,
}

struct Point {
    index: usize,
    day: i32,
    key: Key,
}

fn project(x: &[f32; 176]) -> [f64; D] {
    // Keep the accumulation order of retrieval_book.project.
    let v = |j: usize| f64::from(x[j]);
    let avg = |i: usize, n: usize| (0..n).map(|j| v(i + j * 10)).sum::<f64>() / n as f64;
    let sign = |i| i32::from(v(i) > 0.) - i32::from(v(i) < 0.);
    [
        v(3),
        avg(3, 6),
        avg(63, 4),
        v(1),
        avg(1, 6),
        avg(61, 4),
        v(0),
        v(10),
        v(20),
        v(160),
        v(162),
        v(164),
        v(166),
        v(2),
        v(12),
        v(22),
        v(3) - v(13),
        v(13) - v(23),
        v(3) - v(53),
        v(4),
        v(8),
        v(38),
        v(88),
        f64::from(sign(0) + sign(10) + sign(20)),
    ]
}

fn distance(a: &Key, b: &Key) -> i32 {
    // Inputs are bounded. Even 24 * (2 * 384)^2 fits i32.
    a.iter().zip(b).map(|(x, y)| (x - y) * (x - y)).sum()
}

fn insert<const N: usize>(best: &mut [Hit; N], hit: Hit) {
    if hit >= best[N - 1] {
        return;
    }
    let slot = best
        .iter()
        .position(|&(_, _, d)| d == hit.2)
        .unwrap_or(N - 1);
    if hit < best[slot] {
        let p = best[..slot].partition_point(|&h| h < hit);
        best.copy_within(p..slot, p + 1);
        best[p] = hit;
    }
}

impl Head {
    fn key(&self, x: &[f32; 176]) -> Key {
        let y = project(x);
        std::array::from_fn(|j| {
            ((y[j] - self.center[j]) * self.multiplier[j])
                .round_ties_even()
                .clamp(-384., 384.) as i32
        })
    }

    fn find<const N: usize>(&self, key: &Key) -> [Hit; N] {
        let mut two = [(i32::MAX, usize::MAX); 2];
        for (i, c) in self.centers.iter().enumerate() {
            let candidate = (distance(c, key), i);
            if candidate < two[0] {
                two = [candidate, two[0]];
            } else if candidate < two[1] {
                two[1] = candidate;
            }
        }
        let mut best = [EMPTY; N];
        let scan = |b: &[Point], best: &mut [Hit; N]| {
            for p in b {
                let d = distance(key, &p.key);
                if d <= best[N - 1].0 {
                    insert(best, (d, p.index, p.day));
                }
            }
        };
        for (_, i) in two {
            scan(&self.buckets[i], &mut best);
        }
        if best[K - 1] == EMPTY {
            for b in &self.buckets {
                scan(b, &mut best);
            }
        }
        best
    }

    fn prepare(&mut self, length: usize, code: &str, version: usize) -> Result<()> {
        let extended = version >= 2;
        self.roots = self.labels.len();
        ensure!(
            self.seconds == length / 2
                && (K..=16384).contains(&self.roots)
                && self.cases.len() >= self.roots
                && (version == 3 || self.cases.len() <= self.roots * if extended { 4 } else { 1 })
                && (2..=128).contains(&self.centers.len())
                && self.keys.len() == self.cases.len()
                && self.labels.iter().all(|&i| i < self.centers.len())
                && self.center.iter().all(|n| n.is_finite())
                && self.multiplier.iter().all(|&m| m.is_finite() && m > 0.)
                && self
                    .keys
                    .iter()
                    .chain(&self.centers)
                    .flatten()
                    .all(|x| (-CAP..=CAP).contains(x)),
            "invalid retrieval index"
        );
        self.buckets = (0..self.centers.len()).map(|_| Vec::new()).collect();
        let mut dates = std::collections::BTreeSet::new();
        if version < 3 {
            ensure!(
                self.root_ids.is_empty() && self.count == 0,
                "unexpected row map"
            );
            self.root_ids.extend(0..self.roots);
        }
        ensure!(
            self.root_ids.len() == self.roots
                && self.root_ids.windows(2).all(|v| v[0] < v[1])
                && self.root_ids[self.roots - 1] < self.cases.len(),
            "invalid root map"
        );
        for (i, e) in self.cases.iter().enumerate() {
            let [o, h, l, c, v] = e.ohlcv;
            let raw = &e.plan.raw;
            ensure!(
                (20260101..20261001).contains(&e.day)
                    && (0..86400000).contains(&e.ms)
                    && e.contract
                        .strip_prefix(code)
                        .is_some_and(|m| m.len() == 4 && m.bytes().all(|b| b.is_ascii_digit()))
                    && (i == 0 || i == self.roots || self.cases[i - 1].row < e.row)
                    && [o, h, l, c].iter().all(|p| (1..10_000_000).contains(p))
                    && l <= o.min(c)
                    && h >= o.max(c)
                    && e.plan.valid(length)
                    && h - o + 1 == raw[16]
                    && o - l + 1 == raw[17]
                    && (0..4).map(|k| raw[k * 4] + raw[k * 4 + 1]).sum::<i64>() == v,
                "invalid source case {i} on {length} clock"
            );
        }
        for (&i, &bucket) in self.root_ids.iter().zip(&self.labels) {
            let e = &self.cases[i];
            dates.insert(e.day);
            self.buckets[bucket].push(Point {
                index: i,
                day: e.day,
                key: self.keys[i],
            });
        }
        ensure!(dates.len() >= K, "not enough prior dates");
        if !extended {
            self.keys = Vec::new();
        }
        self.labels = Vec::new();
        for check in &self.checks {
            let hits = self.find::<K>(&self.key(check.x.as_slice().try_into()?));
            ensure!(
                hits.map(|h| h.1) == check.indices && hits.map(|h| h.0) == check.distance,
                "retrieval mismatch on {length} clock"
            );
        }
        Ok(())
    }
}

#[derive(Deserialize)]
pub(in super::super::super) struct Cases {
    code: String,
    snapshot: String,
    version: usize,
    split: i32,
    heads: [Head; 4],
    #[serde(skip)]
    pub(super) sessions: Option<calendar::Sessions>,
}

impl Cases {
    pub(in super::super::super) fn load(dir: &Path, code: &str) -> Result<Self> {
        let mut m: Self = serde_json::from_slice(&fs::read(dir.join(format!("{code}.json")))?)?;
        ensure!(
            m.code == code
                && (1..=3).contains(&m.version)
                && m.split == 20261001
                && m.snapshot == "causal-main-20261108-v1",
            "wrong case library"
        );
        for (i, head) in m.heads.iter_mut().enumerate() {
            if m.version == 3 {
                head.read_rows(dir, code, i)?;
            }
            head.prepare(LENGTH[i], code, m.version)?;
            if m.version >= 2 {
                head.load_curves(dir, code)?;
            }
        }
        if m.version == 3 {
            m.connect()?;
            m.sessions = calendar::Sessions::read(dir, code)?;
        }
        Ok(m)
    }

    pub(super) fn linked(&self) -> bool {
        self.version == 3
    }

    pub(super) fn extended(&self) -> bool {
        self.version >= 2
    }

    pub(super) fn example(&self, i: usize, draw: &Draw) -> &Example {
        &self.heads[i].cases[draw.index].plan
    }

    // No simulation paths or selected cases enter the fitted scale.
    pub(super) fn prepare_quantiles(&self) {
        self.sessions.as_ref().unwrap().calibrate(|| {
            (0..self.heads[3].cases.len())
                .flat_map(|row| self.parent_minutes(row))
                .collect()
        });
    }

    // Preserve the actual order of the thirty one-minute prints without
    // importing their prices. Only a committed row may supply a live profile.
    pub(super) fn parent_minutes(&self, row: usize) -> [i64; 30] {
        let five = self.heads[3].children[row];
        std::array::from_fn(|t| {
            let minute = self.heads[2].children[five[t / 5]][t % 5];
            self.heads[1].cases[minute].ohlcv[4]
        })
    }

    pub(super) fn origin(&self, i: usize, draw: &Draw) -> Origin {
        let x = &self.heads[i].cases[draw.index];
        Origin {
            row: x.row,
            day: x.day,
            contract: x.contract.clone(),
            ms: x.ms,
            ohlcv: x.ohlcv,
            proxy: draw.amount,
            rank: draw.group,
            distance2: (draw.group > 0 || draw.search.is_some()).then_some(draw.distance2),
            search: draw.search,
            participation_bps: draw.participation_bps,
            session: draw.session,
        }
    }

    pub(super) fn sample(
        &self,
        i: usize,
        windows: &[Window; 4],
        rng: &mut ChaCha8Rng,
        search: Search,
        cursors: &mut [Cursor; 4],
        step: usize,
    ) -> Draw {
        // One packet per clock as in the network branch, including prehistory.
        let (bits, seed): (u32, u64) = rng.gen();
        let w = &windows[i];
        let head = &self.heads[i];
        let mut pick = Draw {
            seed,
            index: head.root_ids[((u64::from(bits) * head.roots as u64) >> 32) as usize],
            ..Default::default()
        };
        if w.count >= WARM {
            let x = w.features();
            if !search.random {
                let rank = bits as usize % K;
                let key = head.key(&x);
                if let Some(mode) = search.history {
                    // Give all variants the identical 156-half-hour warm-up.
                    let coupling = search.coupling.filter(|_| windows[3].count >= WARM);
                    let linked = coupling.filter(|&c| c != Coupling::Volume);
                    let scope = linked.and_then(|policy| {
                        let parent = self.heads.get(i + 1)?;
                        let offset = (step % LENGTH[i + 1]) / LENGTH[i];
                        trajectory::Scope::new(policy, parent, &cursors[i + 1], offset)
                    });
                    let query = trajectory::Query {
                        key: &key,
                        w,
                        rank,
                        mode,
                        scope,
                        linked: linked.is_some(),
                    };
                    head.choose(query, &mut cursors[i], &mut pick);
                    if search.participation == Some(Participation::Relative) {
                        let mut scale =
                            trajectory::relative_scale(&key, &head.keys[pick.index], head.turnover);
                        if coupling == Some(Coupling::Volume) {
                            let (row, bps) = if i == 3 {
                                (pick.index, scale)
                            } else {
                                let (parent, bps) = cursors[i + 1].activity;
                                let offset = (step % LENGTH[i + 1]) / LENGTH[i];
                                (self.heads[i + 1].children[parent][offset], bps)
                            };
                            cursors[i].activity = (row, bps);
                            let v = head.cases[row].ohlcv[4];
                            scale = trajectory::activity_scale(
                                scale,
                                head.cases[pick.index].ohlcv[4],
                                v,
                                bps,
                            );
                            pick.search.as_mut().unwrap().activity = Some([row as i64, v, bps]);
                        }
                        pick.participation_bps = Some(scale);
                    }
                } else {
                    let (d, index, _) = head.find::<K>(&key)[rank];
                    pick.index = index;
                    pick.distance2 = d;
                    pick.group = rank + 1;
                }
            }
            pick.signal = [x[168], x[170], x[174], pick.group as f32];
        }
        if search.participation == Some(Participation::Pulse) {
            pick.participation_bps = Some(windows[0].pulse_scale());
        }
        let e = self.example(i, &pick);
        pick.atr20 = if w.count < WARM {
            e.atr20
        } else {
            w.atr20.max(20)
        };
        pick.amount = std::array::from_fn(|s| (0..4).map(|q| e.raw[4 * q + s]).sum());
        pick
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unique_dates_replaced_in_order_and_ties_break_by_row() {
        let points = [
            (8, 3, 3),
            (6, 4, 3),
            (2, 1, 5),
            (1, 9, 7),
            (2, 0, 5),
            (3, 2, 3),
            (3, 6, 6),
            (22, 7, 9),
            (14, 11, 4),
            (9, 12, 8),
            (18, 8, 1),
            (0, 16, 10),
            (11, 10, 2),
        ];
        for reverse in [false, true] {
            let mut top = [EMPTY; K];
            for i in 0..points.len() {
                insert(
                    &mut top,
                    points[if reverse { points.len() - i - 1 } else { i }],
                );
            }
            assert_eq!(
                top,
                [
                    (0, 16, 10),
                    (1, 9, 7),
                    (2, 0, 5),
                    (3, 2, 3),
                    (3, 6, 6),
                    (9, 12, 8),
                    (11, 10, 2),
                    (14, 11, 4)
                ]
            );
        }
    }

    #[test]
    fn projection_uses_closed_features_in_order() {
        let x = std::array::from_fn(|i| i as f32);
        assert_eq!(
            project(&x),
            [
                3., 28., 78., 1., 26., 76., 0., 10., 20., 160., 162., 164., 166., 2., 12., 22.,
                -10., -10., -50., 4., 8., 38., 88., 2.
            ]
        );
    }
}
