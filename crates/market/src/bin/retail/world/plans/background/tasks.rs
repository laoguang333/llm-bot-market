//! A cohort has two deadline mandates and three optional valuations per side.
//! All quantities, releases, benchmarks and walk-away prices are fixed before
//! its first submission. Only the routing of eligible lots can react.
use super::*;
use execution::{seat, Cross};

const SHORT_WINDOWS: [usize; 4] = [10, 40, 120, 300];

// Cumulative, not per-order, rounding. Two independently rounded children
// must never manufacture a lot, even if every release is a single lot.
fn patient(q: i64, pct: u8) -> i64 {
    (q * i64::from(pct) + 50) / 100
}
fn urgent(q: i64, pct: u8) -> i64 {
    q - patient(q, pct)
}

#[derive(Clone, Copy, Serialize, Debug, PartialEq)]
pub(super) struct Terms {
    pub(super) anchor: i64,
    window: usize,
    timed_pct: u8,
    rush_penalty: [i64; 2],
    timed_penalty: [i64; 2],
}

// Clock x [short windows, timed, near, middle, deep] x
// [mandate, taker, maker, improvement in tick-lots, missed tick-lots].
pub(in super::super) type Outcomes = [[[i64; 5]; 5]; 4];

#[derive(Clone, Default)]
pub(super) struct State {
    rush: [i64; 2],
    timed_ioc: [i64; 2],
    expired: [i64; 2],
    rush_end: usize,
    score: [[i64; 5]; 5],
}

fn inside(side: usize, px: i64, cap: i64) -> i64 {
    if side == 0 {
        px.min(cap)
    } else {
        px.max(cap)
    }
}

impl Schedule {
    pub(super) fn objectives(&mut self, i: usize, anchor: i64, timed_pct: u8) {
        let mut terms = Terms {
            anchor,
            window: SHORT_WINDOWS[i],
            timed_pct,
            rush_penalty: [0; 2],
            timed_penalty: [0; 2],
        };
        for (s, sign) in SIGNS.into_iter().enumerate() {
            // Buying one tick lower earns one point per lot (reverse for
            // sells). At the absolute limit the last lot breaks even vs
            // missing it. The timed order has no catch-up reserve.
            terms.rush_penalty[s] = sign * (self.limit[s] - anchor);
            terms.timed_penalty[s] = sign * (self.prices[s] - anchor);
            // Keep the case's near quote. Two value buyers/sellers will
            // wait for prices at least 0.20 / 0.60 ATR better than arrival.
            let middle = ((self.radius20 + 50) / 100).max(1);
            let far = ((3 * self.radius20 + 50) / 100).max(middle + 1);
            self.prices[2 + s] = (anchor - sign * middle).max(1);
            self.prices[4 + s] = (anchor - sign * far).max(1);
        }
        self.terms = Some(terms);
    }
}

impl Execution {
    fn outstanding(&self, s: usize) -> i64 {
        urgent(self.released[s], self.schedule.terms.unwrap().timed_pct)
            - self.tasks.rush[s]
            - self.tasks.expired[s]
    }
    fn patient_left(&self, w: &World, i: usize, s: usize) -> i64 {
        patient(self.released[s], self.schedule.terms.unwrap().timed_pct)
            - self.tasks.timed_ioc[s]
            - self.used(w, i, 6 + s)
    }

    pub(super) fn pursue(
        &mut self,
        w: &mut World,
        i: usize,
        time: usize,
        scheduled: Option<usize>,
    ) {
        let terms = self.schedule.terms.unwrap();
        let deadline = (time + 1).is_multiple_of(terms.window);
        let first = scheduled.unwrap_or_else(|| {
            let s = (time + self.schedule.first_side) % 2;
            if self.outstanding(s) > 0 {
                s
            } else {
                1 - s
            }
        });
        for s in [first, 1 - first] {
            if s != first && !deadline {
                break;
            }
            let want = self.outstanding(s);
            if want > 0 {
                let ticks = self.schedule.chase.unwrap_or([1; 2])[usize::from(deadline)];
                let hard = inside(s, w.book.last + ticks * SIGNS[s], self.schedule.limit[s]);
                self.task_cross(
                    w,
                    i,
                    Cross {
                        side: s,
                        want,
                        hard,
                        sweep: deadline,
                    },
                );
            }
        }
        // Each group makes its own submissions together. The tape index
        // identifies which of its IOC fills belong to the short mandate.
        self.tasks.rush_end = w.book.tape.len();
        for s in [first, 1 - first] {
            let left = self.patient_left(w, i, s);
            if left <= 0 {
                continue;
            }
            self.route_timed(w, i, time, s, left);
        }
    }

