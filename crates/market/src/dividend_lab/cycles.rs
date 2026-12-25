//! Common demand, sector rotation, and persistent company surprises.
//! These change the underlying per-share income, never orders or prices.
//! All draws have separate streams and are hidden until post-run export.
use bot_api::Tick;
use rand::{Rng, SeedableRng};
use rand_chacha::ChaCha8Rng;
use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Copy, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct EarningsCycles {
    pub period: Tick,
    pub closed: Tick,
}

const MARKET: i32 = 24;
const ROTATION: i32 = 20;
const COMPANY: i32 = 18;
pub(super) const BOUND: i32 = MARKET + ROTATION + COMPANY;

#[derive(Debug, Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
enum Shape {
    Accelerate,
    Decelerate,
    Level,
}

#[derive(Debug, Clone, Copy, Serialize)]
struct Leg {
    start: Tick,
    end: Tick,
    from: i32,
    to: i32,
    shape: Shape,
}

impl Leg {
    fn value(self, t: Tick, n: i64) -> i64 {
        let d = i128::from(self.end - self.start);
        let x = i128::from(t - self.start);
        let f = match self.shape {
            Shape::Accelerate => x * x,
            Shape::Decelerate => x * (2 * d - x),
            Shape::Level => 0,
        };
        i64::from(self.from) * n
            + (i128::from(self.to - self.from) * i128::from(n) * f / (d * d)) as i64
    }
}

#[derive(Serialize)]
pub(super) struct Factors {
    market: Vec<Leg>,
    rotation: Vec<Leg>,
    firms: [Vec<Leg>; 5],
}

fn cycle(seed: u64, ticks: Tick, period: Tick, amplitude: i32, lo: Tick, hi: Tick) -> Vec<Leg> {
    let mut rng = ChaCha8Rng::seed_from_u64(seed);
    let mut legs = Vec::new();
    let (mut start, mut from) = (0, 0);
    while start < ticks {
        let end = start + rng.gen_range(lo * period..=hi * period);
        // A slow build and a fast recovery are both possible. Some turns
        // stay on the same side of normal demand for several legs.
        let to = if rng.gen_bool(0.5) {
            rng.gen_range(amplitude / 3..=amplitude)
        } else {
            -rng.gen_range(amplitude / 3..=amplitude)
        };
        let shape = if rng.gen_bool(0.5) {
            Shape::Accelerate
        } else {
            Shape::Decelerate
        };
        legs.push(Leg {
            start,
            end,
            from,
            to,
            shape,
        });
        start = end;
        from = to;
    }
    legs
}

impl EarningsCycles {
    fn company(self, seed: u64, ticks: Tick) -> Vec<Leg> {
        let mut rng = ChaCha8Rng::seed_from_u64(seed);
        let mut legs = Vec::new();
        let mut level = 0;
        let mut start = 0;
        let mut day = rng.gen_range(0..=2);
        while start < ticks {
            // The new level lasts until a later report, including during
            // market pauses. No account is told the release date or surprise.
            let end = (day + 1) * self.period - self.closed + rng.gen_range(0..=(self.closed / 2));
            legs.push(Leg {
                start,
                end,
                from: level,
                to: level,
                shape: Shape::Level,
            });
            level = rng.gen_range(-COMPANY..=COMPANY);
            start = end;
            day += rng.gen_range(2..=6);
        }
        legs
    }

    pub(super) fn draw(self, seed: u64, ticks: Tick) -> Factors {
        Factors {
            market: cycle(
                seed ^ 0xd367_a92b_6a64_0831,
                ticks,
                self.period,
                MARKET,
                5,
                14,
            ),
            rotation: cycle(
                seed ^ 0xc7b6_ac08_54a3_004d,
                ticks,
                self.period,
                ROTATION,
                2,
                8,
            ),
            firms: std::array::from_fn(|i| {
                self.company(seed ^ 0x6638_15da_fc4b_122a ^ i as u64, ticks)
            }),
        }
    }
}

fn read(legs: &[Leg], t: Tick, n: i64, at: &mut usize) -> i64 {
    while t >= legs[*at].end {
        *at += 1;
    }
    legs[*at].value(t, n)
}

impl Factors {
    // Sequential during timeline construction only. S1/S2 and S3/S4 are
    // opposing industries. S5 has no rotation exposure, only the common cycle.
    pub(super) fn offsets(&self, t: Tick, n: i64, cursor: &mut [usize; 7]) -> [i64; 5] {
        let market = read(&self.market, t, n, &mut cursor[0]);
        let rotation = read(&self.rotation, t, n, &mut cursor[1]);
        std::array::from_fn(|i| {
            market
                + rotation * [1, 1, -1, -1, 0][i]
                + read(&self.firms[i], t, n, &mut cursor[i + 2])
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn common_factors_are_bounded_prefix_stable_and_companies_report_in_the_pause() {
        let s = EarningsCycles {
            period: 600,
            closed: 120,
        };
        let long = s.draw(94, 60_000);
        let short = s.draw(94, 14533);
        for company in &long.firms {
            assert!(company.len() > 8);
            assert!(company
                .iter()
                .skip(1)
                .all(|r| r.start % 600 >= 480 && r.start % 600 <= 540));
        }
        let mut a = [0; 7];
        let mut b = [0; 7];
        assert_eq!(long.offsets(0, 1200, &mut a), [0; 5]);
        for t in 0..60000 {
            let offset = long.offsets(t, 1200, &mut a);
            assert!(offset.iter().all(|x| x.abs() <= 1200 * i64::from(BOUND)));
            if t < 14533 {
                assert_eq!(offset, short.offsets(t, 1200, &mut b));
            }
            let pure: [i64; 5] =
                std::array::from_fn(|i| offset[i] - long.firms[i][a[2 + i]].value(t, 1200));
            assert_eq!(pure[0], pure[1]);
            assert_eq!(pure[2], pure[3]);
            assert_eq!(pure[0] + pure[2], 2 * pure[4]);
        }
    }
}
