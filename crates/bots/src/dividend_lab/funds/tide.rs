//! 潮汐. Infer which of the two public strategies is likely to be trading
//! each name, then choose between taking a turn with them and supplying it.
//! Estimates use anonymous prices, prints and our own receipts only.
use bot_api::{Action, BookView, Money, Observation, Qty, Rules, Side, Start, Tick};

const N: usize = 5;
const CLIP: Qty = 40;
// Time constants in open ticks of the standard session. Rest hours do not
// advance prices, projected inventories or participation credit.
const SPANS: [f64; 10] = [5., 13., 60., 92., 170., 265., 360., 705., 1540., 14500.];
type Curve = [f64; 10];

#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
struct Line {
    refs: Curve,
    base: Qty,
    credit: f64,
    daily: f64,
    pressure: f64,
    north: f64,
    south: f64,
}

impl Line {
    fn new(base: Qty, price: Money) -> Self {
        Self {
            refs: [(price.max(1) as f64).ln(); 10],
            base,
            credit: 0.,
            daily: base as f64 * 10.,
            pressure: 0.,
            north: 0.32,
            south: 0.24,
        }
    }

    fn update(&mut self, book: &BookView, rates: &Curve, elapsed: f64, volume: Qty, flow: Qty) {
        let mark = book.mark.max(1) as f64;
        let last = (book.last.max(1) as f64).clamp(0.988 * mark, 1.012 * mark);
        let fast = (0.25 * mark + 0.75 * last).ln();
        let price = (0.75 * mark + 0.25 * last).ln();
        for (j, (avg, k)) in self.refs.iter_mut().zip(rates).enumerate() {
            let quote = if j == 0 { fast } else { price };
            *avg += (quote - *avg) * k;
        }
        let public = volume.max(0) as f64;
        self.daily += (public - self.daily * elapsed) / (2. + elapsed);
        // Receipts are complete but the public tape is capped. Shortfalls
        // have to be earned back from future prints, even for a passive fill.
        self.credit = (self.credit + 0.38 * public).clamp(-80., 82.);
        let pressure = (flow as f64 / (public + 12.)).clamp(-1., 1.);
        self.pressure += (pressure - self.pressure) * rates[1];
    }

    // Approximate the two released trading styles, not individual trades.
    // A preferred allocation is not an order: estimates decay as a desk
    // has time to fill it. Neither balance is ever read from the exchange.
    fn project(&mut self, index: Curve, rel: Curve, elapsed: f64, strength: Peers) -> Peers {
        let [_, a, _, b, _, c, _, d, e, f] = index;
        let [_, x, _, y, _, z, _, w, l, m] = rel;
        // North changes direction sooner; its rotation depends on the
        // phase of the last relative move as well as the overall discount.
        let broad =
            6.3 * (a - b) - 0.85 * (b - c) - 1.30 * (c - d) - 0.68 * (d - e) - 0.08 * (e - f);
        let tilt = -0.82 * (x - 0.2 * l - 0.8 * m) + 0.60 * (x - y) - 2.20 * (y - z)
            + 0.90 * (z - w)
            - 0.25 * (w - l)
            - 0.10 * (l - m);
        let north = (0.32 + (broad + tilt) / 0.175).clamp(0., 1.);
        // South usually takes the other side of a relative stretch. Its
        // demand recedes once even the whole basket is extended.
        let push = (2.65 * (a - c) - 0.54 * (c - e) - 0.07 * (e - f)).clamp(-0.045, 0.045);
        let discount = 1.14 * (m - x).clamp(-0.20, 0.20) + 1.26 * (z - x).clamp(-0.075, 0.075);
        let mut south = (0.24 + (2.65 * push + discount) / 0.17).clamp(0., 1.);
        let stretch = a - e;
        if (south - 0.18) * stretch > 0. {
            south -= ((stretch.abs() - 0.085) / 0.15).clamp(0., 0.75) * (south - 0.18);
        }
        let north = 0.18 + strength.north * (north - 0.18);
        south = 0.18 + strength.south * (south - 0.18);
        let read = |gap: f64| {
            let agree = (gap.signum() * self.pressure).clamp(-0.4, 0.4);
            (gap * (2.1 + 1.2 * agree)).clamp(-1., 1.)
        };
        let peers = Peers {
            north: read(north - self.north),
            south: read(south - self.south),
        };
        self.north += (north - self.north) * elapsed / (0.56 + elapsed);
        self.south += (south - self.south) * elapsed / (0.80 + elapsed);
        peers
    }
}

#[derive(Clone, Copy, Default)]
struct Peers {
    north: f64,
    south: f64,
}

impl Peers {
    // When the two views conflict, prefer North on a broad turn and use
    // South's slower discount signal to decide where to allocate.
    fn lead(self) -> f64 {
        0.65 * self.north + 0.35 * self.south
    }

    // Compare a fresh estimate to the previous hundred tradable ticks.
    // Repeated buying at the end of a rotation is less valuable than a
    // new wave of buying, even at identical current estimates.
    fn advance(&mut self, fresh: Peers, elapsed: f64) -> Peers {
        let k = elapsed / (0.10 + elapsed);
        let next = |old: &mut f64, new: f64| {
            let change = new - *old;
            *old += k * change;
            (new + 0.24 * change).clamp(-1., 1.)
        };
        if fresh.north == 0. && fresh.south == 0. {
            *self = Peers::default();
            return fresh;
        }
        Peers {
            north: next(&mut self.north, fresh.north),
            south: next(&mut self.south, fresh.south),
        }
    }

