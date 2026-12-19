//! Coarse search on past-only keys. Each date contributes at most one
//! candidate, including when its best match sits in the second bucket.
use super::*;
use std::collections::BTreeMap;

// validate_sources restricts dates to 20260101..20261001, at most 900
// distinct integer values. Keep the working set on the stack.
const DAY_LIMIT: usize = 900;
const MISSING: u64 = u64::MAX;

struct Point {
    key: Key,
    root: u16,
    date: u16,
}

impl Point {
    // Unsigned order is precisely (distance, source row, date). Roots
    // are strictly increasing physical indices. The last field only
    // carries the date through selection, as each root has one date.
    fn rank(&self, key: &Key) -> u64 {
        ((distance(key, &self.key) as u64) << 32)
            | (u64::from(self.root) << 16)
            | u64::from(self.date)
    }
}

#[derive(Default)]
pub(super) struct Index {
    buckets: Vec<Vec<Point>>,
    dates: Vec<i32>,
}

impl Index {
    pub(super) fn build(
        count: usize,
        points: impl Iterator<Item = (usize, i32, Key)>,
    ) -> Result<Self> {
        let mut buckets: Vec<_> = (0..count).map(|_| Vec::new()).collect();
        let mut dates = Vec::new();
        let mut slots = BTreeMap::new();
        for (index, (bucket, day, key)) in points.enumerate() {
            let date = *slots.entry(day).or_insert_with(|| {
                dates.push(day);
                dates.len() - 1
            });
            buckets[bucket].push(Point {
                root: u16::try_from(index)?,
                date: u16::try_from(date)?,
                key,
            });
        }
        ensure!(
            (K..=DAY_LIMIT).contains(&dates.len()),
            "invalid distinct date count"
        );
        Ok(Self { buckets, dates })
    }

    fn scan(points: &[Point], key: &Key, nearest: &mut [u64]) {
        for point in points {
            let entry = &mut nearest[usize::from(point.date)];
            *entry = (*entry).min(point.rank(key));
        }
    }

    pub(super) fn find<const N: usize>(
        &self,
        centers: &[Key],
        roots: &[usize],
        key: &Key,
    ) -> [Hit; N] {
        const { assert!(N >= K) };
        let mut two = [(i32::MAX, usize::MAX); 2];
        for (i, c) in centers.iter().enumerate() {
            let candidate = (distance(c, key), i);
            if candidate < two[0] {
                two = [candidate, two[0]];
            } else if candidate < two[1] {
                two[1] = candidate;
            }
        }
        let mut nearest = [MISSING; DAY_LIMIT];
        let daily = &mut nearest[..self.dates.len()];
        for (_, i) in two {
            Self::scan(&self.buckets[i], key, daily);
        }
        // Keep the original fallback threshold (eight distinct dates),
        // even when MACD re-ranking requests up to 24 candidates.
        if daily.iter().filter(|&&v| v != MISSING).take(K).count() < K {
            for bucket in &self.buckets {
                Self::scan(bucket, key, daily);
            }
        }
        if daily.len() > N {
            daily.select_nth_unstable(N);
        }
        let n = daily.len().min(N);
        daily[..n].sort_unstable();
        let mut best = [EMPTY; N];
        for (hit, &value) in best.iter_mut().zip(&daily[..n]) {
            if value == MISSING {
                break;
            }
            let root = (value >> 16) as u16;
            let slot = value as u16;
            *hit = (
                (value >> 32) as i32,
                roots[usize::from(root)],
                self.dates[usize::from(slot)],
            );
        }
        best
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    // Independent insertion algorithm used before the per-date index.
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

    fn compare<const N: usize>(points: &[(usize, i32, Key)], query: Key) -> Result<()> {
        let centers = [[0; D], [1; D], [7; D], [-3; D]];
        let roots: Vec<_> = (0..points.len()).map(|i| 17 * i + 9).collect();
        let index = Index::build(centers.len(), points.iter().copied())?;
        let mut order: Vec<_> = (0..centers.len()).collect();
        order.sort_by_key(|&i| (distance(&centers[i], &query), i));
        let mut expected = [EMPTY; N];
        for (step, &bucket) in order.iter().enumerate() {
            if step == 2 && expected[K - 1] != EMPTY {
                break;
            }
            for (i, &(b, day, x)) in points.iter().enumerate() {
                if b == bucket {
                    insert(&mut expected, (distance(&x, &query), roots[i], day));
                }
            }
        }
        assert_eq!(index.find(&centers, &roots, &query), expected);
        Ok(())
    }

    #[test]
    fn daily_minima_reproduce_two_bucket_selection_and_complete_fallback() -> Result<()> {
        let mut rng = ChaCha8Rng::seed_from_u64(22401);
        for days in [K, 12, 24, 179, DAY_LIMIT] {
            for restricted in [true, false] {
                let points: Vec<_> = (0..days * 9)
                    .map(|i| {
                        let day = i % days;
                        let bucket = if restricted && day >= 4 {
                            2 + i % 2
                        } else {
                            rng.gen_range(0..4)
                        };
                        let x = if i % 4 == 0 {
                            [2; D]
                        } else {
                            std::array::from_fn(|_| rng.gen_range(-CAP..=CAP))
                        };
                        (bucket, 20260101 + day as i32, x)
                    })
                    .collect();
                for query in [[0; D], [-1; D], [-CAP; D], [CAP; D]] {
                    compare::<K>(&points, query)?;
                    compare::<24>(&points, query)?;
                }
            }
        }
        Ok(())
    }
}
