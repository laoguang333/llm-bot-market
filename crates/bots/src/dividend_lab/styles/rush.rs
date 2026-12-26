//! Short-term attention from the order-flow desks. Reallocate one normal
//! decision, cash budget and lot at a time. No calendar or terminal target.
use super::{Assignment, Pressure, Proposal, Style};
use bot_api::{Observation, Price, Qty, Side, Start, Tick};
use rand::{Rng, SeedableRng};
use rand_chacha::ChaCha8Rng;
#[cfg(test)]
#[path = "rush_tests.rs"]
mod tests;

pub const CHASE_TAG: u64 = 1 << 61;
pub const EXIT_TAG: u64 = 1 << 60;

#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
struct Watch {
    anchor: f64,
    quick: f64,
    high: f64,
    capacity: Qty,
}

#[derive(Clone, Copy)]
struct Focus {
    stock: usize,
    before: Qty,
    ceiling: Price,
    high: Price,
    improved: Tick,
    selling: bool,
}

#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
pub(super) struct Rush {
    pub(super) rolling: bool,
    pub(super) revised: bool,
    pub(super) log: Option<std::sync::Arc<super::CostLog>>,
    watch: Vec<Watch>,
    settings: Pressure,
    last: Option<Tick>,
    focus: Option<Focus>,
    ready: Tick,
    stretch: f64,
    speed: f64,
    pullback: i64,
    tolerance: i64,
    stale: Tick,
    pause: Tick,
    span: f64,
}

impl Rush {
    pub(super) fn new(
        start: &Start,
        a: Assignment,
        style: Style,
        settings: Pressure,
    ) -> Option<Box<Self>> {
        if settings.rush_pct == 0 || style != Style::Flow {
            return None;
        }
        let mut rng = ChaCha8Rng::seed_from_u64(
            a.seed
                ^ 0x327e_2eef_7f85_3157
                ^ (start.account_index as u64).wrapping_mul(0x549d_17b0_f52c_3a35),
        );
        if rng.gen_range(0u32..100) >= settings.rush_pct {
            return None;
        }
        let fraction = rng.gen_range(40..=95);
        let mut desk = Box::new(Self {
            rolling: false,
            revised: false,
            log: None,
            watch: start
                .rules
                .stocks
                .iter()
                .zip(&start.shares)
                .map(|(stock, q)| Watch {
                    anchor: stock.initial_price as f64,
                    quick: stock.initial_price as f64,
                    high: stock.initial_price as f64,
                    capacity: ((*q * fraction / 100) * i64::from(settings.budget_pct) / 100).max(1),
                })
                .collect(),
            settings,
            last: None,
            focus: None,
            ready: settings.rush_from,
            stretch: rng.gen_range(250..=650) as f64,
            speed: rng.gen_range(30..=85) as f64,
            pullback: rng.gen_range(45..=125),
            tolerance: rng.gen_range(40..=100),
            stale: rng.gen_range(7..=22),
            pause: rng.gen_range(100..=240),
            span: rng.gen_range(110..=270) as f64,
        });
        // Draw last, keeping entry rules, capacity and the active windows
        // invariant. A larger share includes all previously selected desks.
        if let Some(pct) = settings.fast_pct {
            desk.settings.fast_exit &= rng.gen_range(0u32..100) < pct;
        }
        Some(desk)
    }

    pub(super) fn fast_exit(&self) -> bool {
        self.settings.fast_exit
    }

    fn scan(&mut self, o: &Observation, can_enter: bool) {
        let gap = self
            .last
            .map_or(1, |t| o.tick.saturating_sub(t))
            .min(i32::MAX as u32) as i32;
        self.last = Some(o.tick);
        let decay = |span: f64| {
            if gap == 1 {
                1. / span
            } else {
                1. - (1. - 1. / span).powi(gap)
            }
        };
        let breakout = self.settings.breakout;
        let slow = decay(if breakout { self.span * 5. } else { self.span });
        let fast = decay(14.);
        let mut best = 0.;
        for (s, w) in self.watch.iter_mut().enumerate() {
            let b = &o.books[s];
            let p = (b.last + b.mark) as f64 * 0.5;
            w.anchor += slow * (p - w.anchor);
            w.quick += fast * (p - w.quick);
            // A higher watermark belongs to this account's *observed*
            // smoothed prices. Long-memory desks ignore weak recoveries
            // even if a fast rebound looks large against the recent low.
            if self.rolling {
                w.high += slow * (w.quick - w.high);
            }
            w.high = w.high.max(w.quick);
            if !can_enter || (breakout && p < w.high) {
                continue;
            }
            let stretch = (p / w.anchor - 1.) * 10_000.;
            let speed = (p / w.quick - 1.) * 10_000.;
            let strength = stretch + 2. * speed;
            // Preserve breakout demand while refusing an already stretched
            // offer or a late vertical jump unsupported by the mark.
            if self.revised
                && (stretch > 3. * self.stretch
                    || b.best_ask()
                        .is_some_and(|ask| (ask - b.last) * 10_000 > b.last * self.tolerance))
            {
                continue;
            }
            if stretch >= self.stretch
                && speed
                    >= if breakout {
                        self.speed / 4.
                    } else {
                        self.speed
                    }
                && strength > best
                && (b.best_ask().is_some() || self.settings.post_bps > 0)
                && o.account.buying_power >= b.mark
            {
                best = strength;
                self.focus = Some(Focus {
                    stock: s,
                    before: o.account.shares[s],
                    ceiling: b.last + (b.last * self.tolerance / 10_000).max(1),
                    high: b.last,
                    improved: o.tick,
                    selling: false,
                });
            }
        }
    }