    fn change(self, prior: Peers) -> f64 {
        if self.north == 0. && self.south == 0. {
            return 0.;
        }
        let aligned = if self.north * self.south > 0. {
            1.
        } else {
            0.45
        };
        aligned * (self.lead() - prior.lead()).clamp(-0.65, 0.65)
    }

    fn support(self) -> f64 {
        if self.north * self.south > 0. {
            self.north.signum() * self.north.abs().min(self.south.abs())
        } else {
            0.
        }
    }
}

// Learn the price response to each public signature. A likely purchase is
// useful only while it still tends to lift the price over our holding period.
// Fit the broad move and the relative spread separately. No inputs from a
// later tick enter a decision; only matured observations enter the fit.
const DIM: usize = 9;
type Features = [f64; DIM];

fn inputs(curve: Curve, peers: Peers) -> Features {
    let [p, a, b, _, c, _, d, e, f, g] = curve;
    [
        (a - b) / 0.006,
        (b - c) / 0.013,
        (c - d) / 0.021,
        (d - e) / 0.032,
        (e - f) / 0.042,
        (f - g) / 0.070,
        (p - a) / 0.0025,
        peers.north / 0.42,
        peers.south / 0.50,
    ]
    .map(|v| v.clamp(-4., 4.))
}

fn dot(x: Features, y: Features) -> f64 {
    x.iter().zip(y).map(|(u, v)| u * v).sum()
}

#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
struct Fit {
    prior: Features,
    delta: Features,
    cross: [Features; DIM],
    target: Features,
}

impl Fit {
    fn new(prior: Features) -> Self {
        Self {
            prior,
            delta: [0.; DIM],
            cross: [[0.; DIM]; DIM],
            target: [0.; DIM],
        }
    }

    fn observe(&mut self, x: Features, y: f64, weight: f64) {
        let err = (y - dot(x, self.prior)).clamp(-0.20, 0.20);
        for i in 0..DIM {
            self.target[i] += weight * (err * x[i] - self.target[i]);
            for (a, v) in self.cross[i].iter_mut().zip(x) {
                *a += weight * (v * x[i] - *a);
            }
        }
    }

    fn solve(&mut self) {
        // Standardised features and a fixed prior keep thin samples well conditioned.
        let mut a = self.cross;
        let mut rhs = self.target;
        for (i, row) in a.iter_mut().enumerate() {
            row[i] += 0.065;
        }
        for i in 0..DIM {
            let pivot = a[i];
            for j in i + 1..DIM {
                let factor = a[j][i] / pivot[i];
                for (v, p) in a[j].iter_mut().zip(pivot).skip(i + 1) {
                    *v -= factor * p;
                }
                rhs[j] -= factor * rhs[i];
            }
        }
        self.delta = [0.; DIM];
        for i in (0..DIM).rev() {
            self.delta[i] = (rhs[i] - dot(a[i], self.delta)) / a[i][i];
        }
    }

    fn edge(&self, x: Features) -> f64 {
        let y = dot(x, self.prior) + 0.83 * dot(x, self.delta).clamp(-0.12, 0.12);
        (2.45 * y).clamp(-0.21, 0.21)
    }
}

#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
struct Sample {
    when: Tick,
    prices: [f64; N + 1],
    x: [Features; N + 1],
}

#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
struct Response {
    common: Fit,
    rotation: Fit,
    history: std::collections::VecDeque<Sample>,
    next: Tick,
    refresh: Tick,
}

impl Response {
    fn new() -> Self {
        Self {
            common: Fit::new([
                0.012, 0.006, 0.004, -0.006, -0.007, -0.004, 0.003, 0.004, 0.002,
            ]),
            rotation: Fit::new([
                -0.001, -0.010, 0.017, 0.008, -0.013, -0.012, 0.002, 0.003, 0.004,
            ]),
            history: std::collections::VecDeque::new(),
            next: 0,
            refresh: 0,
        }
    }

    fn update(&mut self, t: Tick, open: Tick, curves: [Curve; N + 1], views: [Peers; N + 1]) {
        if t < self.next {
            return;
        }
        let step = (open / 40).max(1);
        self.next = t.saturating_add(step);
        let horizon = (open * 3 / 5).max(step);
        let prices = curves.map(|x| x[1]);
        while self
            .history
            .front()
            .is_some_and(|v| t.saturating_sub(v.when) >= horizon)
        {
            let old = self.history.pop_front().unwrap();
            if t - old.when >= horizon + step {
                continue;
            }
            let weight = step as f64 / (open as f64 * 16.);
            self.common
                .observe(old.x[0], prices[0] - old.prices[0], weight);
            for (i, &p) in prices.iter().enumerate().skip(1) {
                self.rotation
                    .observe(old.x[i], p - old.prices[i], weight / N as f64);
            }
            if t >= self.refresh {
                self.common.solve();
                self.rotation.solve();
                self.refresh = t.saturating_add(5 * step);
            }
        }
        self.history.push_back(Sample {
            when: t,
            prices,
            x: std::array::from_fn(|i| inputs(curves[i], views[i])),
        });
    }
}

// A common buyer can retreat after a loss. Mark the two hypothetical
// portfolios against public prices and reduce confidence when one would be
// short of cash. These are estimates, never actual rival account balances.
#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
struct Paper {
    balance: Peers,
    last: [Money; N],
}

