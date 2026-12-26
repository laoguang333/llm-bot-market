//! 北辰 — estimate two sources of demand from anonymous quotes. Follow
//! an emerging common move, rotate as price gaps change, and make the
//! price of immediacy depend on who is likely to need the same side.

use bot_api::{
    Action, BookView, Money, Observation, OpenOrder, Price, Qty, Rules, Side, Start, Tick,
};

const CLIP: Qty = 40;
// Time constants in open ticks of a standard session.
const SPANS: [f64; 6] = [9., 92., 285., 705., 1750., 13300.];
type Curve = [f64; 6];

// A price leg is the difference between adjacent log averages. Momentum
// and the time needed for a swing to turn can change with market activity.
type Legs = [f64; 5];

#[derive(Clone, Copy)]
struct Signal {
    level: f64,
    legs: Legs,
    prior: f64,
}

impl Signal {
    fn new(curve: Curve, prior: f64) -> Self {
        Self {
            level: curve[0],
            legs: std::array::from_fn(|j| curve[j] - curve[j + 1]),
            prior,
        }
    }
}

#[derive(Default)]
#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
struct Fit {
    cross: [Legs; 5],
    residual: Legs,
    adjustment: Legs,
}

impl Fit {
    // Blend new evidence over fifteen sessions. Measure the realized
    // move from an older observation and learn only the prior's error.
    fn learn(&mut self, old: Signal, current: f64, weight: f64) {
        let y = (2.5 * (current - old.level) - old.prior).clamp(-0.8, 0.8);
        let retain = 1. - weight * (7. / 15.);
        for i in 0..5 {
            let x = old.legs[i] * weight;
            self.residual[i] = retain * self.residual[i] + x * y;
            for j in 0..5 {
                self.cross[i][j] = retain * self.cross[i][j] + x * old.legs[j];
            }
        }
    }

    // Regularized least squares in five dimensions. The diagonal prior
    // gives larger price legs a correspondingly larger penalty, keeps
    // sparse markets close to the initial model and makes pivots positive.
    fn solve(&mut self, scale: f64) {
        const SIZE: Legs = [0.012, 0.028, 0.040, 0.055, 0.090];
        let mut a = self.cross;
        let mut b = self.residual;
        for i in 0..5 {
            a[i][i] += scale * SIZE[i] * SIZE[i];
        }
        for i in 0..5 {
            let pivot = a[i][i];
            for j in i + 1..5 {
                let factor = a[j][i] / pivot;
                for k in i + 1..5 {
                    a[j][k] -= factor * a[i][k];
                }
                b[j] -= factor * b[i];
            }
        }
        for i in (0..5).rev() {
            for j in i + 1..5 {
                b[i] -= a[i][j] * b[j];
            }
            b[i] /= a[i][i];
        }
        self.adjustment = b;
    }

    fn score(&self, signal: Signal) -> f64 {
        let delta: f64 = signal
            .legs
            .iter()
            .zip(self.adjustment)
            .map(|(x, k)| x * k)
            .sum();
        signal.prior + 0.52 * delta.clamp(-0.65, 0.65)
    }
}

#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
struct Record {
    tick: Tick,
    market: Signal,
    relative: Vec<Signal>,
}

// Save observations in tradable time. Only mature examples can train a
// coefficient. Pool only *relative* returns across names, keeping the
// response to the common market separate.
#[derive(Default)]
#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
struct Calibration {
    common: Fit,
    relative: Fit,
    samples: std::collections::VecDeque<Record>,
    next: Tick,
    refit: Tick,
}

impl Calibration {
    fn update(&mut self, now: Tick, open: Tick, market: Signal, lines: &[Line]) {
        if now < self.next {
            return;
        }
        let step = (open / 120).max(1);
        let horizon = (open * 3 / 4).max(step);
        self.next = now.saturating_add(step);
        while self
            .samples
            .front()
            .is_some_and(|v| now.saturating_sub(v.tick) >= horizon + step * 2)
        {
            self.samples.pop_front();
        }
        let mut record = if self
            .samples
            .front()
            .is_some_and(|v| now.saturating_sub(v.tick) >= horizon)
        {
            let mut sample = self.samples.pop_front().unwrap();
            {
                let w = step as f64 / (7. * open as f64);
                self.common.learn(sample.market, market.level, w);
                for (&old, line) in sample.relative.iter().zip(lines) {
                    self.relative
                        .learn(old, line.ma[0] - market.level, w / lines.len() as f64);
                }
                if now >= self.refit {
                    self.common.solve(0.45);
                    self.relative.solve(0.16);
                    self.refit = now.saturating_add((open / 10).max(1));
                }
            }
            sample.relative.clear();
            sample
        } else {
            Record {
                tick: now,
                market,
                relative: Vec::with_capacity(lines.len()),
            }
        };
        record.tick = now;
        record.market = market;
        record.relative.extend(lines.iter().map(|line| line.signal));
        self.samples.push_back(record);
    }
}

