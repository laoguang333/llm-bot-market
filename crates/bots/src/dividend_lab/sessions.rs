//! Each trader knows just the public calendar and its own repeating shift.
//! Micro-windows are generated in available time and then mapped back to
//! personal ticks. No synchronized scheduler, forced fills or book reset.
use super::*;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
pub struct Sessions {
    /// Includes the common quiet period at the end.
    pub period: Tick,
    pub closed: Tick,
    pub limited_pct: u32,
}

#[derive(Clone, Copy, Debug, Serialize)]
pub struct Shift {
    pub account: usize,
    pub group: &'static str,
    pub start: Tick,
    pub end: Tick,
    pub planned: Tick,
}

impl Sessions {
    /// Interleave shuffled shift strata by their within-stratum quantiles.
    /// Each scenario group has one time budget and one opening endowment.
    /// Return a priority list, never reorder execution or the account array.
    pub fn seat_priority(self, seed: u64, groups: &[(usize, Tick)]) -> Vec<usize> {
        use rand::seq::SliceRandom;
        use std::collections::BTreeMap;
        let mut rng = ChaCha8Rng::seed_from_u64(seed ^ 0x4f4a_d324_59ce_5b28);
        let mut base = 0;
        let mut ranked = Vec::new();
        for &(count, every) in groups {
            let mut shifts = BTreeMap::new();
            for id in base..base + count {
                let shift = self.shift(seed, id, every, false);
                shifts.entry(shift.group).or_insert_with(Vec::new).push(id);
            }
            for ids in shifts.values_mut() {
                ids.shuffle(&mut rng);
                for (i, &id) in ids.iter().enumerate() {
                    ranked.push(((2 * i + 1) as u64, ids.len() as u64, id));
                }
            }
            base += count;
        }
        ranked.sort_by(|&(a, b, i), &(c, d, j)| (a * d).cmp(&(c * b)).then(i.cmp(&j)));
        ranked.into_iter().map(|(_, _, id)| id).collect()
    }

    pub fn open_ticks(self) -> Tick {
        self.period - self.closed
    }

