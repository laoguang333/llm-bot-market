//! Inverse marginal prices and finite, two-sided liquidity. All shape
//! parameters are fixed with the native plan. We never inspect the identity
//! of the aggressor, the next candle or another cohort's unfilled budget.
use super::*;
use execution::{mandate, seat, MAX_LEGS};

// Per physical queue. The two extra seats spend a disjoint share of the
// original near mandate. They keep its benchmark and use a tighter limit.
#[derive(Clone, Copy, Debug, Serialize, PartialEq)]
pub(super) struct Curve {
    width: i64,    // price improvement in ticks for full participation
    distance: i64, // second near queue's peg behind the last trade
    reserve_pct: i64,
    touch_pct: i64,
    bonus_pct: i64,
    recovery: i64,  // half-steps to rebuild one displayed slice
    start_pct: i64, // share willing to trade at the reservation price
    end_pct: i64,
    #[cfg(test)]
    #[serde(skip)]
    skip_recovery: bool,
    #[cfg(test)]
    #[serde(skip)]
    elastic_refill: bool,
}

#[cfg(test)]
#[derive(Clone, Copy, Default)]
pub(super) struct Control {
    pub(super) flat: bool,
    pub(super) instant: bool,
    pub(super) elastic: bool,
}

#[cfg(test)]
impl Control {
    pub(super) fn apply(self, curve: &mut Curve) {
        if self.flat {
            curve.start_pct = 100;
            curve.end_pct = 100;
            curve.bonus_pct = 0;
        }
        curve.skip_recovery = self.instant;
        curve.elastic_refill = self.elastic;
    }
}

#[derive(Clone, Default)]
pub(super) struct Recovery {
    seen: [i64; MAX_LEGS],
    debt: [i64; MAX_LEGS],
}

#[derive(Clone, Copy)]
struct Supply {
    released: i64,
    flexible: i64,
    limit: i64,
    width: i64,
    // Quoted in the side's coordinates. Higher edge is always better.
    reference: i64,
    sign: i64,
}

impl Supply {
    // Cumulative willingness, including already matched lots. More
    // favorable prices unlock more of the *released* mandate, never more
    // than the original quantity. One price tick may activate many lots.
    fn capacity(self, price: i64) -> i64 {
        if self.sign * (price - self.limit) > 0 {
            return 0;
        }
        let edge = (self.sign * (self.reference - price)).clamp(0, self.width);
        self.flexible + (self.released - self.flexible) * edge / self.width
    }

    // Least favorable acceptable tick for a given cumulative lot number.
    fn reservation(self, lot: i64) -> i64 {
        let rest = self.released - self.flexible;
        if lot <= self.flexible {
            return self.limit;
        }
        let edge = ((lot - self.flexible) * self.width + rest - 1) / rest;
        self.reference - self.sign * edge
    }
}

impl Curve {
    pub(super) fn new(i: usize, radius20: i64) -> Self {
        Self {
            width: ((radius20 + 60) / 120).max(2),
            distance: ((radius20 + 30) / 60).max(2),
            reserve_pct: [20, 20, 25, 30][i],
            touch_pct: [75, 125, 140, 150][i],
            bonus_pct: 150,
            recovery: [2, 3, 3, 4][i],
            start_pct: 70,
            end_pct: 95,
            #[cfg(test)]
            skip_recovery: false,
            #[cfg(test)]
            elastic_refill: false,
        }
    }

    fn allocation(self, leg: usize, due: i64) -> i64 {
        let reserve = due * self.reserve_pct / 100;
        match leg {
            0 | 1 => due - reserve,
            8 | 9 => reserve,
            _ => due,
        }
    }

    fn surface(self, p: &Schedule, i: usize, time: usize, leg: usize, due: i64) -> Supply {
        let s = leg % 2;
        let sign = SIGNS[s];
        let anchor = p.terms.unwrap().anchor;
        // The outer group asks for a concession from its own opening
        // reference even if a move in the tape would bring its peg closer.
        let cap = p.prices[mandate(leg)];
        let cap = if leg >= 8 {
            sign * (sign * cap).min(sign * anchor - self.distance)
        } else {
            cap
        };
        let reference = anchor - sign * (sign * (anchor - cap)).max(0);
        let released = self.allocation(leg, due);
        let pct =
            self.start_pct + (self.end_pct - self.start_pct) * time as i64 / (LENGTH[i] - 1) as i64;
        Supply {
            released,
            flexible: (released * pct + 99) / 100,
            limit: cap,
            reference,
            width: self.width,
            sign,
        }
    }

