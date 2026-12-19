//! Shared market participation from actual pre-split minute volumes.
//! No prices, imbalance, order directions or execution outcomes in this bank.
use super::*;
use std::sync::OnceLock;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum VolumeClock {
    Aligned,  // a complete sample hour, as in the shape benchmark
    Rolling,  // whole recorded sessions, starting at a random minute
    Parent,   // take the selected half-hour's exact thirty minute volumes
    Quantile, // same parent order, volumes by within-product training percentile
    Sampled,  // random complete 30m block, a control for Matched
    Matched,  // best shape match among sixteen pre-split volume blocks
}

#[derive(Deserialize)]
struct Segment {
    day: i32,
    contract: String,
    minute: i32,
    volume: Vec<i64>,
}

#[derive(Deserialize)]
pub(super) struct Sessions {
    code: String,
    split: i32,
    segments: Vec<Segment>,
    #[serde(skip)]
    hours: Vec<(usize, usize)>,
    #[serde(skip)]
    minutes: usize,
    #[serde(skip)]
    median: i64,
    #[serde(skip)]
    ranks: OnceLock<Vec<(i64, i64)>>,
}

// A source lot count can appear in many overlapping half-hours. Give
// equal counts their shared midrank, and choose an observed training
// volume at that percentile. Never convert an empty minute into a trade.
fn rank_map(mut source: Vec<i64>, mut target: Vec<i64>) -> Vec<(i64, i64)> {
    source.sort_unstable();
    target.sort_unstable();
    let mut ranks = Vec::new();
    let n = source.len();
    let mut i = 0;
    while i < n {
        let count = source[i];
        let mut j = i + 1;
        while j < n && source[j] == count {
            j += 1;
        }
        let k = ((i + j) as u128 * target.len() as u128 / (2 * n) as u128) as usize;
        ranks.push((count, if count == 0 { 0 } else { target[k] }));
        i = j;
    }
    ranks
}

impl Sessions {
    // Built once per product, only when the quantile variant is requested.
    pub(super) fn calibrate(&self, eligible: impl FnOnce() -> Vec<i64>) {
        self.ranks.get_or_init(|| {
            let target = self
                .segments
                .iter()
                .flat_map(|s| s.volume.iter().copied())
                .collect();
            rank_map(eligible(), target)
        });
    }

    fn profile(&self, source: [i64; 30], calibrated: bool) -> [i64; 30] {
        if !calibrated {
            return source;
        }
        let table = self.ranks.get().expect("fit the volume scale before use");
        source.map(|v| {
            table[table
                .binary_search_by_key(&v, |row| row.0)
                .expect("volume from same parent library")]
            .1
        })
    }

    pub(super) fn read(dir: &Path, code: &str) -> Result<Option<Self>> {
        let path = dir.join(format!("{code}.sessions.json"));
        if !path.try_exists()? {
            return Ok(None);
        }
        let mut data: Self = serde_json::from_slice(&fs::read(&path)?)?;
        ensure!(
            data.code == code && data.split == 20261001 && !data.segments.is_empty(),
            "wrong market calendar"
        );
        for (i, s) in data.segments.iter().enumerate() {
            ensure!(
                (20260101..data.split).contains(&s.day)
                    && (60..=1440).contains(&s.volume.len())
                    && (0..1440).contains(&s.minute)
                    && s.minute + s.volume.len() as i32 <= 1440
                    && s.contract
                        .strip_prefix(code)
                        .is_some_and(|suffix| suffix.len() == 4
                            && suffix.bytes().all(|b| b.is_ascii_digit()))
                    && s.volume.iter().all(|v| (0..100_000_000).contains(v)),
                "invalid session {i}"
            );
            for j in 0..s.volume.len() / 60 {
                data.hours.push((i, 60 * j));
            }
            data.minutes += s.volume.len();
        }
        let mut lots = Vec::with_capacity(data.minutes);
        for segment in &data.segments {
            lots.extend_from_slice(&segment.volume);
        }
        data.median = *lots.select_nth_unstable(data.minutes / 2).1;
        Ok(Some(data))
    }
}