impl Paper {
    fn strength(&self, initial: Money) -> Peers {
        let active = |pnl: f64| ((0.74 + pnl / initial as f64) / 0.34).clamp(0.08, 1.);
        Peers {
            north: active(self.balance.north),
            south: active(self.balance.south),
        }
    }

    fn mark(&mut self, stock: usize, mark: Money, base: Qty, old: Peers, new: Peers) {
        let change = (mark - self.last[stock]) as f64;
        self.last[stock] = mark;
        let value = |a: f64, b: f64| {
            let unit = base as f64 * 5.4;
            (unit * a - base as f64) * change - 1.3 * unit * (a - b).abs()
        };
        self.balance.north += value(old.north, new.north);
        self.balance.south += value(old.south, new.south);
    }
}

fn split(index: Curve, lines: &[Line; N], peers: [Peers; N]) -> ([Curve; N + 1], [Peers; N + 1]) {
    let mut curves = [[0.; 10]; N + 1];
    let mut views = [Peers::default(); N + 1];
    curves[0] = index;
    for p in peers {
        views[0].north += p.north / N as f64;
        views[0].south += p.south / N as f64;
    }
    for (i, p) in peers.iter().enumerate() {
        curves[i + 1] = std::array::from_fn(|j| lines[i].refs[j] - index[j]);
        views[i + 1] = Peers {
            north: p.north - views[0].north,
            south: p.south - views[0].south,
        };
    }
    (curves, views)
}

// Liquidity for exiting can disappear well before a slow forecast changes
// sign. Offer part of an extended long to incoming buyers and cover a
// depleted basket while the sellers are still present.
fn trim(index: Curve, projected: Peers) -> f64 {
    let extension = index[1] - index[8];
    let side = extension.signum();
    let crowded = ((extension.abs() - 0.055) / 0.135).clamp(0., 1.);
    let velocity = ((index[1] - index[2]) * side / 0.012).clamp(-1., 1.);
    let others = side * projected.lead();
    let fading = (0.93 - 0.16 * velocity - 0.36 * others).clamp(0.50, 1.);
    side * crowded * fading
}

// The short response model is a poor anchor during multi-session changes
// in inventory. Keep a slower relative-value component. A single shock to
// all five names cancels out before this function is called.
fn value_spread(relative: Curve) -> f64 {
    let mature = relative[9] - relative[8];
    let local = relative[8] - relative[2];
    (0.72 * mature + 0.21 * local).clamp(-0.105, 0.105)
}

struct Signal {
    edge: f64,
    capacity: Qty,
    peers: Peers,
}

impl Signal {
    fn new(bias: f64, drift: f64, peers: Peers, capacity: Qty) -> Self {
        // Join a common leg before it exhausts itself. A conflicting
        // rotation contributes less than two independent sources of buying.
        let edge = bias + drift + 0.010 * peers.lead() + 0.006 * peers.support();
        Self {
            edge,
            capacity,
            peers,
        }
    }

    fn gap(&self, held: Qty, base: Qty, scale: f64, fee: f64, trim: f64) -> Qty {
        let target = |edge: f64| {
            let shares = self.capacity as f64 * (0.245 + edge / 0.175).clamp(0., 1.);
            let risk = shares - base as f64;
            let keep = if trim * risk > 0. {
                1. - trim.abs()
            } else {
                1.
            };
            (base as f64 + risk * scale * keep).round() as Qty
        };
        let band = 0.021 + 2. * fee;
        held.clamp(target(self.edge - band), target(self.edge + band)) - held
    }
}

struct Budget {
    free: Money,
    expansion: Money,
    room: Qty,
    scale: f64,
}

impl Budget {
    fn clip(&self, risk: Qty, gap: Qty, credit: f64) -> Qty {
        let toward = if gap.signum() != risk.signum() {
            risk.abs()
        } else {
            0
        };
        gap.abs()
            .min(CLIP)
            .min(credit as Qty)
            .min(self.room + toward)
    }
}

// Look for a burst of new size *at a price*. The book exposes only
// aggregate quantity. A level merely coming into view behind the old
// quotes, or a change in our own remaining order, is not a new rival.
#[derive(Default)]
#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
struct Queue {
    prev: [bot_api::Level; 2],
}

impl Queue {
    fn added(
        &mut self,
        levels: &[bot_api::Level],
        side: Side,
        ours: Option<&bot_api::OpenOrder>,
    ) -> f64 {
        let mut next = [bot_api::Level::default(); 2];
        let mut total = 0.;
        for (save, &level) in next.iter_mut().zip(levels) {
            *save = level;
            if let Some(q) = ours.filter(|q| q.side == side && q.price == level.price) {
                save.qty = (save.qty - q.remaining).max(0);
            }
            let previous = self.prev.iter().find(|z| z.price == level.price);
            let visible = self.prev.iter().any(|z| {
                z.price > 0
                    && match side {
                        Side::Buy => level.price > z.price,
                        Side::Sell => level.price < z.price,
                    }
            });
            if previous.is_none() && !visible {
                continue;
            }
            let delta = save.qty - previous.map_or(0, |z| z.qty);
            // Several small customers can leave the same footprint.
            // Demand repeated additions before relying on this evidence.
            total += match delta {
                CLIP => 1.,
                33..=39 => 0.56,
                25..=32 | 41..=50 => 0.28,
                _ => 0.,
            };
        }
        self.prev = next;
        total
    }
}

#[derive(Default)]
#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
struct Pressure {
    bid: Queue,
    ask: Queue,
    net: f64,
    size: f64,
}

