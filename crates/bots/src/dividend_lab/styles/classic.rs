//! Public-only, long-only overlays. Inventory on joining belongs to the
//! mandate. A breakout cannot retroactively claim its cost or sell it as a
//! stopped trade. All decisions use real IOC limits in the ordinary book.
mod charts;
mod pairs;
#[cfg(test)]
mod tests;

use super::{Assignment, Proposal};
use bot_api::{Fill, Money, Observation, Price, Qty, Side, Start, Tick};
pub use charts::Charts;
use charts::{Sheet, Study};
use rand::{Rng, SeedableRng};
use rand_chacha::ChaCha8Rng;
use std::sync::Arc;

pub const CLASSIC_TAG: u64 = 1 << 58;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(super) enum Kind {
    Turtle,
    Sma,
    Bollinger,
    Pairs,
}

impl Kind {
    pub(super) fn from_slot(slot: usize) -> Self {
        [Self::Turtle, Self::Sma, Self::Bollinger, Self::Pairs][slot - 4]
    }

    pub(super) fn name(self) -> &'static str {
        match self {
            Self::Turtle => "turtle",
            Self::Sma => "sma",
            Self::Bollinger => "bollinger",
            Self::Pairs => "pairs",
        }
    }
}

/// A tag identifies the reason for a real order, not a hypothetical fill.
#[derive(Clone, Copy, Debug, PartialEq, Eq, serde::Serialize)]
#[serde(rename_all = "snake_case")]
#[repr(u64)]
pub enum Reason {
    Enter = 1,
    Add,
    Stop,
    Exit,
    RotateOut,
    RotateIn,
    ReverseOut,
    ReverseIn,
    Trail,
}

impl Reason {
    pub fn from_tag(cid: u64) -> Option<Self> {
        use Reason::*;
        [
            Enter, Add, Stop, Exit, RotateOut, RotateIn, ReverseOut, ReverseIn, Trail,
        ]
        .into_iter()
        .find(|r| cid == CLASSIC_TAG | *r as u64)
    }
}

fn cross(side: Side, limit: Price, qty: Qty, reason: Reason) -> Proposal {
    if qty <= 0 || !(1..=100_000_000).contains(&limit) {
        return Proposal::Wait;
    }
    Proposal::Cross {
        side,
        limit,
        qty,
        tag: CLASSIC_TAG | reason as u64,
        rest: false,
    }
}

#[derive(Clone, Copy)]
struct Costs {
    bps: Money,
    minimum: Money,
}

impl Costs {
    fn fee(self, price: Price) -> Money {
        self.minimum.max((price * self.bps + 9999) / 10_000)
    }
}

#[derive(Clone, Copy, Default)]
pub struct Exits {
    pub trail_pct: u32,
    pub turtle_reset_pct: u32,
}

#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
pub(super) struct Trader {
    charts: Arc<Charts>,
    session: Option<Tick>,
    sheet: Arc<Sheet>,
    kind: Kind,
    slow: bool,
    pub(super) trail: Option<bool>,
    pub(super) turtle_reset: Option<bool>,
    risk_bps: i64,
    costs: Costs,
    legs: [Long; 5],
    rotation: pairs::Rotation,
}

impl Trader {
    pub(super) fn new(
        charts: Arc<Charts>,
        kind: Kind,
        start: &Start,
        a: Assignment,
        exits: Exits,
    ) -> Box<Self> {
        let mut rng = ChaCha8Rng::seed_from_u64(
            a.seed
                ^ 0x75a8_0684_4913_e7a9
                ^ (start.account_index as u64).wrapping_mul(0xb65f_8431_dbb6_037d),
        );
        // Assign treatments only after drawing the lookback and risk.
        let slow = rng.gen();
        let risk_bps = rng.gen_range(45..=100);
        let trail = matches!(kind, Kind::Turtle | Kind::Sma)
            .then(|| rng.gen_range(0u32..100) < exits.trail_pct);
        let turtle_reset =
            (kind == Kind::Turtle && trail == Some(true) && exits.turtle_reset_pct > 0)
                .then(|| rng.gen_range(0u32..100) < exits.turtle_reset_pct);
        Box::new(Self {
            charts,
            session: None,
            sheet: Arc::default(),
            kind,
            slow,
            risk_bps,
            trail,
            turtle_reset,
            costs: Costs {
                bps: start.rules.trade_fee_bps,
                minimum: start.rules.min_fee_per_share,
            },
            legs: [Long::default(); 5],
            rotation: pairs::Rotation::default(),
        })
    }

    pub(super) fn memory(&self) -> Tick {
        self.charts.period
            * match self.kind {
                Kind::Turtle if self.slow => 55,
                Kind::Sma if self.slow => 40,
                Kind::Pairs => 21,
                _ => 20,
            }
    }