// Estimate demand from two distinct public trading styles in the released
// games. Tide reacts to a rolling index model. South rotates faster into
// laggards and can stay there. These are pressure estimates, not positions.
type Trend = [f64; 12];
type Strip = [f64; 7];

#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
struct MarketResponse {
    inverse: [Strip; 7],
    beta: Strip,
    next: Tick,
    history: std::collections::VecDeque<(Tick, f64, Strip)>,
}

impl MarketResponse {
    // Use the published v3 trend prior. Fit its response to new *public*
    // returns with a 1.5 session delay. No rival observations are available.
    const WIDTH: Strip = [0.008, 0.014, 0.028, 0.045, 0.040, 0.043, 0.052];

    fn new() -> Self {
        let slope = [2.35, -1.85, 0.85, 0.70, -4.55, 0.78, 0.0];
        Self {
            inverse: std::array::from_fn(|i| {
                let mut row = [0.; 7];
                row[i] = 1. / 32.;
                row
            }),
            beta: std::array::from_fn(|j| Self::WIDTH[j] * slope[j]),
            next: 0,
            history: std::collections::VecDeque::new(),
        }
    }

    fn score(&mut self, t: Tick, open: Tick, avg: Trend) -> f64 {
        let dot = |a: Strip, b: Strip| a.iter().zip(b).map(|(x, y)| x * y).sum::<f64>();
        let spread: Strip = std::array::from_fn(|j| avg[j] - avg[j + 1]);
        let curve = std::array::from_fn(|j| (spread[j] / Self::WIDTH[j]).clamp(-4., 4.));
        if t >= self.next && t >= open / 32 {
            let stride = (open / 24).max(1);
            self.next = t.saturating_add(stride);
            while self.history.front().is_some_and(|x| x.0 <= t) {
                let (due, past, old) = self.history.pop_front().unwrap();
                if t - due >= stride {
                    continue;
                }
                let delta = (avg[0] - past - dot(old, self.beta)).clamp(-0.18, 0.18);
                let z = self.inverse.map(|row| dot(row, old));
                let memory = 0.997;
                let denominator = memory + dot(z, old).max(0.);
                let mut peak = 0.40_f64;
                for (j, row) in self.inverse.iter_mut().enumerate() {
                    let weight = z[j] / denominator;
                    self.beta[j] += delta * weight;
                    for (value, v) in row.iter_mut().zip(z) {
                        *value = (*value - weight * v) / memory;
                    }
                    peak = peak.max(row[j]);
                }
                if peak > 0.40 {
                    for x in self.inverse.iter_mut().flatten() {
                        *x *= 0.40 / peak;
                    }
                }
            }
            self.history
                .push_back((t.saturating_add(open + open / 2), avg[0], curve));
        }
        let impulse = 1.25 * spread[0] + 1.65 * spread[1] + 0.70 * spread[2];
        (1.6 * dot(curve, self.beta) + 1.65 * impulse).clamp(-0.32, 0.32)
    }
}

#[derive(Clone, Copy, Default)]
struct Intent {
    tide: f64,
    south: f64,
}

impl Intent {
    fn update(&mut self, new: Self, rate: f64) {
        self.tide += (new.tide - self.tide) * rate;
        self.south += (new.south - self.south) * rate;
    }

    fn competition(self, sign: f64) -> f64 {
        // Small apparent changes in Tide demand often go unfilled.
        let tide = self.tide * (0.25 + 1.35 * self.tide * self.tide);
        sign * (0.58 * tide + 0.42 * self.south)
    }

    // Large, synchronized waves lasted much longer in the released
    // paths. Treat their turning points as a separate source of risk.
    fn momentum(self) -> f64 {
        (0.039 + 0.17 * self.tide * self.tide) * self.tide - 0.019 * self.south
    }
}

#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
struct Pressure {
    avg: Trend,
    jump: f64,
    absorbed: Intent,
    partial: Intent,
    settled: Intent,
    intent: Intent,
    slow: Intent,
    fast: f64,
}

impl Pressure {
    fn new(price: Price) -> Self {
        Self {
            avg: [(price.max(1) as f64).ln(); 12],
            jump: 0.,
            absorbed: Intent::default(),
            partial: Intent::default(),
            settled: Intent::default(),
            slow: Intent::default(),
            fast: 0.,
            intent: Intent::default(),
        }
    }