#[derive(Clone)]
pub(super) struct Calendar {
    clock: VolumeClock,
    burst_pct: u16,
    excess_only: bool,
    supply_pct: u8,
    rng: ChaCha8Rng,
    // Exactly thirty planned minutes. The 30m cohort must never peek at
    // upcoming simulated prices when it allocates its released quantities.
    plan: [(usize, usize); 30],
    next: Option<(usize, usize, usize)>,
    inherited: Option<[i64; 30]>,
    pool_start: Option<usize>,
}

#[derive(Clone, Copy, Serialize)]
pub(super) struct Target {
    // For Parent this is the selected historical 30m row, not a session id.
    segment: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    pool_start: Option<usize>,
    #[serde(skip)]
    inherited: bool,
    #[serde(skip)]
    calibrated: bool,
    offset: usize,
    following: Option<usize>,
    volume: i64,
    adjusted: i64,
    #[serde(skip)]
    burst_pct: u16,
    #[serde(skip)]
    excess_only: bool,
    #[serde(skip)]
    pacing: f64,
    local_bps: i64,
    pub(super) passive_bps: i64,
}

// A sensitivity test for participation lost to allocation caps and
// voluntary matching. Add only on the excess over a typical minute.
// Sum *after* this operation, so every clock sees the same total.
fn activity(volume: i64, median: i64, pct: u16) -> i64 {
    volume + ((volume - median).max(0) * i64::from(pct) + 50) / 100
}

// L1 distance between the thirty within-block volume shares. Integer
// millionths make the tie-breaking exactly reproducible in the audit.
fn volume_shape(lots: &[i64]) -> [i64; 30] {
    let total = lots.iter().sum::<i64>().max(1);
    std::array::from_fn(|i| (1_000_000 * lots[i] + total / 2) / total)
}

fn match_shape(book: &Sessions, first: usize, profile: &[i64; 30]) -> usize {
    let target = volume_shape(profile);
    let n = 2 * book.hours.len();
    let size = n.min(16);
    (0..size)
        .map(|k| (first + k * n / size) % n)
        .min_by_key(|&idx| {
            let (s, start) = book.hours[idx / 2];
            let t = start + 30 * (idx % 2);
            let candidate = volume_shape(&book.segments[s].volume[t..t + 30]);
            (0..30)
                .map(|i| (target[i] - candidate[i]).abs())
                .sum::<i64>()
        })
        .unwrap()
}

impl Calendar {
    pub(super) fn new(
        clock: VolumeClock,
        seed: u64,
        burst_pct: u16,
        excess_only: bool,
        supply_pct: u8,
    ) -> Self {
        Self {
            clock,
            burst_pct,
            excess_only,
            supply_pct,
            rng: ChaCha8Rng::seed_from_u64(seed ^ 0x947fe3370b6732ea),
            plan: [(0, 0); 30],
            next: None,
            inherited: None,
            pool_start: None,
        }
    }

    pub(super) fn begin(&mut self, book: &Sessions, row: usize, load: impl FnOnce() -> [i64; 30]) {
        match self.clock {
            VolumeClock::Parent | VolumeClock::Quantile => {
                self.inherited = Some(book.profile(load(), self.clock == VolumeClock::Quantile));
                self.plan = std::array::from_fn(|t| (row, t));
            }
            VolumeClock::Sampled | VolumeClock::Matched => {
                let first = self.rng.gen_range(0..2 * book.hours.len());
                self.pool_start = Some(first);
                let idx = if self.clock == VolumeClock::Matched {
                    match_shape(book, first, &load())
                } else {
                    first
                };
                let (s, start) = book.hours[idx / 2];
                self.plan = std::array::from_fn(|t| (s, start + 30 * (idx % 2) + t));
            }
            _ => self.refresh(book),
        }
    }

    fn refresh(&mut self, book: &Sessions) {
        for destination in &mut self.plan {
            let (k, j, stop) = match self.next {
                Some((k, j, stop)) if j < stop => (k, j, stop),
                _ if self.clock == VolumeClock::Aligned => {
                    let (k, j) = book.hours[self.rng.gen_range(0..book.hours.len())];
                    (k, j, j + 60)
                }
                None => {
                    // Sample the first position by minute, not by segment.
                    let mut j = self.rng.gen_range(0..book.minutes);
                    let mut k = 0;
                    while j >= book.segments[k].volume.len() {
                        j -= book.segments[k].volume.len();
                        k += 1;
                    }
                    (k, j, book.segments[k].volume.len())
                }
                _ => {
                    let k = self.rng.gen_range(0..book.segments.len());
                    (k, 0, book.segments[k].volume.len())
                }
            };
            *destination = (k, j);
            self.next = Some((k, j + 1, stop));
        }
    }