    pub(super) fn refresh(&mut self, tick: Tick) -> bool {
        let day = tick / self.charts.period;
        if self.session == Some(day) {
            return false;
        }
        self.session = Some(day);
        self.sheet = self.charts.through(day);
        true
    }

    pub(super) fn receive(&mut self, o: &Observation) {
        for f in &o.fills {
            // Investor redemptions are not pair proceeds or new entries.
            let tagged = o
                .acks
                .iter()
                .any(|a| a.order_id == f.order_id && a.cid & CLASSIC_TAG != 0);
            if self.kind == Kind::Pairs {
                self.rotation.fill(f, tagged);
            } else if tagged || f.side == Side::Sell {
                self.legs[f.stock].fill(f, self.charts.period);
            }
        }
    }

    pub(super) fn decide(
        &mut self,
        o: &Observation,
        s: usize,
        defensive: bool,
    ) -> (usize, Proposal) {
        let day = self.session.unwrap();
        if self.kind == Kind::Pairs {
            return self
                .rotation
                .decide(o, &self.sheet, day, self.costs, self.slow, defensive);
        }
        // Re-use one ordinary decision. A multi-lot exit remains latched
        // through a price rebound, an empty bid and partial executions.
        for offset in 0..5 {
            let i = (s + offset) % 5;
            if self.legs[i].held == 0 {
                continue;
            }
            let study = self.sheet.stocks[i];
            let leg = &mut self.legs[i];
            let price = o.books[i].last;
            if leg.exit.is_none() {
                if price as f64 <= leg.stop {
                    leg.exit = Some(Reason::Stop);
                } else if self.trail == Some(true)
                    && o.books[i]
                        .best_bid()
                        .is_some_and(|bid| leg.trailing_exit(bid, self.costs))
                {
                    leg.exit = Some(Reason::Trail);
                } else if leg.done(self.kind, self.slow, study, price, day) {
                    leg.exit = Some(Reason::Exit);
                }
            }
            if let (Some(reason), Some(bid)) = (leg.exit, o.books[i].best_bid()) {
                if bid * 100 >= o.books[i].last * 97 {
                    return (i, cross(Side::Sell, bid, leg.held, reason));
                }
            }
        }
        if defensive || self.legs.iter().any(|leg| leg.exit.is_some()) {
            return (s, Proposal::Wait);
        }
        (s, self.entry(o, s, day))
    }

    fn entry(&mut self, o: &Observation, s: usize, day: Tick) -> Proposal {
        let b = &o.books[s];
        let study = self.sheet.stocks[s];
        let (Some(bid), Some(ask)) = (b.best_bid(), b.best_ask()) else {
            return Proposal::Wait;
        };
        let cost = ask - bid + self.costs.fee(ask) + self.costs.fee(bid);
        if study.n <= 0. || cost as f64 > 0.5 * study.n || (ask - b.last) as f64 > 0.35 * study.n {
            return Proposal::Wait;
        }
        let units: u8 = self.legs.iter().map(Long::units).sum();
        let i = usize::from(self.slow);
        if self.kind == Kind::Sma {
            let Some(age) = study.cross_age[i] else {
                return Proposal::Wait;
            };
            // A large gap can leave almost all the expected trend behind
            // us. Wait for a tradable pullback instead of paying any ask.
            if (ask as f64) > study.fast[i] + study.n
                || (b.last as f64) < study.fast[i] - 0.25 * study.n
                || self.legs[s].blocked.is_some_and(|t| t >= day - age)
            {
                return Proposal::Wait;
            }
        }
        let p = &mut self.legs[s];
        // A new high can belong to the same move we just sold. Only a
        // completed close since the final sale can reset that signal.
        if self.turtle_reset == Some(true) && p.trailed && study.reset_day[i] < p.blocked {
            return Proposal::Wait;
        }
        if p.blocked == Some(day) || p.exit.is_some() {
            return Proposal::Wait;
        }
        let last = b.last;
        if p.held == 0 {
            let buy = match self.kind {
                Kind::Turtle if self.slow => study.high55.is_some_and(|h| last > h),
                Kind::Turtle => last > study.high20,
                Kind::Sma => true,
                Kind::Bollinger => {
                    study.reentry[i]
                        && last as f64 >= study.lower[i]
                        && ((ask + cost) as f64) < study.mean
                }
                Kind::Pairs => unreachable!(),
            };
            if !buy || units >= 12 {
                return Proposal::Wait;
            }
            // Fixed cash risk per N, plus a notional cap for quiet markets.
            // Learner separately caps each order by lot, cash and stock limit.
            let equity = o.account.equity.max(0) as f64;
            let risk = equity * self.risk_bps as f64 / 10_000. / study.n;
            let cap = if self.kind == Kind::Turtle {
                0.05
            } else {
                0.10
            };
            let unit = risk.min(cap * equity / ask as f64).floor() as Qty;
            if unit == 0 {
                return Proposal::Wait;
            }
            *p = Long {
                unit,
                n: study.n,
                start: day,
                ..Default::default()
            };
        } else if p.part == 0 {
            if self.kind != Kind::Turtle
                || p.full >= 4
                || units >= 12
                || (last as f64) < p.anchor + 0.5 * p.n
            {
                return Proposal::Wait;
            }
        } else if day != p.fill_day || (last as f64) < p.anchor - 0.25 * p.n {
            // A partial lot is real exposure. Do not chase a stale order.
            if day != p.fill_day {
                p.finish_unit();
            }
            return Proposal::Wait;
        }
        let reason = if p.full == 0 {
            Reason::Enter
        } else {
            Reason::Add
        };
        let remaining = p.unit - p.part;
        let size = self.risk_limit(s, ask, o.account.equity).min(remaining);
        cross(Side::Buy, ask, size, reason)
    }

