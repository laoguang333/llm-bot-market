//! 北辰 — trade the turn of a broad move and recycle inventory across
//! stocks as relative price gaps close. Positioning takes time at one
//! ticket per tick, so recent momentum and the older swing have opposite
//! signs for both the index and the individual name.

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
        signal.prior + 0.73 * delta.clamp(-0.65, 0.65)
    }
}

struct Record {
    tick: Tick,
    market: Signal,
    relative: Vec<Signal>,
}

// Save observations in tradable time. Only mature examples can train a
// coefficient. Pool only *relative* returns across names, keeping the
// response to the common market separate.
#[derive(Default)]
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

struct Line {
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
        let others = (traded - self.filled).max(0) as f64;
        self.external += (others - dt * self.external) / (1.5 + dt);
        self.credit = (self.credit + 0.39 * others - self.filled as f64).clamp(-80., 46.);
        self.filled = 0;
    }

    fn observe_relative(&mut self, index: Curve) {
        let rel = |j: usize| self.ma[j] - index[j];
        let premium = (rel(0) - 0.2 * rel(4) - 0.8 * rel(5)).clamp(-0.25, 0.25);
        // Favor a reversal of the last relative swing. A more established
        // trend reduces the discount contributed by this single swing.
        let swing = rel(1) - rel(2);
        let prior = rel(2) - rel(3);
        let old = rel(3) - rel(4);
        let pulse = (rel(0) - rel(1)).clamp(-0.03, 0.03);
        let edge = -0.82 * premium + 0.60 * pulse - 2.2 * swing + 0.9 * prior
            - 0.25 * old
            - 0.10 * (rel(4) - rel(5));
        self.signal = Signal::new(std::array::from_fn(rel), edge);
    }

    fn capacity(&self, equity: Money, mark: Price) -> f64 {
        (0.50 * equity as f64 / mark.max(1) as f64)
            .min(5.5 * self.base as f64)
            .min(1.15 * self.external)
            .max(self.base as f64)
    }
}

// An index built from log price averages keeps a high-priced stock
// from setting the direction for every other name.
fn market(index: Curve) -> f64 {
    let [a, b, c, d, e, f] = index;
    (6.3 * (a - b) - 0.85 * (b - c) - 1.3 * (c - d) - 0.68 * (d - e) - 0.08 * (e - f))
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
        let width = 0.019 + 2. * fee;
        let target = |x: f64| {
            let desired = unit * (0.32 + x / 0.175).clamp(0., 1.);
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
            || t.saturating_sub(old.placed_tick) >= 8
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

pub(super) struct Desk {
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
    // The released v3 desk abstains. Replace in the private entry.
    pub(super) fn forecast(&self) -> super::Forecast {
        [[0.0; 5]; 3]
    }

    pub(super) fn new(start: &Start, period: Tick, closed: Tick) -> Self {
        let open = period.saturating_sub(closed).max(1);
        Self {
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

    fn observe(&mut self, o: &Observation) -> (Curve, Budget) {
        let t = self.tradable(o.tick);
        let elapsed = t.saturating_sub(self.last).max(1);
        self.last = t;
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
        let limit = (0.00045 + 0.0024 * urgency).min(0.004);
        let cross = cost <= limit && (urgency >= 0.21 || cost < 0.);
        let mut at = join;
        let mut visible = 0;
        if cross {
            at = touch.price;
            visible = touch.qty;
            if let Some(level) = back {
                if visible < qty
                    && urgency > 0.93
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
        let weight = (0.45 * (self.lines[s].ma[0] - budget.log_index))
            .exp()
            .clamp(0.80, 1.35);
        let priority = 0.25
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
        let signal = Signal::new(index, market(index));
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
    fn broad_move_and_late_extension_have_opposite_signs() {
        let mut x = [0.; 6];
        x[0] = 0.025;
        assert!(market(x) > 0.);
        x[1] = 0.025;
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
        o.trades[0][0].qty = 80;
        let (_, budget) = desk.observe(&o);
        let buy = Plan::new(3000, 3000, 1., 10000., 0.001, 1.);
        let (_, action) = desk.quote(&o, 0, &buy, &budget).unwrap();
        assert!(matches!(
            action,
            Action::Limit {
                stock: 0,
                qty: 31,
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
