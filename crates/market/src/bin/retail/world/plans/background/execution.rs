//! Mutable accounting is separate from the frozen schedule. No model or RNG.
use super::*;

// Preserve legacy account numbers. Each extra pair is a plane of four
// clocks, with two physical seats per clock. Each seat trades one side.
pub(super) const MAX_LEGS: usize = 10;
#[cfg(test)]
pub(in crate::retail::world) const MAKER_SEATS: usize = 4 * MAX_LEGS;

impl Rule {
    pub(super) fn seats(self) -> usize {
        match self {
            Self::Curve => MAX_LEGS,
            Self::Tasks | Self::Eager => 8,
            _ => 6,
        }
    }
}

pub(super) fn seat(w: &World, i: usize, leg: usize) -> usize {
    let offset = if leg < 6 {
        i * 6 + leg
    } else {
        24 + (leg - 6) / 2 * 8 + i * 2 + leg % 2
    };
    w.population + 5 + offset
}

pub(super) fn owner(offset: usize) -> (usize, usize) {
    if offset < 24 {
        (offset / 6, offset % 6)
    } else {
        (offset % 8 / 2, 6 + (offset - 24) / 8 * 2 + offset % 2)
    }
}

pub(super) fn mandate(leg: usize) -> usize {
    if leg >= 8 {
        leg - 8
    } else {
        leg
    }
}

pub(super) struct Cross {
    pub(super) side: usize,
    pub(super) want: i64,
    pub(super) hard: i64,
    pub(super) sweep: bool,
}

#[derive(Clone, Default)]
pub(super) struct Execution {
    pub(super) rule: Rule,
    pub(super) schedule: Schedule,
    pub(super) filled: [i64; 4],
    pub(super) quote: [Quote; MAX_LEGS],
    open_pos: [i64; MAX_LEGS],
    pub(super) recovery: curve::Recovery,
    pub(super) tasks: tasks::State,
    eligible: [i64; 6],
    pub(super) next: usize,
    pub(super) released: [i64; 2],
    // A research fork can delay just the displayed slices it exhausted.
    #[cfg(test)]
    pub(super) resume_at: [usize; MAX_LEGS],
}

impl Execution {
    pub(super) fn start(w: &World, i: usize, schedule: Schedule) -> Self {
        let open_pos = std::array::from_fn(|j| {
            if j < 6 || (j < 8 && schedule.terms.is_some()) || schedule.curve.is_some() {
                w.a[seat(w, i, j)].pos
            } else {
                0
            }
        });
        Self {
            schedule,
            open_pos,
            ..Default::default()
        }
    }
    pub(super) fn used(&self, w: &World, i: usize, leg: usize) -> i64 {
        (w.a[seat(w, i, leg)].pos - self.open_pos[leg]) * SIGNS[leg % 2]
    }
    pub(super) fn cancel(&mut self, w: &mut World, i: usize, leg: usize) {
        let id = seat(w, i, leg);
        let key = std::mem::take(&mut w.a[id].order);
        if key != 0 {
            w.book.cancel(key);
        }
        self.quote[leg] = Quote::default();
    }

    pub(super) fn limit(&self, last: i64, i: usize, s: usize, time: usize) -> i64 {
        let sign = SIGNS[s];
        let plan = &self.schedule;
        let on_track = self.rule == Rule::Recover
            && self.filled[s] * plan.total[1 - s] >= self.filled[1 - s] * plan.total[s];
        let hard = if on_track {
            plan.prices[s]
        } else {
            plan.limit[s]
        };
        let last_chance = time >= LENGTH[i] - 2;
        let Some(chase) = plan.chase else { return hard };
        let ticks = chase[usize::from(last_chance)];
        let edge = last + ticks * sign;
        if (hard - edge) * sign > 0 {
            edge
        } else {
            hard
        }
    }

    fn take(&mut self, w: &mut World, i: usize, s: usize, want: i64, time: usize) {
        let other = 1 - s;
        let hard = self.limit(w.book.last, i, s, time);
        let request = Cross {
            side: s,
            want,
            hard,
            sweep: time >= LENGTH[i] - 2,
        };
        self.cross(w, i, request, [other, other + 2, other + 4]);
    }

    // Count the actual outstanding quantity of *every* opposite maker seat,
    // including any order belonging to a patient deadline task.
    fn cross<const N: usize>(&mut self, w: &mut World, i: usize, request: Cross, legs: [usize; N]) {
        let Cross {
            side: s,
            want,
            hard,
            sweep,
        } = request;
        let sign = SIGNS[s];
        let side = if s == 0 { Sell } else { Buy };
        let Some(best) = w.book.best(side) else {
            return;
        };
        if sign * (hard - best) < 0 {
            return;
        }
        // Reserve the last two half-seconds for the final catch-up attempts.
        // Before then each IOC can hit just the best available external price.
        // Never turn the group's opposite resting quantity into a trade.
        let bound = |px| if sweep { hard } else { px };
        let limit = if legs
            .iter()
            .any(|&j| self.quote[j].until > 0 && sign * (hard - self.quote[j].price) >= 0)
        {
            let own = legs.map(|j| {
                (
                    self.quote[j].price,
                    (self.quote[j].until - self.used(w, i, j)).max(0),
                )
            });
            let through = {
                let mut through = None;
                let mut limit = hard;
                let mut left = want;
                let mut levels = w.book.price_levels(side);
                while let Some((px, qty, _)) = if s == 0 {
                    levels.next()
                } else {
                    levels.next_back()
                } {
                    if sign * (limit - px) < 0 {
                        break;
                    }
                    let others = qty - own.iter().filter(|x| x.0 == px).map(|x| x.1).sum::<i64>();
                    if others == 0 {
                        continue;
                    }
                    if through.is_none() {
                        limit = bound(px);
                    }
                    through = Some(px);
                    left -= others;
                    if left <= 0 {
                        break;
                    }
                }
                through
            };
            let Some(through) = through else { return };
            for (j, (px, qty)) in legs.into_iter().zip(own) {
                if qty > 0 && sign * (through - px) >= 0 {
                    self.cancel(w, i, j);
                }
            }
            through
        } else {
            bound(best)
        };
        w.submit(
            w.population + 1 + i,
            sign * want,
            limit,
            false,
            Reason::Normal,
        );
    }