impl Pressure {
    fn update(&mut self, o: &Observation, s: usize, decay: f64) {
        let ours = o.open_orders.iter().find(|q| q.stock == s);
        let bids = self.bid.added(&o.books[s].bids, Side::Buy, ours);
        let asks = self.ask.added(&o.books[s].asks, Side::Sell, ours);
        self.net = decay * self.net + bids - asks;
        self.size = decay * self.size + bids + asks;
    }

    fn estimate(&self) -> f64 {
        self.net / (3. + self.size)
    }
}

// A large print reveals the direction of a sizeable *resting* order.
// The opposing marketable ticket can also be a research seat. This does
// not identify an owner. Exclude trades against our own resting orders,
// which could otherwise create a spurious ally for the rest of the day.
#[derive(Default)]
#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
struct Evidence {
    imbalance: [f64; N],
    quotes: [Pressure; N],
    last_large: Option<Tick>,
}

impl Evidence {
    fn update(&mut self, o: &Observation, t: Tick, dt: Tick, open: Tick) -> f64 {
        let decay = 1. / (1. + dt as f64 / (open as f64 * 0.066));
        for (s, balance) in self.imbalance.iter_mut().enumerate() {
            *balance *= decay;
            self.quotes[s].update(o, s, decay * decay);
            for print in &o.trades[s] {
                if print.qty < 12 {
                    continue;
                }
                let ours = o.fills.iter().any(|f| {
                    f.maker
                        && f.stock == s
                        && f.side != print.aggressor
                        && f.price == print.price
                        && f.qty == print.qty
                        && f.tick == print.tick
                });
                if ours {
                    continue;
                }
                self.last_large = Some(t);
                let bid = print.aggressor == Side::Sell;
                let size = (print.qty as f64 / 26.).min(1.);
                *balance = (*balance * 0.4 + if bid { size } else { -size }).clamp(-1., 1.);
            }
        }
        // A quiet tape gradually removes confidence instead of declaring a
        // particular account absent after a single lull.
        let age = t.saturating_sub(self.last_large.unwrap_or(0)) as f64 / open as f64;
        (1.45 - 0.48 * age).clamp(0., 1.)
    }

    fn adjust(&self, s: usize, mut p: Peers, weight: f64) -> Peers {
        let nearby = self.quotes[s].estimate();
        let flow = (0.82 * self.imbalance[s] + 1.75 * nearby).clamp(-1., 1.);
        let tilt = (flow * (p.north - p.south)).clamp(-1., 1.);
        // Attribute a larger share of a fresh passive print to the more
        // plausible supplier, without forcing the other desk to agree.
        p.north = weight * (p.north + flow * (0.15 + 0.13 * tilt)).clamp(-1., 1.);
        p.south = weight * (p.south + flow * (0.15 - 0.13 * tilt)).clamp(-1., 1.);
        p
    }
}

#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
pub(super) struct Desk {
    evidence: Evidence,
    prior: [Peers; N],
    period: Tick,
    open: Tick,
    last: Tick,
    rates: Curve,
    lines: [Line; N],
    peers: [Peers; N],
    rules: Rules,
    initial: Money,
    reserve: Money,
    limit: Qty,
    response: Response,
    paper: Paper,
}

impl Desk {
    pub(super) fn forecast(&self) -> super::Forecast {
        [
            [0.; N],
            self.peers.map(|p| p.north as f32),
            self.peers.map(|p| p.south as f32),
        ]
    }

    pub(super) fn new(start: &Start, period: Tick, closed: Tick) -> Self {
        let open = period.saturating_sub(closed).max(1);
        // At most 8.8 shares per open tick on average in the common exit.
        let limit = (3 * start.shares.iter().sum::<Qty>()).min(44 * Qty::from(open));
        Self {
            period: period.max(1),
            open,
            last: 0,
            rates: SPANS.map(|n| 1. / (1. + open as f64 * n / 960.)),
            lines: std::array::from_fn(|i| {
                Line::new(start.shares[i], start.rules.stocks[i].initial_price)
            }),
            peers: [Peers::default(); N],
            rules: start.rules.clone(),
            initial: start.cash.max(1),
            reserve: start.cash / 10,
            limit,
            response: Response::new(),
            evidence: Evidence::default(),
            prior: [Peers::default(); N],
            paper: Paper {
                balance: Peers::default(),
                last: std::array::from_fn(|i| start.rules.stocks[i].initial_price),
            },
        }
    }

    fn open_time(&self, t: Tick) -> Tick {
        t / self.period * self.open + (t % self.period).min(self.open)
    }

