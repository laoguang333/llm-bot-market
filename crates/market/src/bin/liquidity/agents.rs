use super::*;

pub(super) struct Intent {
    pub side: Side,
    pub price: i64,
    pub qty: i64,
    pub rest: bool,
}

pub(super) struct Person {
    kind: usize,
    value: i64,
    threshold: i64,
    basis: i64,
    since: Tick,
    last_trade: Tick,
    peak: i64,
}

impl Person {
    pub fn new(i: usize, rng: &mut impl Rng) -> Self {
        Self {
            kind: i.saturating_sub(1) % 20,
            value: START + rng.gen_range(-80..=80),
            threshold: rng.gen_range(12..=80),
            basis: START + rng.gen_range(-70..=70),
            since: 0,
            last_trade: 0,
            peak: START,
        }
    }

    pub fn fill(&mut self, before: i64, m: Mail) {
        self.last_trade = m.tick;
        if m.side == Buy {
            if before == 0 {
                self.since = m.tick;
                self.peak = m.price;
            }
            self.basis =
                (self.basis * before + m.price * m.qty + (before + m.qty) / 2) / (before + m.qty);
        }
    }

    // Only this owner's wallet, public marks and the current demand draw.
    pub fn quote(
        &mut self,
        a: &Account,
        mark: i64,
        lag: i64,
        t: Tick,
        mood: i64,
        draw: u64,
    ) -> Option<Intent> {
        if a.shares[0] > 0 {
            self.peak = self.peak.max(mark);
        }
        let qty = 80 + (draw % 241) as i64;
        let jitter = ((draw >> 16) % 15) as i64 - 7;
        let coin = (draw >> 32) & 1 == 0;
        let skew = (a.initial_shares[0] - a.shares[0]) / 35;
        let fair = self.value + skew + mood;
        let delta = fair - mark;
        let urgent = (draw >> 40).is_multiple_of(4);
        let buy = match self.kind {
            0..=3 => {
                // patient holders
                if delta.abs() < self.threshold + 32 {
                    return None;
                }
                delta > 0
            }
            4..=7 => {
                // heterogeneous value
                if delta.abs() < 8 {
                    return None;
                }
                delta > 0
            }
            8..=10 => {
                // take profits, or accumulate at a discount
                if a.shares[0] > 0 && mark >= self.basis + self.threshold && t > self.since + 10 {
                    false
                } else if delta > self.threshold {
                    true
                } else {
                    return None;
                }
            }
            11..=12 => {
                // trailing exit, then wait before re-entry
                if a.shares[0] > 0 && mark <= self.peak - self.threshold {
                    false
                } else if delta > 20 && t > self.last_trade + 60 {
                    true
                } else {
                    return None;
                }
            }
            13..=15 => {
                // trend
                if (mark - lag).abs() < 4 {
                    return None;
                }
                mark > lag
            }
            16..=17 => {
                // grid around a personal reference with inventory skew
                let center = (4 * mark + fair) / 5;
                return Some(Intent {
                    side: if coin { Buy } else { Sell },
                    price: (center + if coin { -4 } else { 4 }).max(1),
                    qty,
                    rest: true,
                });
            }
            _ => coin, // liquidity needs
        };
        let side = if buy { Buy } else { Sell };
        let distance = if urgent || self.kind >= 18 { 5 } else { -2 };
        let mut price = mark + jitter + if buy { distance } else { -distance };
        if self.kind <= 7 {
            price = if buy {
                price.min(fair)
            } else {
                price.max(fair)
            };
        }
        Some(Intent {
            side,
            price: price.max(1),
            qty,
            rest: true,
        })
    }
}

impl Job {
    pub(super) fn order(
        self,
        t: Tick,
        goal: i64,
        net: i64,
        arrival: i64,
        book: &StockMarket,
    ) -> Option<Intent> {
        use Policy::*;
        let mut side = self.side;
        let lo = (arrival - self.half_width).max(1);
        let hi = arrival + self.half_width;
        let remaining = goal - net;
        let planned =
            |until: Tick| (goal * i64::from(until.min(self.ticks))) / i64::from(self.ticks);
        let due = planned(t + 1) - net;
        let mut rest = false;
        let mut passive = false;
        let qty = match self.policy {
            Idle => return None,
            Fixed | Passive => {
                rest = true;
                passive = self.policy == Passive;
                remaining
            }
            Pace => due,
            Sweep => remaining,
            Pulse | Reverse => {
                let phase = t % 100;
                if phase < 20 {
                    planned(t - phase + 100) - net
                } else if self.policy == Reverse && phase == 50 && t + 50 < self.ticks {
                    side = side.opposite();
                    net.min((planned(t + 50) - planned(t - 50)) / 5)
                } else {
                    return None;
                }
            }
            Adaptive => {
                passive = due <= goal / 50 && t + 50 < self.ticks;
                rest = passive;
                due
            }
        };
        if qty <= 0 {
            return None;
        }
        // A limit protects only the adverse side. Skip when the best opposite
        // quote would give an execution beyond the favorable edge as well.
        let opp = book.best(side.opposite());
        if matches!((side, opp), (Buy, Some(p)) if p < lo)
            || matches!((side, opp), (Sell, Some(p)) if p > hi)
        {
            return None;
        }
        let price = if self.policy == Fixed {
            arrival
        } else if passive {
            let p = book.best(side).unwrap_or(arrival).clamp(lo, hi);
            if opp.is_some_and(|x| if side == Buy { p >= x } else { p <= x }) {
                return None;
            }
            p
        } else if side == Buy {
            hi
        } else {
            lo
        };
        Some(Intent {
            side,
            price,
            qty,
            rest,
        })
    }
}