    fn clip(self, leg: usize, display: i64) -> i64 {
        match leg {
            0 | 1 => ((display * self.touch_pct + 50) / 100).max(1),
            8 | 9 => 3 * display,
            _ => 2 * display,
        }
    }

    // The archive gives average depth. At more favorable prices some
    // of the hidden reserve may be exposed in the same finite child order.
    fn display(self, q: Supply, px: i64, clip: i64) -> i64 {
        let edge = (q.sign * (q.reference - px)).clamp(0, q.width);
        clip + clip * self.bonus_pct * edge / (100 * q.width)
    }

    fn distance(self, leg: usize) -> i64 {
        if leg >= 8 {
            self.distance
        } else {
            (leg / 2) as i64
        }
    }
}

impl Recovery {
    // Half-step leaky bucket. Observe actual executions via the seat ledger,
    // including those by an earlier clock in the current step. Cancellations
    // do not count. A new native decision starts with no debt.
    fn update(&mut self, leg: usize, used: i64, clip: i64, horizon: i64) -> i64 {
        let filled = used - self.seen[leg];
        self.seen[leg] = used;
        let debt = (self.debt[leg] - clip).max(0) + filled * horizon;
        self.debt[leg] = debt.min(clip * horizon);
        self.debt[leg]
    }
}

impl Execution {
    pub(super) fn offer_curve(&mut self, w: &mut World, i: usize, time: usize, due: [i64; 6]) {
        let shape = self.schedule.curve.unwrap();
        for j in [0, 1, 8, 9, 2, 3, 4, 5] {
            let leg = j ^ self.schedule.first_side;
            let granted = due[mandate(leg)];
            if granted == 0 {
                continue;
            }
            let s = leg % 2;
            let sign = SIGNS[s];
            let used = self.used(w, i, leg);
            let clip = shape.clip(leg, self.schedule.display[s]);
            let debt = self.recovery.update(leg, used, clip, shape.recovery);
            #[cfg(test)]
            let debt = if shape.skip_recovery { 0 } else { debt };
            let q = shape.surface(&self.schedule, i, time, leg, granted);
            // Research arm: let a more attractive last trade shorten the
            // wait, up to the same width as the price/quantity curve. This
            // changes no release, fill counter, hard price or plan expiry.
            #[cfg(test)]
            let debt = if shape.elastic_refill {
                let gain = (q.sign * (q.reference - w.book.last)).clamp(0, q.width);
                debt * (q.width - gain) / q.width
            } else {
                debt
            };
            if used >= q.released || debt >= clip * shape.recovery {
                continue;
            }
            let posted = self.quote[leg].until > used;
            #[cfg(test)]
            if !posted && time < self.resume_at[leg] {
                continue;
            }
            // Never worsen or top up a queue in place. Away from the touch,
            // small changes leave the original price and FIFO slot intact.
            let offset = shape.distance(leg);
            let retreat = i64::from(debt * 2 >= clip * shape.recovery);
            let peg = w.book.last - sign * (offset + retreat);
            if posted && sign * (peg - self.quote[leg].price) <= offset {
                continue;
            }
            let other = if s == 0 { Sell } else { Buy };
            let passive = w.book.best(other).map_or(peg, |px| px - sign);
            let marginal = q.reservation(used + 1);
            let signed = (sign * peg).min(sign * passive).min(sign * marginal);
            let px = sign * signed;
            if px < 1 || (posted && sign * (px - self.quote[leg].price) <= offset) {
                continue;
            }
            let available = q.capacity(px) - used;
            let lots = available.min(shape.display(q, px, clip - debt / shape.recovery));
            if lots <= 0 {
                continue;
            }
            if posted {
                self.cancel(w, i, leg);
            }
            w.submit(seat(w, i, leg), sign * lots, px, true, Reason::Normal);
            self.quote[leg] = Quote {
                price: px,
                until: used + lots,
            };
        }
    }