    fn observe(&mut self, o: &Observation) -> (Curve, Budget) {
        let now = self.open_time(o.tick);
        let dt = now.saturating_sub(self.last).max(1);
        self.last = now;
        let elapsed = dt as f64 / self.open as f64;
        let rates = if dt == 1 {
            self.rates
        } else {
            self.rates.map(|r| 1. - (1. - r).powf(dt as f64))
        };
        let signed = |side: Side, q: Qty| if side == Side::Buy { q } else { -q };
        let mut own = [0; N];
        let mut active = [0; N];
        for f in &o.fills {
            own[f.stock] += f.qty;
            if !f.maker {
                active[f.stock] += signed(f.side, f.qty);
            }
            self.lines[f.stock].credit -= f.qty as f64;
        }
        let mut index = [0.; 10];
        let mut cover = 0;
        let mut capital = o.account.cash;
        let mut used: Qty = o.open_orders.iter().map(|x| x.remaining).sum();
        for (s, line) in self.lines.iter_mut().enumerate() {
            let book = &o.books[s];
            let (volume, flow) = o.trades[s].iter().fold((0, 0), |(q, v), f| {
                (q + f.qty, v + signed(f.aggressor, f.qty))
            });
            // An aggressive trade that filled our resting order is evidence
            // of outside demand; a print we initiated is not.
            // A capped tape may omit a print that we received in full.
            // Do not turn that discrepancy into apparent opposing pressure.
            let outside = (volume - active[s].abs()).max(0);
            let other_flow = (flow - active[s]).clamp(-outside, outside);
            line.update(book, &rates, elapsed, volume - own[s], other_flow);
            for (u, r) in index.iter_mut().zip(line.refs) {
                *u += r / N as f64;
            }
            let risk = o.account.shares[s] - line.base;
            used += risk.abs();
            capital += risk * book.mark;
            cover += (-risk).max(0) * self.rules.buy_reserve_per_share(book.mark);
        }
        let strength = self.paper.strength(self.initial);
        let confidence = self.evidence.update(o, now, dt, self.open);
        let prior = self.lines.each_ref().map(|line| Peers {
            north: line.north,
            south: line.south,
        });
        let mut demand = Peers::default();
        for (s, line) in self.lines.iter_mut().enumerate() {
            let rel = std::array::from_fn(|j| line.refs[j] - index[j]);
            let view = line.project(index, rel, elapsed, strength);
            let fresh = self.evidence.adjust(s, view, confidence);
            self.peers[s] = self.prior[s].advance(fresh, elapsed);
            let unit = line.base as f64 * 5.4;
            demand.north += unit * (line.north - prior[s].north).abs();
            demand.south += unit * (line.south - prior[s].south).abs();
        }
        // One desk can send one clip across the entire basket each tick.
        // Simultaneous rallies cannot fill five full-size tickets at once.
        let completion = |requested: f64| (CLIP as f64 * dt as f64 / requested.max(1.)).min(1.);
        for (s, line) in self.lines.iter_mut().enumerate() {
            let old = prior[s];
            line.north = old.north + completion(demand.north) * (line.north - old.north);
            line.south = old.south + completion(demand.south) * (line.south - old.south);
            let position = Peers {
                north: line.north,
                south: line.south,
            };
            self.paper
                .mark(s, o.books[s].mark, line.base, old, position);
        }
        if now >= self.response.next {
            let (curves, views) = split(index, &self.lines, self.peers);
            self.response.update(now, self.open, curves, views);
        }
        let free = (o.account.cash - o.account.reserved_buy).min(o.account.buying_power);
        let total = self.open_time(o.ticks_total);
        let exit = (self.open * 5).min(total / 4);
        let remaining = total.saturating_sub(exit).saturating_sub(now);
        let scale = ((capital as f64 / self.initial as f64 - 0.25) / 0.45)
            .min(remaining as f64 / (2 * self.open).min(exit / 2).max(1) as f64)
            .clamp(0., 1.);
        (
            index,
            Budget {
                free,
                expansion: free - self.reserve - cover,
                room: (self.limit - used).max(0),
                scale,
            },
        )
    }

    fn quote(
        &self,
        o: &Observation,
        s: usize,
        gap: Qty,
        signal: &Signal,
        budget: &Budget,
    ) -> Option<(f64, Action)> {
        let line = &self.lines[s];
        let risk = o.account.shares[s] - line.base;
        let mut qty = budget.clip(risk, gap, line.credit);
        if qty < 16 || o.open_orders.len() >= self.rules.max_open_orders {
            return None;
        }
        let b = &o.books[s];
        let (bid, ask) = (b.bids.first()?, b.asks.first()?);
        let mark = b.mark.max(1);
        let tick = self.rules.tick_size;
        let spread = ask.price - bid.price;
        if spread < tick || spread > (mark / 70).max(4 * tick) {
            return None;
        }
        let (side, sign, touch, join) = if gap > 0 {
            (Side::Buy, 1., ask, (bid.price + tick).min(ask.price - tick))
        } else {
            (
                Side::Sell,
                -1.,
                bid,
                (ask.price - tick).max(bid.price + tick),
            )
        };
        // Join a queue if one of the rivals probably wants the other side.
        // A move both are taking should not wait behind their next orders.
        let support = sign * signal.peers.support();
        let competing = sign * signal.peers.lead();
        let rush = (gap.abs() as f64 / signal.capacity.max(1) as f64
            + 0.23 * sign * signal.peers.change(self.prior[s])
            + 0.14 * support
            + 0.12 * competing
            + 0.10 * line.pressure * sign)
            .clamp(0., 1.);
        let cost = sign * (touch.price - mark) as f64 / mark as f64;
        let cross =
            cost <= -0.0006 || (rush > 0.18 && cost <= (0.00055 + 0.0029 * rush).min(0.004));
        let price = if cross { touch.price } else { join };
        if side == Side::Buy {
            let cash = if risk < 0 {
                budget.free
            } else {
                budget.expansion
            };
            qty = qty.min(cash / self.rules.buy_reserve_per_share(price));
            if risk < 0 {
                qty = qty.min(-risk);
            }
        } else {
            qty = qty.min(o.account.sellable[s]);
        }
        if qty <= 0 || sign * (price - mark) as f64 > mark as f64 * 0.009 {
            return None;
        }
        let immediate = if cross {
            qty.min(touch.qty) as f64 / CLIP as f64
        } else {
            0.
        };
        let reducing = risk != 0 && risk.signum() != gap.signum();
        let priority = 0.2
            + 1.45 * rush
            + 1.70 * (sign * signal.edge).clamp(-0.1, 0.3)
            + 0.35 * qty as f64 / CLIP as f64
            + 0.22 * immediate
            - 31. * cost
            + if reducing { 0.14 } else { 0. };
        Some((priority, Action::limit(s, side, price, qty)))
    }