    pub(super) fn apply(&self, book: &Sessions, i: usize, minute: usize, draw: &mut Draw) {
        let len = (LENGTH[i] / 120).max(1);
        let (segment, offset) = self.plan[minute];
        let left = if self.inherited.is_some() {
            30
        } else {
            book.segments[segment].volume.len()
        } - offset;
        let following = (left < len).then(|| self.plan[minute + left].0);
        let (mut volume, mut adjusted) = (0, 0);
        for &(d, m) in &self.plan[minute..minute + len] {
            let lots = match &self.inherited {
                Some(block) => block[m],
                None => book.segments[d].volume[m],
            };
            volume += lots;
            adjusted += activity(
                lots,
                if self.excess_only {
                    2 * book.median
                } else {
                    book.median
                },
                self.burst_pct,
            );
        }
        let local_bps = draw.participation_bps.unwrap();
        let local = (draw.amount[0] + draw.amount[1]) * if i == 0 { 6 } else { 1 };
        // Either mix into every plan, or keep the local plan intact and
        // add lots only for observed session volume above twice its median.
        // In both cases a zero-sized side stays zero.
        let bps = if local == 0 {
            local_bps
        } else if self.excess_only {
            local_bps + (10_000 * (adjusted - volume) + local / 2) / local
        } else {
            (local * local_bps + 30_000 * adjusted + 2 * local) / (4 * local)
        }
        .clamp(2500, if self.burst_pct == 0 { 80_000 } else { 240_000 });
        draw.participation_bps = Some(bps);
        let pct = i64::from(self.supply_pct);
        let passive_bps = ((100 - pct) * local_bps + pct * bps + 50) / 100;
        draw.session = Some(Target {
            segment,
            inherited: self.inherited.is_some(),
            calibrated: self.clock == VolumeClock::Quantile,
            pool_start: self.pool_start,
            offset,
            following,
            volume,
            adjusted,
            burst_pct: self.burst_pct,
            excess_only: self.excess_only,
            pacing: if self.excess_only {
                (bps - local_bps) as f64 / local_bps as f64
            } else {
                3.
            },
            local_bps,
            passive_bps,
        });
    }
}

impl Target {
    pub(super) fn display_scale(self, active: i64, pct: u8) -> i64 {
        let percent = i64::from(pct);
        ((100 - percent) * self.local_bps + percent * active + 50) / 100
    }

    pub(super) fn rephase(
        self,
        book: &Sessions,
        i: usize,
        schedule: &mut Schedule,
        load: impl FnOnce(usize) -> [i64; 30],
    ) {
        if i < 2 || self.volume == 0 {
            return;
        }
        let n = LENGTH[i] / 120;
        let mut volumes = [0; 30];
        // A paired branch reuses the source from its frozen task, even
        // when subsequent prices would have produced a different selection.
        let parent;
        let first = if self.inherited {
            parent = book.profile(load(self.segment), self.calibrated);
            &parent[self.offset..]
        } else {
            &book.segments[self.segment].volume[self.offset..]
        };
        let used = n.min(first.len());
        volumes[..used].copy_from_slice(&first[..used]);
        if let Some(next) = self.following {
            volumes[used..n].copy_from_slice(&book.segments[next].volume[..n - used]);
        }
        for v in &mut volumes[..n] {
            *v = if self.excess_only {
                activity(*v, 2 * book.median, self.burst_pct) - *v
            } else {
                activity(*v, book.median, self.burst_pct)
            };
        }
        schedule.rephase(&volumes[..n], self.pacing);
    }
}