    fn route_timed(&mut self, w: &mut World, i: usize, time: usize, s: usize, mut left: i64) {
        let sign = SIGNS[s];
        let terms = self.schedule.terms.unwrap();
        let full = LENGTH[i];
        let last_chance = time >= full - 2;
        let eager = self.rule == Rule::Eager;
        let other = if s == 0 { Sell } else { Buy };
        let allowance = terms.timed_penalty[s];
        let cap = terms.anchor + sign * allowance;
        // First wait for an improvement, then accept arrival price, then
        // raise the concession to the frozen limit in the last quarter.
        let distance = if eager || last_chance {
            allowance
        } else if 2 * time < full {
            -1
        } else {
            allowance * (4 * time).saturating_sub(3 * full) as i64 / full as i64
        };
        let ticks = self.schedule.chase.unwrap_or([1; 2])[usize::from(last_chance)];
        let hard = inside(
            s,
            w.book.last + ticks * sign,
            terms.anchor + sign * distance,
        );
        let leg = 6 + s;
        if w.book.best(other).is_some_and(|px| sign * (hard - px) >= 0) {
            // Release all reserved lots before crossing. A prior cohort may
            // already have filled this order earlier in this very half-step.
            self.cancel(w, i, leg);
            let taker = w.population + 1 + i;
            let before = w.a[taker].pos;
            self.task_cross(
                w,
                i,
                Cross {
                    side: s,
                    want: left,
                    hard,
                    sweep: last_chance,
                },
            );
            left -= sign * (w.a[taker].pos - before);
        }
        if eager || left <= 0 {
            return;
        }
        #[cfg(test)]
        if time < self.resume_at[leg] && self.used(w, i, leg) >= self.quote[leg].until {
            return;
        }
        let bound = w.book.best(other).map_or(w.book.last, |px| px - sign);
        let px = inside(s, inside(s, bound, w.book.last), cap);
        let filled = self.used(w, i, leg);
        if px <= 0 || (self.quote[leg].until > filled && sign * (px - self.quote[leg].price) <= 0) {
            return;
        }
        self.cancel(w, i, leg);
        let lots = left.min(self.schedule.display[s]);
        w.submit(seat(w, i, leg), sign * lots, px, true, Reason::Normal);
        self.quote[leg] = Quote {
            price: px,
            until: filled + lots,
        };
    }

    pub(super) fn taker_task(&mut self, index: usize, s: usize, lots: i64) -> usize {
        if index < self.tasks.rush_end {
            self.tasks.rush[s] += lots;
            0
        } else {
            self.tasks.timed_ioc[s] += lots;
            1
        }
    }

    pub(super) fn score(&mut self, task: usize, s: usize, signed: i64, price: i64) {
        let benchmark = if task < 2 {
            self.schedule.terms.unwrap().anchor
        } else {
            self.schedule.prices[2 * (task - 2) + s]
        };
        let row = &mut self.tasks.score[task];
        row[1 + usize::from(signed < 0)] += signed.abs();
        row[3] += SIGNS[s] * (benchmark - price) * signed.abs();
    }

    pub(super) fn settle(&mut self, w: &World, i: usize, time: usize, trace: &mut Progress) {
        let terms = self.schedule.terms.unwrap();
        if (time + 1).is_multiple_of(terms.window) {
            for s in 0..2 {
                self.tasks.expired[s] += self.outstanding(s);
            }
        }
        if time + 1 != LENGTH[i] {
            return;
        }
        let rows = &mut trace.outcomes.get_or_insert_with(Default::default)[i];
        for s in 0..2 {
            self.tasks.score[0][0] += urgent(self.schedule.total[s], terms.timed_pct);
            self.tasks.score[0][4] += self.tasks.expired[s] * terms.rush_penalty[s];
            self.tasks.score[1][0] += patient(self.schedule.total[s], terms.timed_pct);
            self.tasks.score[1][4] += self.patient_left(w, i, s) * terms.timed_penalty[s];
            for k in 0..3 {
                self.tasks.score[2 + k][0] +=
                    self.schedule.slow.iter().map(|a| a[2 * k + s]).sum::<i64>();
            }
        }
        for (out, change) in rows
            .iter_mut()
            .flatten()
            .zip(self.tasks.score.iter().flatten())
        {
            *out += change;
        }
    }

    pub(super) fn audit_tasks(&self, w: &World, i: usize) -> Result<()> {
        let terms = self.schedule.terms.unwrap();
        for (s, sign) in SIGNS.into_iter().enumerate() {
            let leg = 6 + s;
            let reserved = (self.quote[leg].until - self.used(w, i, leg)).max(0);
            ensure!(
                self.outstanding(s) >= 0 && self.tasks.expired[s] >= 0,
                "short task borrowed a future release on {i}/{s}"
            );
            ensure!(
                self.patient_left(w, i, s) >= reserved
                    && reserved <= self.schedule.display[s]
                    && (reserved == 0
                        || sign * (self.quote[leg].price - terms.anchor) <= terms.timed_penalty[s]),
                "invalid timed reservation on {i}/{s}"
            );
            ensure!(
                self.tasks.rush[s] + self.tasks.timed_ioc[s] + self.used(w, i, leg)
                    == self.filled[s],
                "deadline route mismatch on {i}/{s}"
            );
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn deadlines_and_lot_splits_are_consistent() {
        for (len, width) in LENGTH.into_iter().zip(SHORT_WINDOWS) {
            assert!(len.is_multiple_of(width) && len > width);
        }
        for pct in [0, 10, 25, 50, 100] {
            for n in 0..10_000 {
                assert_eq!(patient(n, pct) + urgent(n, pct), n);
                assert!(
                    patient(n + 1, pct) >= patient(n, pct) && urgent(n + 1, pct) >= urgent(n, pct)
                );
            }
        }
    }

    #[test]
    fn each_task_has_its_own_side_and_benchmark() {
        let mut p = Execution::default();
        p.schedule.radius20 = 200;
        p.schedule.prices = [104, 97, 103, 98, 102, 99];
        p.schedule.limit = [106, 97];
        p.schedule.objectives(1, 100, 25);
        assert_eq!(p.schedule.prices, [104, 97, 98, 102, 94, 106]);
        assert_eq!(p.schedule.terms.unwrap().rush_penalty, [6, 3]);
        assert_eq!(p.schedule.terms.unwrap().timed_penalty, [4, 3]);
        p.score(0, 0, 3, 98);
        p.score(0, 1, 2, 99);
        assert_eq!(p.tasks.score[0], [0, 5, 0, 4, 0]);
        p.score(1, 1, -2, 103);
        assert_eq!(p.tasks.score[1], [0, 0, 2, 6, 0]);
        p.score(4, 0, -7, 94);
        assert_eq!(p.tasks.score[4], [0, 0, 7, 0, 0]);
    }
}