    fn rates(open: Tick) -> Trend {
        let day = open as f64;
        let horizons = [12., 48., 120., 300., 760., 1800., 6400., 20000.];
        let periods = [0.018, 0.27, 1.25, 17.];
        std::array::from_fn(|j| {
            if j < 8 {
                1. / (1. + horizons[j] * day / 960.)
            } else {
                (1. / (periods[j - 8] * day)).min(1.)
            }
        })
    }

    fn observe(&mut self, book: &BookView, rates: Trend) -> f64 {
        let mark = book.mark.max(1) as f64;
        let mid = match (book.best_bid(), book.best_ask()) {
            (Some(b), Some(a)) if b < a => (a + b) as f64 * 0.5,
            _ => mark,
        };
        let quote = (0.75 * mark + 0.25 * mid.clamp(mark * 0.99, mark * 1.01)).ln();
        let spot = mark.ln();
        for (j, (x, rate)) in self.avg.iter_mut().zip(rates).enumerate() {
            let p = if j < 8 { quote } else { spot };
            *x += rate * (p - *x);
        }
        self.jump = spot - self.avg[8];
        spot
    }

    fn infer(&mut self, references: Trend, wave: f64, broad: f64, shock: f64, dt: f64) {
        let rel = |j: usize| self.avg[j] - references[j];
        let premium = rel(0) - 0.4 * rel(6) - 0.6 * rel(7);
        let pulse = rel(0) - rel(1) - 0.42 * (rel(1) - rel(2)) - 0.25 * (rel(2) - rel(3));
        let tide = wave - 0.45 * premium.clamp(-0.19, 0.19) + 0.9 * pulse.clamp(-0.010, 0.010);
        let south = broad
            + 1.14 * (rel(11) - rel(8)).clamp(-0.20, 0.20)
            + 1.26 * (rel(9) - rel(8)).clamp(-0.075, 0.075);

        // A large desired holding does not imply a new bid. Inventory
        // changes slowly under ticket limits. Discount the pressure already
        // absorbed over roughly 3/4 and 1 session and allow for saturation.
        let t = 0.30 * tide + 0.70 * tide.clamp(-0.070, 0.115);
        let s = 0.30 * south + 0.70 * south.clamp(-0.041, 0.129);
        // Pace is not observed. Average three estimates of the demand
        // left after fast, ordinary and slow execution.
        let a = 0.50 * (t - self.absorbed.tide)
            + 0.25 * (t - self.partial.tide)
            + 0.25 * (t - self.settled.tide);
        let b = 0.45 * (s - self.absorbed.south)
            + 0.25 * (s - self.partial.south)
            + 0.30 * (s - self.settled.south);
        self.absorbed.tide += dt / (0.75 + dt) * (t - self.absorbed.tide);
        self.absorbed.south += dt / (1.10 + dt) * (s - self.absorbed.south);
        let target = Intent { tide: t, south: s };
        self.partial.update(target, dt / (0.25 + dt));
        self.settled.update(target, dt / (2.30 + dt));
        // The measured flow starts after this tick. Extrapolate common
        // drift. South tends to rotate against sudden local moves.
        let local = (self.jump - shock).clamp(-0.009, 0.009);
        let squash = |x: f64| x / (0.036 + x.abs());
        self.intent = Intent {
            tide: squash(a + 1.5 * shock - 0.50 * local - 0.04 * tide),
            south: squash(b + 4.5 * shock - 2.0 * local + 0.08 * south),
        };
        self.slow.update(self.intent, dt / (0.52 + dt));
        self.fast += (self.intent.tide - self.fast) * dt / (0.10 + dt);
    }

    // A new counterparty can help a move. If an isolated buying program
    // has been visible for a while, prefer to sell into it. Keep this
    // stock selection effect separate from market-wide momentum.
    fn local(&self) -> f64 {
        -0.02 * self.intent.tide + 0.04 * self.intent.south
            - 0.07 * self.fast
            - 0.09 * self.slow.tide
            - 0.06 * self.slow.south
    }
}

#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
struct Line {
    pressure: Pressure,
    gap_now: f64,
    signal: Signal,
    base: Qty,
    ma: Curve,
    filled: Qty,
    external: f64,
    credit: f64,
}

impl Line {
    fn new(base: Qty, price: Price) -> Self {
        Self {
            base,
            signal: Signal::new([0.; 6], 0.),
            pressure: Pressure::new(price),
            gap_now: 0.,
            ma: [(price.max(1) as f64).ln(); 6],
            filled: 0,
            external: 10. * base as f64,
            credit: 0.,
        }
    }