    pub(super) fn decide(
        &mut self,
        o: &Observation,
        left: Tick,
        defensive: bool,
    ) -> Option<(usize, Proposal)> {
        let t = o.tick;
        let idle = self.focus.is_none();
        self.scan(o, idle && !defensive && t >= self.ready && left >= 5);
        let f = self.focus.as_mut()?;
        let s = f.stock;
        let b = &o.books[s];
        let added = (o.account.shares[s] - f.before).max(0);
        if b.last > f.high {
            f.high = b.last;
            f.improved = t;
        }
        // Keep the original price ceiling on a partially executed idea.
        // A larger paper gain alone cannot repeatedly renew the demand.
        let capacity = if self.revised {
            self.watch[s]
                .capacity
                .min(o.account.equity.max(0) / 40 / f.ceiling)
        } else {
            self.watch[s].capacity
        };
        let stalled = t.saturating_sub(f.improved) >= self.stale;
        let falling = (f.high - b.last) * 10_000 >= f.high * self.pullback;
        if let Some(log) = &self.log {
            log.record(s, t, |b| {
                b.rush_starts += u64::from(idle);
                if !f.selling {
                    b.rush_decisions += 1;
                    b.at_capacity += u64::from(added >= capacity);
                    if defensive {
                        b.stop_risk += 1;
                    } else if falling {
                        b.stop_pullback += 1;
                    } else if stalled {
                        b.stop_stale += 1;
                    }
                }
            });
        }
        if !f.selling && (stalled || falling || defensive) {
            // The slow control hands the same holdings back to the usual
            // rotation. The fast group spends attention on exiting first.
            if self.settings.fast_exit && t >= self.settings.fast_exit_from {
                f.selling = true;
            } else {
                self.focus = None;
                self.ready = t.saturating_add(self.pause);
                return (self.settings.post_bps > 0
                    && o.open_orders.iter().any(|order| order.stock == s))
                .then_some((s, Proposal::Wait));
            }
        }
        if f.selling && added == 0 {
            self.focus = None;
            self.ready = t.saturating_add(self.pause);
            return (self.settings.post_bps > 0
                && o.open_orders.iter().any(|order| order.stock == s))
            .then_some((s, Proposal::Wait));
        }
        // The posting cohort can express willingness even on a one-sided
        // book, still capped relative to the trailing public mark. Any
        // unexecuted bid consumes real cash while the desk is asleep.
        let rest = !f.selling && self.settings.post_bps > 0 && !self.settings.ioc;
        let bid = if self.settings.post_bps > 0 {
            let step =
                (b.last * i64::from(self.settings.post_bps) * self.tolerance / 700_000).max(1);
            let cap = i64::from(self.settings.cap_bps) * (self.tolerance + 70) / 140;
            (b.last + step).min(b.mark * (10_000 + cap) / 10_000)
        } else {
            (b.last * (10_000 + self.tolerance) + 9999) / 10_000
        };
        let (side, limit, qty, tag) = if f.selling {
            (
                Side::Sell,
                (b.last * (10_000 - self.tolerance) / 10_000).max(1),
                added,
                EXIT_TAG,
            )
        } else {
            (
                Side::Buy,
                if self.revised {
                    bid.min(f.ceiling)
                } else {
                    bid
                }
                .clamp(1, 100_000_000),
                capacity - added,
                CHASE_TAG,
            )
        };
        Some((
            s,
            if qty <= 0 {
                Proposal::Wait
            } else {
                Proposal::Cross {
                    side,
                    limit,
                    qty,
                    tag,
                    rest,
                }
            },
        ))
    }
}