    /// Check the whole position on every child order, including any partial
    /// unit. Never spend the benefit of a higher stop before a fill moves it.
    /// This estimates losses at the stop, not gap or execution guarantees.
    fn risk_limit(&self, s: usize, ask: Price, equity: Money) -> Qty {
        let position = &self.legs[s];
        let used = |leg: &Long| {
            let net_stop = leg.stop - self.costs.fee(leg.stop.ceil() as Price) as f64;
            (leg.basis - leg.held as f64 * net_stop).max(0.)
        };
        let eq = equity.max(0) as f64;
        let room =
            (0.02 * eq - used(position)).min(0.05 * eq - self.legs.iter().map(used).sum::<f64>());
        let stop = if position.held == 0 {
            (ask as f64 - 2. * position.n).max(0.)
        } else {
            position.stop
        };
        let risk = (ask + self.costs.fee(ask) + self.costs.fee(stop.ceil() as Price)) as f64 - stop;
        (room.max(0.) / risk.max(1.)).floor() as Qty
    }
}

#[derive(Default, Clone, Copy)]
struct Long {
    unit: Qty,
    held: Qty,
    n: f64,
    full: u8,
    part: Qty,
    notional: i128,
    basis: f64,
    anchor: f64,
    stop: f64,
    net_floor: Option<f64>,
    start: Tick,
    fill_day: Tick,
    exit: Option<Reason>,
    blocked: Option<Tick>,
    trailed: bool,
}

impl Long {
    fn units(&self) -> u8 {
        self.full + u8::from(self.part > 0)
    }

    fn finish_unit(&mut self) {
        self.full += 1;
        self.part = 0;
        self.notional = 0;
    }

    fn fill(&mut self, f: &Fill, period: Tick) {
        if f.side == Side::Sell {
            if self.held == 0 {
                return;
            }
            let before = self.held;
            self.held = (self.held - f.qty).max(0);
            self.basis *= self.held as f64 / before as f64;
            if self.held == 0 {
                *self = Self {
                    blocked: Some(f.tick / period),
                    trailed: self.exit == Some(Reason::Trail),
                    ..Default::default()
                };
            }
            return;
        }
        self.held += f.qty;
        self.basis += (f.qty * f.price + f.fee) as f64;
        self.part += f.qty;
        self.notional += i128::from(f.qty) * i128::from(f.price);
        self.fill_day = f.tick / period;
        self.anchor = self.notional as f64 / self.part as f64;
        self.stop = self.stop.max(self.anchor - 2. * self.n);
        if self.part >= self.unit {
            self.finish_unit();
        }
    }

    /// Only live bids seen on the desk's own clock can arm the exit.
    /// Separate from the sizing stop: a paper gain never increases risk room.
    fn trailing_exit(&mut self, bid: Price, costs: Costs) -> bool {
        let net = (bid - costs.fee(bid)) as f64;
        let candidate = net - 0.75 * self.n;
        if candidate >= self.basis / self.held as f64 {
            self.net_floor = Some(self.net_floor.map_or(candidate, |old| old.max(candidate)));
        }
        self.net_floor.is_some_and(|floor| net <= floor)
    }

    fn done(&self, kind: Kind, slow: bool, study: Study, last: Price, day: Tick) -> bool {
        match kind {
            Kind::Turtle => last < if slow { study.low20 } else { study.low10 },
            Kind::Sma => study.spreads[usize::from(slow)].is_some_and(|d| d <= 0.),
            Kind::Bollinger => {
                (study.mean > 0. && last as f64 >= study.mean)
                    || day.saturating_sub(self.start) >= 10
            }
            Kind::Pairs => unreachable!(),
        }
    }
}