    fn allocate(
        &self,
        o: &Observation,
        index: Curve,
        budget: &Budget,
        peers: [Peers; N],
    ) -> Vec<Action> {
        let (curves, views) = split(index, &self.lines, peers);
        let bias = self.response.common.edge(inputs(index, views[0]));
        let release = trim(index, views[0]);
        let mut priority = 0.;
        let mut best = None;
        let mut cancel = None;
        for (s, line) in self.lines.iter().enumerate() {
            let mark = o.books[s].mark.max(1);
            let fee = (self.rules.buy_reserve_per_share(mark) - mark) as f64 / mark as f64;
            let capacity = (0.48 * o.account.equity.max(0) as f64 / mark as f64)
                .min(6.4 * line.base as f64)
                .min(line.daily)
                .max(line.base as f64) as Qty;
            let shift = self
                .response
                .rotation
                .edge(inputs(curves[s + 1], views[s + 1]));
            let relative = 0.88 * shift + value_spread(curves[s + 1]);
            let acceleration = peers[s].change(self.prior[s]);
            let signal = Signal::new(bias, relative + 0.047 * acceleration, peers[s], capacity);
            let gap = signal.gap(o.account.shares[s], line.base, budget.scale, fee, release);
            if let Some(x) = o.open_orders.iter().find(|x| x.stock == s) {
                if gap == 0
                    || (gap > 0) != (x.side == Side::Buy)
                    || o.tick.saturating_sub(x.placed_tick) >= 7
                    || (x.price - mark).abs() * 1000 > 8 * mark
                {
                    cancel.get_or_insert(Action::Cancel {
                        order_id: x.order_id,
                    });
                }
                continue;
            }
            if let Some((score, order)) = self.quote(o, s, gap, &signal, budget) {
                if score > priority {
                    priority = score;
                    best = Some(order);
                }
            }
        }
        cancel.into_iter().chain(best).collect()
    }