    pub(super) fn validate(self) -> Result<(), &'static str> {
        if !(100..=60_000).contains(&self.period)
            || !self.period.is_multiple_of(5)
            || self.closed > self.period / 2
            || !self.closed.is_multiple_of(5)
            || self.limited_pct > 100
        {
            return Err("sessions: period 100..60000, pause 0..half the period, both multiples of 5, limited share 0..100");
        }
        Ok(())
    }

    fn shift(self, seed: u64, account: usize, every: Tick, seat: bool) -> Shift {
        let open = self.open_ticks();
        let mut personal = ChaCha8Rng::seed_from_u64(
            seed ^ 0x0e86_6d94_a39b_21a9 ^ (account as u64).wrapping_mul(0xb996_71b6_103d_102d),
        );
        let (group, start, end) = if seat || personal.gen_range(0..100) >= self.limited_pct {
            (if seat { "research" } else { "flexible" }, 0, open)
        } else {
            // Wide enough to keep the desk's decision budget. The faster
            // traders necessarily overlap other shifts for part of the day.
            let busy = self.period.div_ceil(every).min(open);
            let width = busy + (open - busy) / 6;
            match personal.gen_range(0..3) {
                0 => ("early", 0, width),
                1 => ("middle", (open - width) / 2, (open - width) / 2 + width),
                _ => ("late", open - width, open),
            }
        };
        Shift {
            account,
            group,
            start,
            end,
            planned: 0,
        }
    }

    pub(super) fn windows(
        self,
        s: Settings,
        account: usize,
        ticks: Tick,
        every: Tick,
        seat: bool,
    ) -> (Shift, Vec<Span>) {
        let shift = self.shift(s.seed, account, every, seat);
        let width = shift.end - shift.start;
        // Generate the entire last session too. A prefix must not squeeze
        // its missing afternoon decisions into that morning.
        let days = ticks.div_ceil(self.period);
        let available = days * width;
        let active = quota(days * self.period, every, account as Tick).min(available);
        let virtual_spans = partition(s, account, available, every, active);
        let mut spans = Vec::with_capacity(virtual_spans.len() + days as usize);
        for span in virtual_spans {
            let mut cursor = span.start;
            while cursor < span.end {
                let day = cursor / width;
                let first = day * self.period + shift.start;
                let next = span.end.min((day + 1) * width);
                let start = first + cursor - day * width;
                if start < ticks {
                    spans.push(Span {
                        start,
                        end: first + next - day * width,
                    });
                }
                cursor = next;
            }
        }
        (shift, spans)
    }

    /// Offline replica of a learner's [start, end) availability. Does not
    /// predict vacancies, risk exits, lag skips, or which stock it will trade.
    pub fn audit_windows(
        self,
        settings: Settings,
        account: usize,
        ticks: Tick,
        every: Tick,
    ) -> Vec<[Tick; 2]> {
        let (_, spans) = self.windows(settings, account, ticks, every, false);
        spans.into_iter().map(|s| [s.start, s.end]).collect()
    }

    pub(super) fn final_close(self, ticks: Tick) -> Tick {
        let remaining = ticks % self.period;
        if remaining == 0 {
            ticks - self.closed
        } else {
            ticks - remaining + remaining.min(self.open_ticks())
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_support::start;

    fn config() -> Settings {
        Settings {
            mode: Mode::Clustered,
            execution: Execution::Follow,
            min_active: 20,
            max_active: 80,
            clusters: 8,
            continuous_seats: false,
            seed: 588,
            sessions: Some(Sessions {
                period: 600,
                closed: 120,
                limited_pct: 75,
            }),
        }
    }

    #[test]
    fn fixed_seat_prefixes_cover_every_time_budget_and_shift() {
        let settings = config();
        let calendar = settings.sessions.unwrap();
        let groups = [(1000, 2), (2000, 3), (1000, 4)];
        let order = calendar.seat_priority(settings.seed, &groups);
        assert_eq!(order, calendar.seat_priority(settings.seed, &groups));
        let mut sorted = order.clone();
        sorted.sort_unstable();
        assert_eq!(sorted, (0..4000).collect::<Vec<_>>());
        let stratum = |id| {
            let every = if id < 1000 {
                2
            } else if id < 3000 {
                3
            } else {
                4
            };
            (every, calendar.shift(settings.seed, id, every, false).group)
        };
        let mut sizes = std::collections::BTreeMap::new();
        for &id in &order {
            *sizes.entry(stratum(id)).or_insert(0usize) += 1;
        }
        assert_eq!(sizes.len(), 12);
        for start in (0..2000).step_by(200) {
            for (&key, &size) in &sizes {
                let count = order[start..start + 200]
                    .iter()
                    .filter(|&&id| stratum(id) == key)
                    .count();
                assert!(count.abs_diff(size / 20) <= 2);
            }
        }
    }

    #[test]
    fn all_shifts_respect_quiet_ticks_and_original_full_day_quotas() {
        let cfg = config();
        let ses = cfg.sessions.unwrap();
        let mut groups = std::collections::BTreeSet::new();
        for every in [2, 3, 4] {
            for id in 0..120 {
                let (shift, v) = ses.windows(cfg, id, 5400, every, false);
                groups.insert(shift.group);
                assert_eq!(
                    v.iter().map(|x| x.end - x.start).sum::<u32>(),
                    quota(5400, every, id as Tick)
                );
                assert!(v.windows(2).all(|w| w[0].end <= w[1].start));
                for x in v {
                    assert!(x.start < x.end);
                    let day = x.start / 600;
                    assert!(x.start >= day * 600 + shift.start && x.end <= day * 600 + shift.end);
                    assert!(shift.end <= 480);
                }
            }
        }
        assert_eq!(
            groups.into_iter().collect::<Vec<_>>(),
            ["early", "flexible", "late", "middle"]
        );
    }

    #[test]
    fn partial_day_cannot_move_sessions_or_turn_skips_into_actions() {
        let mut s = start();
        s.rules.ticks_total = 1350;
        s.params.insert("every".into(), 3.);
        let cfg = config();
        let log = Recorder::with_calendar(1350, None, Some(5400));
        let mut clock = Clock::new(&s, cfg, false, log.clone());
        let mut count = 0;
        for t in 0..1350 {
            if let Some(b) = clock.enter(t) {
                assert!(t % 600 < 480);
                count += 1;
                if clock.last_of_session(t, b) {
                    assert_eq!(b.left, 1);
                }
            }
        }
        assert_eq!(count, log.planned());
        assert_eq!(log.shifts()[0].planned as u64, count);
        assert!(clock.waiting(1799));
        assert_eq!(clock.final_close(1350), 5280);
        let seats = Recorder::new(1350);
        let mut seat = Clock::new(
            &s,
            Settings {
                continuous_seats: true,
                ..cfg
            },
            true,
            seats.clone(),
        );
        assert_eq!(seats.planned(), 480 * 2 + 150);
        assert!(seat.enter(479).is_some());
        assert!(seat.enter(480).is_none());
        assert!(seat.enter(600).is_some());
        assert_eq!(seat.final_close(1800), 1680);
        assert_eq!(seat.final_close(1750), 1680);
        assert_eq!(seat.final_close(1350), 1350);
    }
}