    fn update(&mut self, book: &BookView, traded: Qty, dt: f64, rates: Curve) {
        let mark = book.mark.max(1) as f64;
        let last = (book.last as f64).clamp(mark * 0.987, mark * 1.013);
        let p = (0.55 * mark + 0.45 * last).ln();
        for (avg, k) in self.ma.iter_mut().zip(rates) {
            *avg += (p - *avg) * k;
        }
        // A crowded tape can omit prints, including ours. Never use our
        // own executions as evidence of liquidity in the next order.
        self.gap_now = p - self.ma[0];
        let others = (traded - self.filled).max(0) as f64;
        self.external += (others - dt * self.external) / (1.5 + dt);
        self.credit = (self.credit + 0.58 * others - self.filled as f64).clamp(-80., 78.);
        self.filled = 0;
    }

    fn observe_relative(&mut self, index: Curve) {
        let rel = |j: usize| self.ma[j] - index[j];
        let premium = (rel(0) - 0.2 * rel(4) - 0.8 * rel(5)).clamp(-0.25, 0.25);
        // A short reversal can be part of a longer rotation. Fade the
        // recent extension and allow for the direction of the prior move.
        let swing = rel(1) - rel(2);
        let prior = rel(2) - rel(3);
        let old = rel(3) - rel(4);
        let pulse = (rel(0) - rel(1)).clamp(-0.03, 0.03);
        let edge =
            -1.06 * premium - 0.60 * pulse - swing + 2.0 * prior - old - 0.25 * (rel(4) - rel(5));
        self.signal = Signal::new(std::array::from_fn(rel), edge);
    }

    fn capacity(&self, equity: Money, mark: Price) -> f64 {
        (0.50 * equity as f64 / mark.max(1) as f64)
            .min(8.0 * self.base as f64)
            .min(1.15 * self.external)
            .max(self.base as f64)
    }
}

// An index built from log price averages keeps a high-priced stock
// from setting the direction for every other name.
fn market(index: Curve) -> f64 {
    let [a, b, c, d, e, f] = index;
    (0.95 * (a - b) + 0.10 * (b - c) - 0.18 * (c - d) - 0.15 * (d - e) - 0.12 * (e - f))
        .clamp(-0.36, 0.36)
}

struct Plan {
    edge: f64,
    risk: Qty,
    gap: Qty,
    urgency: f64,
}

impl Plan {
    fn new(base: Qty, held: Qty, edge: f64, unit: f64, fee: f64, scale: f64) -> Self {
        let width = 0.022 + 2. * fee;
        let target = |x: f64| {
            let desired = unit * (0.24 + x / 0.130).clamp(0., 1.);
            (base as f64 + scale * (desired - base as f64)).round() as Qty
        };
        let gap = held.clamp(target(edge - width), target(edge + width)) - held;
        Self {
            edge,
            risk: held - base,
            gap,
            urgency: gap.abs() as f64 / unit.max(1.),
        }
    }

    fn reducing(&self) -> bool {
        self.risk != 0 && self.gap.signum() != self.risk.signum()
    }

    fn stale(&self, old: &OpenOrder, t: Tick) -> bool {
        self.gap == 0
            || ((self.gap > 0) != (old.side == Side::Buy))
            || t.saturating_sub(old.placed_tick) >= 4
    }
}

struct Budget {
    room: Qty,
    cash: Money,
    expansion: Money,
    scale: f64,
    log_index: f64,
}

impl Budget {
    fn size(&self, plan: &Plan, credit: f64) -> Qty {
        let reduction = if plan.reducing() { plan.risk.abs() } else { 0 };
        plan.gap
            .abs()
            .min(CLIP)
            .min(self.room + reduction)
            .min(credit.max(0.) as Qty)
    }
}

#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
pub(super) struct Desk {
    response: MarketResponse,
    intent_rates: Trend,
    impulse: f64,
    calibration: Calibration,
    rules: Rules,
    lines: Vec<Line>,
    period: Tick,
    open: Tick,
    last: Tick,
    limit: Qty,
    initial: Money,
    rates: Curve,
}

impl Desk {
    pub(super) fn forecast(&self) -> super::Forecast {
        let mut prediction = [[0.; 5]; 3];
        if self.last >= self.open / 64 {
            for (s, line) in self.lines.iter().take(5).enumerate() {
                prediction[0][s] = line.pressure.intent.tide as f32;
                prediction[2][s] = line.pressure.intent.south as f32;
            }
        }
        prediction
    }

    pub(super) fn new(start: &Start, period: Tick, closed: Tick) -> Self {
        let open = period.saturating_sub(closed).max(1);
        Self {
            response: MarketResponse::new(),
            impulse: 0.,
            intent_rates: Pressure::rates(open),
            calibration: Calibration::default(),
            rules: start.rules.clone(),
            lines: start
                .shares
                .iter()
                .zip(&start.rules.stocks)
                .map(|(&q, s)| Line::new(q, s.initial_price))
                .collect(),
            period: period.max(1),
            open,
            last: 0,
            limit: (3 * start.shares.iter().sum::<Qty>()).min(Qty::from(open) * 42),
            initial: start.cash.max(1),
            rates: SPANS.map(|x| 1. / (1. + x * open as f64 / 960.)),
        }
    }