    // Reconcile both physical queues against one historical mandate. This
    // also checks the booking price against the curve after partial fills.
    pub(super) fn audit_curve(
        &self,
        w: &World,
        i: usize,
        time: usize,
        j: usize,
        due: i64,
        shape: &Curve,
    ) -> Result<i64> {
        let (mut filled, mut booked) = (0, 0);
        for leg in std::iter::once(j).chain((j < 2).then_some(j + 8)) {
            let q = shape.surface(&self.schedule, i, time, leg, due);
            let used = self.used(w, i, leg);
            let quote = self.quote[leg];
            let pending = (quote.until - used).max(0);
            ensure!(
                used >= 0
                    && used + pending <= q.released
                    && pending
                        <= shape.display(
                            q,
                            quote.price,
                            shape.clip(leg, self.schedule.display[j % 2])
                        )
                    && (pending == 0
                        || (quote.price > 0
                            && q.sign * (quote.price - self.schedule.prices[j]) <= 0
                            && quote.until <= q.capacity(quote.price))),
                "curve overcommitment {i}/{leg} at {time}"
            );
            filled += used;
            booked += pending;
        }
        ensure!(filled + booked <= due, "duplicate reserve {i}/{j}");
        Ok(filled)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn schedule(i: usize) -> Schedule {
        let mut p = Schedule {
            limit: [START + 7, START - 6],
            radius20: 480,
            ..Schedule::default()
        };
        p.execution(Rule::Curve, 480);
        p.objectives(i, START, 15);
        p.curve = Some(Curve::new(i, p.radius20));
        p
    }

    #[test]
    fn cumulative_reserve_split_conserves_each_increment() {
        for i in 0..4 {
            let shape = Curve::new(i, 150);
            for n in 1..5000 {
                for s in 0..2 {
                    let base = shape.allocation(s, n);
                    let second = shape.allocation(s + 8, n);
                    assert_eq!(base + second, n);
                    assert!(base >= shape.allocation(s, n - 1));
                    assert!(second >= shape.allocation(s + 8, n - 1));
                }
            }
        }
    }

    #[test]
    fn demand_and_supply_are_monotone_and_the_inverse_is_exact() {
        for (i, length) in LENGTH.into_iter().enumerate() {
            let p = schedule(i);
            let shape = p.curve.unwrap();
            for leg in [0, 1, 2, 3, 4, 5, 8, 9] {
                for lots in [0, 1, 2, 5, 13, 59, 211, 2_000] {
                    let mut previous = 0;
                    for t in [0, length / 4, length / 2, length - 1] {
                        let q = shape.surface(&p, i, t, leg, lots);
                        assert_eq!(q.capacity(q.limit + q.sign), 0);
                        assert!(q.capacity(q.limit) >= previous);
                        previous = q.capacity(q.limit);
                        for tick in -10..20 {
                            let price = q.reference - q.sign * tick;
                            assert!(q.capacity(price) <= q.capacity(price - q.sign));
                        }
                        assert_eq!(q.capacity(q.reference - q.sign * q.width), q.released);
                        for lot in 1..=q.released {
                            let px = q.reservation(lot);
                            assert!(q.capacity(px) >= lot);
                            assert!(q.capacity(px + q.sign) < lot);
                        }
                    }
                }
            }
        }
    }

    #[test]
    fn depletion_is_local_cumulative_and_saturates() {
        let mut state = Recovery::default();
        assert_eq!(state.update(0, 4, 12, 4), 16);
        assert_eq!(state.update(1, 0, 12, 4), 0);
        assert_eq!(state.update(0, 7, 12, 4), 16);
        assert_eq!(state.update(0, 19, 12, 4), 48);
        for expected in [36, 24, 12, 0, 0] {
            assert_eq!(state.update(0, 19, 12, 4), expected);
        }
        assert_eq!(state.seen[0], 19);
    }
}