    pub(super) fn task_cross(&mut self, w: &mut World, i: usize, request: Cross) {
        let other = 1 - request.side;
        if self.rule == Rule::Curve {
            self.cross(
                w,
                i,
                request,
                [other, other + 2, other + 4, other + 6, other + 8],
            );
        } else {
            self.cross(w, i, request, [other, other + 2, other + 4, other + 6]);
        }
    }

    pub(super) fn act(&mut self, w: &mut World, i: usize, time: usize, near: bool) {
        if self.filled == self.schedule.total {
            return;
        }
        // The fixed calendar releases cumulative quantities. Empty half-second
        // slots may retry debt only, never borrow from a future release.
        let scheduled = self
            .schedule
            .ioc
            .get(self.next)
            .copied()
            .filter(|v| v[0] == time as i64);
        let side = if let Some([_, side, due]) = scheduled {
            self.next += 1;
            self.released[side as usize] = due;
            Some(side as usize)
        } else if self.rule != Rule::Original && time < LENGTH[i] - 2 {
            let a = (time + self.schedule.first_side) % 2;
            Some(if self.released[a] > self.filled[a] {
                a
            } else {
                1 - a
            })
        } else {
            None
        };
        if self.rule.tasks() {
            self.pursue(w, i, time, scheduled.map(|r| r[1] as usize));
        } else if let Some(s) = side {
            let want = self.released[s] - self.filled[s];
            if want > 0 {
                self.take(w, i, s, want, time);
            }
        }
        let q = time / (LENGTH[i] / 4);
        if self.rule == Rule::Curve {
            for leg in 0..6 {
                if time == self.schedule.release[q][leg] {
                    self.eligible[leg] += self.schedule.slow[q][leg];
                }
            }
            self.offer_curve(w, i, time, self.eligible);
            return;
        }
        for j in 0..6 {
            let leg = j ^ self.schedule.first_side;
            if time == self.schedule.release[q][leg] {
                self.eligible[leg] += self.schedule.slow[q][leg];
            }
            if self.eligible[leg] == 0 {
                continue;
            }
            let used = self.used(w, i, leg);
            let posted = used < self.quote[leg].until;
            #[cfg(test)]
            if !posted && time < self.resume_at[leg] {
                continue;
            }
            let peg = self.schedule.peg.map(|offsets| offsets[leg / 2]);
            if (posted && peg.is_none()) || used >= self.eligible[leg] {
                continue;
            }
            let side = leg % 2;
            let sign = SIGNS[side];
            let lots = (self.eligible[leg] - used).min(self.schedule.display[side]);
            let cap = self.schedule.prices[leg];
            let other = if side == 0 { Sell } else { Buy };
            let best = w.book.best(other);
            let px = if leg < 2 || near || peg.is_some() {
                // A passive child must stay on its side of the spread and inside
                // its original cap, even when the reference price changes.
                let bound = best.map_or(w.book.last, |p| p - sign);
                let lean = peg.map_or(1, |offset| -offset);
                if side == 0 {
                    cap.min(bound).min(w.book.last + lean)
                } else {
                    cap.max(bound).max(w.book.last - lean)
                }
            } else {
                // If the market has already moved through this level, wait.
                if best.is_some_and(|p| sign * (p - cap) <= 0) {
                    continue;
                }
                cap
            };
            if px > 0 {
                if posted {
                    // Keep queue priority at the same or a more competitive
                    // price. Cancel before improving a stale near quote.
                    if sign * (px - self.quote[leg].price) <= peg.unwrap_or(0) {
                        continue;
                    }
                    self.cancel(w, i, leg);
                }
                w.submit(seat(w, i, leg), sign * lots, px, true, Reason::Normal);
                self.quote[leg] = Quote {
                    price: px,
                    until: used + lots,
                };
            }
        }
    }
    pub(super) fn audit(&self, w: &World, i: usize, time: usize) -> Result<()> {
        let p = &self.schedule;
        let mut passive = [0; 2];
        for j in 0..6 {
            let due = (0..4)
                .filter(|&k| p.release[k][j] <= time)
                .map(|k| p.slow[k][j])
                .sum::<i64>();
            ensure!(due == self.eligible[j], "wrong release {i}/{j}");
            if let Some(curve) = &p.curve {
                passive[j % 2] += self.audit_curve(w, i, time, j, due, curve)?;
            } else {
                let used = self.used(w, i, j);
                let posted = (self.quote[j].until - used).max(0);
                ensure!(
                    used >= 0 && used + posted <= due && posted <= p.display[j % 2],
                    "passive release {i}/{j}"
                );
                passive[j % 2] += used;
            }
        }
        if self.rule.tasks() {
            self.audit_tasks(w, i)?;
        }
        for (s, &qty) in passive.iter().enumerate() {
            let due = p.ioc[..self.next]
                .iter()
                .rev()
                .find(|r| r[1] == s as i64)
                .map_or(0, |r| r[2]);
            ensure!(
                (0..=due).contains(&self.filled[s])
                    && due <= p.total[s]
                    && qty == self.filled[s + 2]
                    && qty <= p.total[s + 2],
                "bad plan balance {i}/{s}"
            );
        }
        Ok(())
    }
}