    fn tradable(&self, t: Tick) -> Tick {
        t / self.period * self.open + (t % self.period).min(self.open)
    }

    // The exchange's mandatory unwind overrides our orders. Ease risk
    // toward the opening basket while we can still choose which orders
    // to work first. Ignore all non-trading intervals.
    fn closing_scale(&self, total: Tick) -> f64 {
        let total = self.tradable(total);
        let unwind = (5 * self.open).min(total / 4);
        let until = total.saturating_sub(unwind).saturating_sub(self.last);
        let horizon = (2 * self.open).min(unwind / 2).max(1);
        (until as f64 / horizon as f64).clamp(0., 1.)
    }

    fn infer(&mut self, o: &Observation, elapsed: Tick) {
        let rates = if elapsed == 1 {
            self.intent_rates
        } else {
            self.intent_rates
                .map(|x| 1. - (1. - x).powf(elapsed as f64))
        };
        let n = self.lines.len().max(1) as f64;
        let mut references = [0.; 12];
        let mut spot = 0.;
        for (line, book) in self.lines.iter_mut().zip(&o.books) {
            spot += line.pressure.observe(book, rates) / n;
            for (avg, x) in references.iter_mut().zip(line.pressure.avg) {
                *avg += x / n;
            }
        }
        let wave = self.response.score(self.last, self.open, references);
        let [a, b, c, d] = [references[8], references[9], references[10], references[11]];
        let broad = 2.65 * (2.65 * (a - b) - 0.54 * (b - c) - 0.07 * (c - d)).clamp(-0.045, 0.045);
        let shock = (spot - a).clamp(-0.0035, 0.0035);
        let dt = elapsed as f64 / self.open as f64;
        let mut crowd = Intent::default();
        for line in &mut self.lines {
            line.pressure.infer(references, wave, broad, shock, dt);
            crowd.tide += line.pressure.intent.tide / n;
            crowd.south += line.pressure.intent.south / n;
        }
        // Follow fresh broad demand, trimming the contribution of an
        // already extended wave. Slower rotation can supply our exit.
        self.impulse = crowd.momentum() - 0.080 * wave;
    }

    fn observe(&mut self, o: &Observation) -> (Curve, Budget) {
        let t = self.tradable(o.tick);
        let elapsed = t.saturating_sub(self.last).max(1);
        self.last = t;
        self.infer(o, elapsed);
        let rates = if elapsed == 1 {
            self.rates
        } else {
            self.rates.map(|x| 1. - (1. - x).powf(elapsed as f64))
        };
        let dt = elapsed as f64 / self.open as f64;
        for f in &o.fills {
            self.lines[f.stock].filled += f.qty;
        }
        let mut index = [0.; 6];
        let count = self.lines.len().max(1) as f64;
        // Different names cannot net for exit capacity. Pending sales
        // neither free up that capacity nor supply purchase funds.
        let mut used = o.open_orders.iter().map(|z| z.remaining).sum::<Qty>();
        let mut cover = 0;
        let mut capital = o.account.cash;
        for (s, line) in self.lines.iter_mut().enumerate() {
            let b = &o.books[s];
            line.update(b, o.trades[s].iter().map(|x| x.qty).sum(), dt, rates);
            for (avg, x) in index.iter_mut().zip(line.ma) {
                *avg += x / count;
            }
            let risk = o.account.shares[s] - line.base;
            used += risk.abs();
            capital += risk * b.mark;
            cover += (-risk).max(0) * self.rules.buy_reserve_per_share(b.mark);
        }
        let cash = (o.account.cash - o.account.reserved_buy).min(o.account.buying_power);
        // Only the cash left after marking replacement of the entire opening
        // basket can absorb losses. Reduce risk while there is still capital
        // to pay fees and slippage on the real orders restoring the basket.
        let scale = ((capital as f64 / self.initial as f64 - 0.25) / 0.45).clamp(0., 1.);
        let budget = Budget {
            scale,
            log_index: index[0],
            room: (self.limit - used).max(0),
            cash,
            expansion: cash - self.initial / 16 - 2 * cover / 3,
        };
        (index, budget)
    }