impl Schedule {
    // A common burst changes the timing of the 5m and 30m deadlines. Keep
    // the size, direction, absolute price limits and optional ladder intact.
    // Blend each original release with its share of the historical minute,
    // then renormalize on each side. Retries have weight zero throughout.
    fn rephase(&mut self, volumes: &[i64], pacing: f64) {
        let mut original = [0; 30];
        let mut prev = [0, 0];
        for &[half, s, q] in &self.ioc {
            let s = s as usize;
            original[half as usize / 120] += q - prev[s];
            prev[s] = q;
        }
        let gross = prev[0] + prev[1];
        let volume = volumes.iter().sum::<i64>();
        if gross == 0 || volume == 0 {
            return;
        }
        let weights: [f64; 30] = std::array::from_fn(|j| {
            if original[j] == 0 {
                0.
            } else {
                1. + pacing
                    * (volumes[j] as f64 / volume as f64)
                    * (gross as f64 / original[j] as f64)
            }
        });
        let mut norm = [0.; 2];
        prev = [0; 2];
        for &[half, s, q] in &self.ioc {
            let s = s as usize;
            norm[s] += weights[half as usize / 120] * (q - prev[s]) as f64;
            prev[s] = q;
        }
        self.fast = [[0; 2]; 4];
        let mut sum = [0.; 2];
        let mut issued = [0; 2];
        prev = [0; 2];
        for [at, s, q] in &mut self.ioc {
            let s = *s as usize;
            let t = *at as usize;
            if self.total[s] == 0 {
                continue;
            }
            sum[s] += weights[t / 120] * (*q - prev[s]) as f64;
            prev[s] = *q;
            *q = (self.total[s] as f64 * sum[s] / norm[s]).round() as i64;
            self.fast[t / (30 * volumes.len())][s] += *q - issued[s];
            issued[s] = *q;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn bank() -> Sessions {
        Sessions {
            code: "v".into(),
            split: 20261001,
            minutes: 128,
            median: 32,
            ranks: OnceLock::new(),
            hours: vec![(0, 0), (1, 0)],
            segments: [60, 68]
                .into_iter()
                .map(|n| Segment {
                    day: 20260403,
                    minute: 900,
                    contract: "v2605".into(),
                    volume: (1..=n).collect(),
                })
                .collect(),
        }
    }
    #[test]
    fn projected_volumes_are_available_for_a_whole_fixed_plan() {
        let book = bank();
        for clock in [VolumeClock::Aligned, VolumeClock::Rolling] {
            let mut cursor = Calendar::new(clock, 123, 75, false, 100);
            for k in 0..48 {
                cursor.refresh(&book);
                if clock == VolumeClock::Aligned {
                    assert_eq!(cursor.plan[0].1, k % 2 * 30);
                }
                for i in 0..4 {
                    let len = (LENGTH[i] / 120).max(1);
                    for t in (0..30).step_by(len) {
                        let mut d = Draw {
                            participation_bps: Some(10000),
                            amount: [10; 4],
                            ..Default::default()
                        };
                        cursor.apply(&book, i, t, &mut d);
                        let fixed = d.session.unwrap();
                        let first = &book.segments[fixed.segment].volume[fixed.offset..];
                        let next = fixed
                            .following
                            .map(|j| &book.segments[j].volume[..])
                            .unwrap_or_default();
                        assert_eq!(
                            first.iter().chain(next).take(len).sum::<i64>(),
                            fixed.volume
                        );
                        let projected = first
                            .iter()
                            .chain(next)
                            .take(len)
                            .map(|&v| v + ((v - 32).max(0) * 3 + 2) / 4)
                            .sum::<i64>();
                        assert_eq!(fixed.adjusted, projected);
                        assert_eq!(d.amount, [10; 4]);
                    }
                }
            }
        }
    }
    #[test]
    fn ordinary_minutes_stay_local_and_slow_stock_can_lag() {
        let mut book = bank();
        book.median = 10;
        let mut cursor = Calendar::new(VolumeClock::Aligned, 123, 100, true, 25);
        cursor.refresh(&book);
        let mut d = Draw {
            participation_bps: Some(12_000),
            amount: [3, 7, 5, 0],
            ..Default::default()
        };
        cursor.apply(&book, 1, 8, &mut d);
        assert_eq!(d.participation_bps, Some(12_000));
        assert_eq!(d.session.unwrap().passive_bps, 12_000);
        cursor.apply(&book, 1, 29, &mut d);
        assert_eq!(d.participation_bps, Some(22_000));
        let target = d.session.unwrap();
        assert_eq!(target.passive_bps, 14_500);
        assert_eq!(target.display_scale(22_000, 0), 12_000);
        assert_eq!(target.display_scale(22_000, 25), 14_500);
        assert_eq!(target.display_scale(22_000, 100), 22_000);
        assert_eq!(d.amount, [3, 7, 5, 0]);
    }

    #[test]
    fn own_historical_half_hour_has_exact_child_timing() {
        let book = bank();
        let mut cal = Calendar::new(VolumeClock::Parent, 42, 150, true, 100);
        let selected = std::array::from_fn(|t| if t == 28 { 164 } else { 4 });
        cal.begin(&book, 981, || selected);
        for (i, t, lots, extra) in [
            (3, 0, 280, 150),
            (2, 25, 180, 150),
            (1, 28, 164, 150),
            (0, 27, 4, 0),
        ] {
            let mut draw = Draw {
                participation_bps: Some(10_000),
                amount: [20; 4],
                ..Default::default()
            };
            cal.apply(&book, i, t, &mut draw);
            let s = draw.session.unwrap();
            assert_eq!((s.segment, s.offset, s.following), (981, t, None));
            assert!(s.inherited);
            assert_eq!((s.volume, s.adjusted), (lots, lots + extra));
        }
    }

    #[test]
    fn map_training_ranks_once_and_keep_repeated_or_empty_minutes() {
        assert_eq!(
            rank_map(vec![2, 0, 4, 2], vec![60, 50, 40, 30, 20, 10, 70, 80]),
            vec![(0, 0), (2, 50), (4, 80)]
        );
        let book = bank();
        let profile = std::array::from_fn(|i| if i == 9 { 100 } else { 5 });
        book.calibrate(|| profile.to_vec());
        book.calibrate(|| panic!("already fit"));
        let mut cal = Calendar::new(VolumeClock::Quantile, 9, 150, true, 100);
        cal.begin(&book, 31, || profile);
        let mapped = book.profile(profile, true);
        assert_eq!(book.profile(profile, false), profile);
        assert_eq!((mapped[0], mapped[9]), (31, 66));
        for (i, j, volume) in [(3, 0, 965), (2, 5, 190), (1, 9, 66), (0, 9, 66)] {
            let mut d = Draw {
                participation_bps: Some(10_000),
                amount: [100; 4],
                ..Default::default()
            };
            cal.apply(&book, i, j, &mut d);
            let s = d.session.unwrap();
            assert_eq!((s.segment, s.offset), (31, j));
            assert_eq!((s.volume, s.adjusted), (volume, volume + 3));
            assert!(s.inherited && s.calibrated);
        }
    }

    #[test]
    fn condition_on_relative_shape_only_and_keep_control_draw() {
        let mut book = bank();
        book.segments[0].volume[4] = 1000;
        let form = std::array::from_fn(|k| book.segments[0].volume[k] * 3);
        for start in 0..4 {
            assert_eq!(match_shape(&book, start, &form), 0);
        }
        let mut matched = Calendar::new(VolumeClock::Matched, 9, 0, false, 0);
        let mut random = Calendar::new(VolumeClock::Sampled, 9, 0, false, 0);
        for _ in 0..10 {
            matched.begin(&book, 200, || form);
            random.begin(&book, 941, || panic!("independent control used a label"));
            assert_eq!(matched.pool_start, random.pool_start);
            assert_eq!(matched.plan[29], (0, 29));
            let first = random.pool_start.unwrap();
            assert_eq!(random.plan[0], (first / 2, first % 2 * 30));
        }
    }

    #[test]
    fn bursts_cannot_add_lots_or_turn_retries_into_extra_demand() {
        let mut p = Schedule {
            total: [10, 8, 12, 13],
            ioc: vec![
                [1, 0, 3],
                [2, 1, 4],
                [122, 0, 10],
                [123, 1, 8],
                [598, 0, 10],
                [599, 1, 8],
            ],
            ..Default::default()
        };
        let original = p.clone();
        p.rephase(&[110, 1, 2, 0, 4], 3.);
        assert_eq!(p.total, original.total);
        assert_eq!(p.slow, original.slow);
        assert!(p.ioc[0][2] > 3 && p.ioc[1][2] > 4);
        assert_eq!(&p.ioc[2..], &original.ioc[2..]);
        for (s, n) in [10, 8].into_iter().enumerate() {
            assert_eq!(p.fast.iter().map(|r| r[s]).sum::<i64>(), n);
        }
    }
}