    pub(super) fn decide(&mut self, o: &Observation) -> Vec<Action> {
        let (index, budget) = self.observe(o);
        if self.last < self.open / 32 {
            return Vec::new();
        }
        self.allocate(o, index, &budget, self.peers)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::news_test_support::{observation, start};

    fn setup() -> (Desk, Observation) {
        let mut entry = start();
        entry.rules.stocks.resize(N, entry.rules.stocks[0].clone());
        for stock in &mut entry.rules.stocks {
            stock.initial_price = 1200;
        }
        entry.cash = 18_000_000;
        entry.shares = vec![3000; N];
        entry.rules.min_fee_per_share = 1;
        let mut o = observation(0, true);
        o.books.resize(N, o.books[0].clone());
        o.trades.resize(N, o.trades[0].clone());
        o.account.shares = entry.shares.clone();
        o.account.sellable = entry.shares.clone();
        o.account.cash = entry.cash;
        o.account.equity = 36_000_000;
        o.ticks_total = 600_000;
        o.account.buying_power = entry.cash;
        (Desk::new(&entry, 1200, 240), o)
    }

    fn set_prices(o: &mut Observation, tick: Tick, price: Money) {
        o.tick = tick;
        for (b, t) in o.books.iter_mut().zip(&mut o.trades) {
            b.bids[0].price = price - 1;
            b.asks[0].price = price + 1;
            b.mark = price;
            b.last = price;
            t[0].price = price;
            t[0].tick = tick;
            t[0].qty = 70;
        }
    }

    #[test]
    fn follows_a_broad_turn_in_both_directions() {
        let (mut desk, mut o) = setup();
        for t in 0..60 {
            set_prices(&mut o, t, 1200);
            assert!(desk.decide(&o).is_empty());
        }
        for (tick, price, expected) in [(100, 1250, Side::Buy), (195, 1170, Side::Sell)] {
            set_prices(&mut o, tick, price);
            let actions = desk.decide(&o);
            assert!(
                matches!(actions.as_slice(),[Action::Limit{side,qty:1..=CLIP,..}] if *side==expected)
            );
        }
    }

    #[test]
    fn a_missing_stock_is_covered_before_new_risk() {
        let (mut desk, mut o) = setup();
        o.account.cash = desk.reserve + 50_000;
        o.account.shares[0] -= 300;
        set_prices(&mut o, 100, 1250);
        o.books[0].asks.clear();
        assert!(desk.decide(&o).is_empty());
        o.books[0].asks = o.books[1].asks.clone();
        set_prices(&mut o, 101, 1250);
        assert!(matches!(
            desk.decide(&o).as_slice(),
            [Action::Limit {
                stock: 0,
                side: Side::Buy,
                ..
            }]
        ));
    }

    #[test]
    fn own_fills_do_not_refill_the_participation_budget() {
        let (mut desk, mut o) = setup();
        set_prices(&mut o, 100, 1250);
        o.trades.iter_mut().for_each(Vec::clear);
        o.trades[0].push(bot_api::Trade {
            tick: 100,
            price: 1250,
            qty: 22,
            aggressor: Side::Buy,
        });
        o.fills.push(bot_api::Fill {
            order_id: 4,
            stock: 0,
            side: Side::Buy,
            price: 1250,
            qty: 22,
            fee: 22,
            maker: false,
            tick: 100,
        });
        assert!(desk.decide(&o).is_empty());
        assert_eq!(desk.lines[0].credit, -22.);
        assert_eq!(desk.lines[0].pressure, 0.);
    }

    #[test]
    fn outstanding_orders_consume_exit_capacity_but_do_not_block_reductions() {
        let (mut desk, mut o) = setup();
        set_prices(&mut o, 40, 1200);
        o.account.shares[0] += desk.limit - 20;
        o.open_orders.push(bot_api::OpenOrder {
            order_id: 8,
            stock: 1,
            side: Side::Buy,
            price: 1199,
            remaining: 20,
            placed_tick: 32,
        });
        let (_, budget) = desk.observe(&o);
        assert_eq!(budget.room, 0);
        assert_eq!(budget.clip(0, 90, 40.), 0);
        assert_eq!(budget.clip(65, -90, 40.), 40);
        assert_eq!(budget.clip(-12, 90, 40.), 12);
    }

    #[test]
    fn persistent_relative_premium_is_inventory_for_incoming_buyers() {
        let mut weight = [0.; 10];
        weight[8] = 0.09;
        weight[2] = 0.10;
        let offered = value_spread(weight);
        assert!(offered < -0.06);
        assert!(value_spread(weight.map(|v| -v)) > 0.06);
        assert_eq!(value_spread([0.; 10]), 0.);
        let demand = Peers {
            north: 0.60,
            south: 0.45,
        };
        let sell = Signal::new(0.02, offered, demand, 15000);
        assert!(sell.gap(9500, 3000, 1., 0.001, 0.) < 0);
    }

    #[test]
    fn incoming_bids_allow_reductions_before_an_extended_move_turns() {
        let rising = [0.23, 0.22, 0.21, 0.20, 0.19, 0.18, 0.15, 0.08, 0., 0.];
        let bids = Peers {
            north: 0.52,
            south: 0.37,
        };
        let eager = Signal::new(0.22, 0., bids, 16500);
        let hot = trim(rising, bids);
        assert!(hot > 0.5);
        assert!(eager.gap(12000, 3000, 1., 0.001, 0.) > 0);
        assert!(eager.gap(12000, 3000, 1., 0.001, hot) < 0);
        let offered = Signal::new(-0.2, 0., Peers::default(), 16500);
        assert_eq!(offered.gap(12000, 3000, 1., 0.001, hot), -12000);
        assert!(offered.gap(0, 3000, 1., 0.001, -hot) > 0);
        assert_eq!(trim([1.; 10], bids), 0.);
    }

    #[test]
    fn late_buying_should_not_induce_a_fresh_chase() {
        let bid = Peers {
            north: 0.50,
            south: 0.44,
        };
        let mut baseline = Peers::default();
        let first = baseline.advance(bid, 1. / 960.);
        assert!(first.change(baseline) > 0.4);
        for _ in 0..800 {
            baseline.advance(bid, 1. / 960.);
        }
        assert!(bid.change(baseline).abs() < 0.001);
        let slowing = baseline.advance(
            Peers {
                north: 0.25,
                south: 0.20,
            },
            1. / 960.,
        );
        assert!(slowing.support() > 0. && slowing.change(baseline) < -0.20);
        assert_eq!(Peers::default().change(baseline), 0.);
    }

    #[test]
    fn passive_blocks_are_evidence_except_when_the_maker_is_us() {
        let (_, mut o) = setup();
        set_prices(&mut o, 1, 1200);
        for ts in &mut o.trades {
            ts.clear();
        }
        o.trades[1].push(bot_api::Trade {
            tick: 1,
            price: 1200,
            qty: 28,
            aggressor: Side::Sell,
        });
        o.fills.push(bot_api::Fill {
            tick: 1,
            stock: 1,
            price: 1200,
            qty: 28,
            side: Side::Buy,
            order_id: 13,
            fee: 28,
            maker: true,
        });
        let mut e = Evidence::default();
        e.update(&o, 1, 1, 960);
        assert_eq!(e.last_large, None);
        assert_eq!(e.imbalance[1], 0.);
        o.fills.clear();
        o.trades[1][0].tick = 2;
        e.update(&o, 2, 1, 960);
        assert_eq!(e.last_large, Some(2));
        let p = Peers {
            north: 0.3,
            south: -0.4,
        };
        let next = e.adjust(1, p, 1.);
        assert!(next.north > p.north && next.south < 0.);
        assert!(next.north - p.north > next.south - p.south);
        o.trades[1].clear();
        let confidence = e.update(&o, 4002, 4000, 960);
        assert_eq!(confidence, 0.);
        let next = e.adjust(1, p, confidence);
        assert_eq!(next.north, 0.);
        assert_eq!(next.south, 0.);
    }

    #[test]
    fn depth_is_compared_by_price_without_our_own_order() {
        use bot_api::Level;
        let price = 1199;
        let mut queue = Queue::default();
        let level = |price, qty| Level { price, qty };
        let mut our = bot_api::OpenOrder {
            order_id: 14,
            stock: 0,
            side: Side::Buy,
            price,
            remaining: 40,
            placed_tick: 12,
        };
        assert_eq!(queue.added(&[level(price - 1, 40)], Side::Buy, None), 0.);
        assert_eq!(
            queue.added(
                &[level(price, 40), level(price - 1, 40)],
                Side::Buy,
                Some(&our)
            ),
            0.
        );
        our.remaining = 24;
        assert_eq!(
            queue.added(
                &[level(price, 64), level(price - 1, 40)],
                Side::Buy,
                Some(&our)
            ),
            1.
        );
        assert_eq!(
            queue.added(
                &[level(price - 1, 40), level(price - 2, 40)],
                Side::Buy,
                None
            ),
            0.
        );
        assert_eq!(
            queue.added(&[level(price, 40), level(price - 1, 40)], Side::Buy, None),
            1.
        );
        assert_eq!(
            queue.added(&[level(price, 40), level(price - 1, 40)], Side::Buy, None),
            0.
        );
    }

    #[test]
    fn repeated_new_bids_can_change_the_predicted_direction() {
        let (_, mut o) = setup();
        set_prices(&mut o, 1, 1200);
        o.trades.iter_mut().for_each(Vec::clear);
        let mut e = Evidence::default();
        let p = Peers {
            north: -0.08,
            south: -0.45,
        };
        e.update(&o, 1, 1, 960);
        assert!(e.adjust(0, p, 1.).north < 0.);
        for t in 2..9 {
            o.books[0].bids[0].qty += CLIP;
            e.update(&o, t, 1, 960);
        }
        let signal = e.adjust(0, p, 1.);
        assert!(signal.north > 0. && signal.south < 0.);
        assert!(e.adjust(1, p, 1.).north < 0.);
        // Ambiguous depth alone does not justify persistent conviction.
        let confidence = e.update(&o, 4000, 3992, 960);
        assert_eq!(e.adjust(0, p, confidence).north, 0.);
    }

    #[test]
    fn price_response_uses_only_matured_observations() {
        let mut response = Response::new();
        let mut curves = [[0.; 10]; 6];
        let views = [Peers {
            north: 1.,
            south: 0.,
        }; 6];
        for t in 0..576 {
            curves[0] = [0.0001 * t as f64; 10];
            response.update(t, 960, curves, views);
            assert_eq!(response.common.delta, [0.; DIM]);
        }
        response.update(576, 960, curves, views);
        assert!(response.common.delta[7] > 0.);
        assert_eq!(response.common.delta[8], 0.);
        assert!(response.history.len() <= 25);
    }

    #[test]
    fn a_retreating_strategy_loses_weight() {
        let (mut desk, _) = setup();
        let initial = desk.paper.strength(desk.initial);
        assert_eq!(initial.north, 1.);
        assert_eq!(initial.south, 1.);
        desk.paper.balance.south = -0.7 * desk.initial as f64;
        let released = desk.paper.strength(desk.initial);
        assert_eq!(released.north, 1.);
        assert!(released.south < 0.15);
    }

    #[test]
    fn slower_desk_is_more_likely_to_buy_a_sudden_discount() {
        let mut line = Line::new(3000, 1200);
        let power = Peers {
            north: 1.,
            south: 1.,
        };
        let mut rel = [0.; 10];
        rel[1] = -0.012;
        let p = line.project([0.; 10], rel, 1. / 960., power);
        assert!(p.south > p.north && p.south > 0.);
        for _ in 0..3000 {
            line.project([0.; 10], rel, 1. / 960., power);
        }
        let settled = line.project([0.; 10], rel, 1. / 960., power);
        assert!(settled.south < 0.05 * p.south);
        let turn = line.project([0.; 10], [0.; 10], 1. / 960., power);
        assert!(turn.south < 0.);
    }

    #[test]
    fn published_views_drive_orders_on_the_same_book() {
        let (mut desk, mut o) = setup();
        set_prices(&mut o, 50, 1200);
        let (index, budget) = desk.observe(&o);
        let flat = [Peers::default(); N];
        assert!(desk.allocate(&o, index, &budget, flat).is_empty());
        // A common view is tradable, while equal opposing intentions are not enough.
        desk.peers[3] = Peers {
            north: 0.9,
            south: 0.85,
        };
        assert!(matches!(
            desk.allocate(&o, index, &budget, desk.peers).as_slice(),
            [Action::Limit {
                stock: 3,
                side: Side::Buy,
                ..
            }]
        ));
        let f = desk.forecast();
        assert_eq!(f[0], [0.; 5]);
        assert_eq!(f[1][3], 0.9);
        assert_eq!(f[2][3], 0.85);
        desk.peers[3].south = -0.9;
        assert!(desk.allocate(&o, index, &budget, desk.peers).is_empty());
        desk.peers[3].north = -0.85;
        assert!(matches!(
            desk.allocate(&o, index, &budget, desk.peers).as_slice(),
            [Action::Limit {
                stock: 3,
                side: Side::Sell,
                ..
            }]
        ));
    }

    #[test]
    fn conflicting_views_change_execution_priority() {
        let (mut desk, mut o) = setup();
        set_prices(&mut o, 50, 1200);
        let (index, budget) = desk.observe(&o);
        let mut rivals = [Peers::default(); N];
        o.account.shares[0] = 1700;
        o.account.shares[1] = 1700;
        for (a, b, winner) in [(1., -1., 0), (-1., 1., 1)] {
            rivals[0] = Peers { north: a, south: b };
            rivals[1] = Peers { north: b, south: a };
            assert!(matches!(desk.allocate(&o,index,&budget,rivals).as_slice(),
                [Action::Limit{stock,side:Side::Buy,..}] if *stock==winner));
        }
    }
}