    fn quote(
        &self,
        o: &Observation,
        s: usize,
        plan: &Plan,
        budget: &Budget,
    ) -> Option<(f64, Action)> {
        let b = &o.books[s];
        let mark = b.mark.max(1);
        let price = mark as f64;
        let mut qty = budget.size(plan, self.lines[s].credit);
        if qty < 16 || o.open_orders.len() >= self.rules.max_open_orders {
            return None;
        }
        let (bid, ask) = (b.bids.first()?, b.asks.first()?);
        let spread = ask.price - bid.price;
        let tick = self.rules.tick_size;
        if spread < tick || spread > (mark / 55).max(5 * tick) {
            return None;
        }
        let (side, sign, touch, back, join) = if plan.gap > 0 {
            (
                Side::Buy,
                1.,
                ask,
                b.asks.get(1),
                (bid.price + tick).min(ask.price - tick),
            )
        } else {
            (
                Side::Sell,
                -1.,
                bid,
                b.bids.get(1),
                (ask.price - tick).max(bid.price + tick),
            )
        };
        let urgency = plan.urgency;
        let cost = sign * (touch.price - mark) as f64 / price;
        // Work patient quotes unless the visible opportunity pays
        // for crossing now. Reserve urgency for a large rotation.
        // Front-run competition for a scarce quote. If their likely
        // direction supplies the stock we want, leave a bid or offer.
        let competition = self.lines[s].pressure.intent.competition(sign);
        let limit = (0.00045 + 0.0024 * urgency + 0.00165 * competition).clamp(-0.0005, 0.004);
        let cross = cost <= limit && (urgency + 0.22 * competition >= 0.21 || cost < 0.);
        let mut at = join;
        let mut visible = 0;
        if cross {
            at = touch.price;
            visible = touch.qty;
            if let Some(level) = back {
                if visible < qty
                    && urgency + 0.20 * competition > 0.65
                    && sign * (level.price - mark) as f64 / price <= limit
                {
                    at = level.price;
                    visible += level.qty;
                }
            }
        }
        if sign * (at - mark) as f64 / price > 0.008 {
            return None;
        }
        if side == Side::Buy {
            let budget = if plan.risk < 0 {
                qty = qty.min(-plan.risk);
                budget.cash
            } else {
                budget.expansion
            };
            qty = qty.min(budget / self.rules.buy_reserve_per_share(at));
        } else {
            qty = qty.min(o.account.sellable[s]);
        }
        if qty <= 0 {
            return None;
        }
        // A ticket is limited by share count. Give a
        // modest preference to a comparable opportunity in a pricier stock.
        let weight = (0.72 * (self.lines[s].ma[0] - budget.log_index))
            .exp()
            .clamp(0.72, 1.6);
        let priority = 0.25
            + 0.24 * competition
            + 1.55 * urgency
            + 1.3 * (sign * plan.edge).clamp(-0.2, 0.4)
            + 0.38 * qty as f64 / CLIP as f64
            + 0.28 * visible.min(qty) as f64 / CLIP as f64
            - 38. * cost
            + if plan.reducing() { 0.1 } else { 0. };
        Some((priority * weight, Action::limit(s, side, at, qty)))
    }

    pub(super) fn decide(&mut self, o: &Observation) -> Vec<Action> {
        let (index, budget) = self.observe(o);
        if self.last < self.open / 64 {
            return vec![];
        }
        for line in &mut self.lines {
            line.observe_relative(index);
        }
        let mut pulse = 0.;
        let mut selection = 0.;
        let n = self.lines.len().max(1) as f64;
        for line in &self.lines {
            pulse += line.gap_now / n;
            selection += line.pressure.local() / n;
        }
        for line in &mut self.lines {
            line.signal.prior += 3. * (line.gap_now - pulse) + line.pressure.local() - selection;
        }
        let signal = Signal::new(index, market(index) + 4. * pulse + self.impulse);
        self.calibration
            .update(self.last, self.open, signal, &self.lines);
        let bias = self.calibration.common.score(signal).clamp(-0.36, 0.36);
        let scale = self.closing_scale(o.ticks_total).min(budget.scale);
        let mut best = 0.;
        let mut order = None;
        let mut cancel = None;
        for (s, line) in self.lines.iter().enumerate() {
            let mark = o.books[s].mark.max(1);
            let fee = (self.rules.buy_reserve_per_share(mark) - mark) as f64 / mark as f64;
            let edge = bias + self.calibration.relative.score(line.signal);
            let unit = line.capacity(o.account.equity, mark);
            let plan = Plan::new(line.base, o.account.shares[s], edge, unit, fee, scale);
            if let Some(old) = o.open_orders.iter().find(|x| x.stock == s) {
                if plan.stale(old, o.tick) {
                    cancel.get_or_insert(Action::Cancel {
                        order_id: old.order_id,
                    });
                }
                continue;
            }
            if let Some((priority, ticket)) = self.quote(o, s, &plan, &budget) {
                if priority > best {
                    best = priority;
                    order = Some(ticket);
                }
            }
        }
        cancel.into_iter().chain(order).collect()
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    use crate::news_test_support::{observation, start};
    use bot_api::{Level, Trade};

    fn setup() -> (Desk, Observation) {
        let mut s = start();
        s.cash = 18_000_000;
        s.shares = vec![3000; 5];
        s.rules.stocks.resize(5, s.rules.stocks[0].clone());
        for info in &mut s.rules.stocks {
            info.initial_price = 1200;
        }
        s.rules.min_fee_per_share = 1;
        s.rules.trade_fee_bps = 2;
        s.rules.tick_size = 1;
        s.rules.ticks_total = 600000;
        let mut o = observation(0, true);
        o.ticks_total = s.rules.ticks_total;
        o.account.cash = s.cash;
        o.account.equity = 2 * s.cash;
        o.account.reserved_buy = 0;
        o.account.buying_power = s.cash;
        o.account.shares = s.shares.clone();
        o.account.sellable = s.shares.clone();
        o.open_orders.clear();
        o.fills.clear();
        o.books = vec![
            BookView {
                mark: 1200,
                last: 1200,
                bids: vec![Level {
                    price: 1199,
                    qty: 40
                }],
                asks: vec![Level {
                    price: 1201,
                    qty: 40
                }],
                ..Default::default()
            };
            5
        ];
        o.trades = vec![
            vec![Trade {
                tick: 0,
                price: 1200,
                qty: 120,
                aggressor: Side::Buy
            }];
            5
        ];
        (Desk::new(&s, 1200, 240), o)
    }

    #[test]
    fn public_move_produces_independent_bounded_views() {
        let (mut desk, mut o) = setup();
        assert_eq!(desk.forecast(), [[0.; 5]; 3]);
        for t in 0..100 {
            o.tick = t;
            for (s, book) in o.books.iter_mut().enumerate() {
                let p = if s == 0 {
                    1200 - t as Price / 2
                } else {
                    1200 + t as Price / 4
                };
                book.last = p;
                book.mark = p;
                book.bids[0].price = p - 1;
                book.asks[0].price = p + 1;
            }
            desk.decide(&o);
        }
        let f = desk.forecast();
        assert_eq!(f[1], [0.; 5]);
        assert!(f.iter().flatten().all(|v| v.abs() <= 1.));
        assert!(f[0][0] > 0. && f[2][0] > f[2][1]);
        assert_ne!(f[0], f[2]);
    }

    #[test]
    fn a_constant_target_loses_its_power_to_predict_flow() {
        let mut p = Pressure::new(1200);
        let avg = p.avg;
        p.infer(avg, 0.09, -0.06, 0., 0.01);
        let first = p.intent;
        assert!(first.tide > 0. && first.south < 0.);
        for _ in 0..700 {
            p.infer(avg, 0.09, -0.06, 0., 0.01);
        }
        assert!(p.intent.tide.abs() < first.tide / 4.);
        assert!(p.intent.south.abs() < first.south.abs() / 4.);
    }

    #[test]
    fn expected_competition_changes_a_real_limit_order() {
        let (mut desk, o) = setup();
        let (_, budget) = desk.observe(&o);
        let plan = Plan::new(3000, 3000, 0.05, 10000., 0.001, 1.);
        let mut quote = |tide: f64, south: f64| {
            desk.lines[0].pressure.intent = Intent { tide, south };
            let (_, action) = desk.quote(&o, 0, &plan, &budget).unwrap();
            match action {
                Action::Limit {
                    price,
                    side: Side::Buy,
                    ..
                } => price,
                _ => panic!("expected a bid"),
            }
        };
        assert_eq!(quote(-0.8, -0.8), 1200);
        assert_eq!(quote(0.8, 0.8), 1201);
        assert!(quote(0.8, 0.) > quote(-0.8, 0.));
        assert!(quote(0., 0.8) > quote(0., -0.8));
    }

    #[test]
    fn fresh_momentum_cedes_to_a_later_reversal() {
        let mut x = [0.; 6];
        x[0] = 0.025;
        assert!(market(x) > 0.);
        x[1] = 0.025;
        x[2] = 0.025;
        assert!(market(x) < 0.);
    }

    #[test]
    fn maturity_prevents_immediate_training_on_a_price_leg() {
        let mut model = Calibration::default();
        let first = Signal::new([0.02, 0., 0., 0., 0., 0.], 0.0);
        let later = Signal::new([0.05; 6], 0.0);
        model.update(0, 960, first, &[]);
        model.update(712, 960, later, &[]);
        assert_eq!(model.common.score(first), 0.);
        model.update(720, 960, later, &[]);
        assert!(model.common.score(first) > 0.);
        assert_eq!(model.relative.score(first), 0.);
        let old = model.common.score(first);
        model.update(3000, 960, later, &[]);
        assert_eq!(model.common.score(first), old);
        assert_eq!(model.samples.len(), 1);
    }

    #[test]
    fn common_trend_never_changes_the_relative_signal() {
        let mut line = Line::new(3000, 1200);
        line.ma = [7.2, 7.17, 7.14, 7.11, 7.05, 7.0];
        line.observe_relative(line.ma);
        assert_eq!(line.signal.legs, [0.; 5]);
        assert_eq!(line.signal.prior, 0.);
    }

    #[test]
    fn own_receipts_do_not_supply_external_volume() {
        let mut line = Line::new(3000, 1200);
        line.filled = 40;
        let b = BookView {
            mark: 1200,
            last: 1200,
            ..Default::default()
        };
        line.update(&b, 40, 0.01, [0.1; 6]);
        assert_eq!(line.credit, -40.);
        line.update(&b, 12, 0.01, [0.1; 6]);
        assert!(line.credit < 0.);
        line.update(&b, 500, 0.01, [0.1; 6]);
        assert!(line.credit >= 40.);
    }

    #[test]
    fn inventory_ramp_uses_only_open_time() {
        let (mut desk, o) = setup();
        let n = desk.tradable(o.ticks_total);
        desk.last = n - 8 * desk.open;
        assert_eq!(desk.closing_scale(o.ticks_total), 1.);
        desk.last = n - 6 * desk.open;
        assert_eq!(desk.closing_scale(o.ticks_total), 0.5);
        desk.last = n - 5 * desk.open;
        assert_eq!(desk.closing_scale(o.ticks_total), 0.);
        assert_eq!(desk.tradable(959) + 1, desk.tradable(1200));
        assert_eq!(desk.tradable(960), desk.tradable(1200));
    }

    #[test]
    fn pending_orders_cost_room_but_can_still_reduce_exposure() {
        let (mut desk, mut o) = setup();
        o.account.shares[0] += desk.limit - 25;
        o.open_orders.push(OpenOrder {
            stock: 1,
            remaining: 25,
            side: Side::Buy,
            price: 1199,
            ..Default::default()
        });
        let (_, budget) = desk.observe(&o);
        assert_eq!(budget.room, 0);
        let buy = Plan::new(3000, 3000, 1., 10000., 0.001, 1.);
        assert_eq!(budget.size(&buy, 90.), 0);
        let trim = Plan::new(3000, 3020, -1., 10000., 0.001, 1.);
        assert_eq!(budget.size(&trim, 90.), 20);
    }

    #[test]
    fn reduced_capital_protects_replacement_of_the_opening_basket() {
        let (mut desk, mut o) = setup();
        let (_, full) = desk.observe(&o);
        assert_eq!(full.scale, 1.);
        o.account.shares[0] -= 2500;
        o.account.cash += 2500 * 1200;
        let (_, unchanged) = desk.observe(&o);
        assert_eq!(unchanged.scale, 1.);
        o.account.cash -= desk.initial / 2;
        let (_, lower) = desk.observe(&o);
        assert!(lower.scale > 0. && lower.scale < 1.);
        o.account.cash -= desk.initial / 3;
        let (_, stressed) = desk.observe(&o);
        assert_eq!(stressed.scale, 0.);
        let restore = Plan::new(3000, 500, -1., 12000., 0.001, stressed.scale);
        assert_eq!(restore.gap, 2500);
    }

    #[test]
    fn thin_outside_turnover_keeps_the_first_ticket_small() {
        let (mut desk, mut o) = setup();
        o.trades[0][0].qty = 60;
        let (_, budget) = desk.observe(&o);
        let buy = Plan::new(3000, 3000, 1., 10000., 0.001, 1.);
        let (_, action) = desk.quote(&o, 0, &buy, &budget).unwrap();
        assert!(matches!(
            action,
            Action::Limit {
                stock: 0,
                qty: 34,
                side: Side::Buy,
                ..
            }
        ));
    }

    #[test]
    fn expensive_quotes_and_unsettled_cash_do_not_fund_a_purchase() {
        let (mut desk, mut o) = setup();
        let (_, budget) = desk.observe(&o);
        let buy = Plan::new(3000, 3000, 1., 10000., 0.001, 1.);
        let (_, action) = desk.quote(&o, 0, &buy, &budget).unwrap();
        assert!(matches!(
            action,
            Action::Limit {
                stock: 0,
                qty: 40,
                side: Side::Buy,
                ..
            }
        ));
        o.books[0].asks[0].price = 1400;
        assert!(desk.quote(&o, 0, &buy, &budget).is_none());
        o.books[0].asks[0].price = 1201;
        o.account.reserved_buy = o.account.cash;
        let (_, budget) = desk.observe(&o);
        assert!(desk.quote(&o, 0, &buy, &budget).is_none());
    }
}
