//! Autonomous neural limit-order experiments. The optional horizons and plans
//! modes use joint and independent neural order flow. All fills use the book.
#[path = "retail/lab.rs"]
mod lab;
#[path = "retail/macd.rs"]
mod macd;
#[path = "retail/net.rs"]
mod net;
#[path = "retail/panel.rs"]
mod panel;
#[path = "retail/roundtrip.rs"]
mod roundtrip;
#[path = "retail/strategies.rs"]
mod strategies;
#[path = "retail/study.rs"]
mod study;
use anyhow::{ensure, Result};
use bot_api::Side::*;
use market::book::{Resting, StockMarket};
use net::Brain;
use rand::{Rng, SeedableRng};
use rand_chacha::ChaCha8Rng;
use serde::{Deserialize, Serialize};
use std::{
    io::{self, BufRead},
    path::Path,
};

const N: usize = 4000;
const RATE: usize = 180;
const LIFE: usize = 48;
const BURN: usize = 640;
const START: i64 = 10000;

#[derive(Clone, Copy, Deserialize, Serialize, Debug)]
#[serde(rename_all = "lowercase")]
enum Variant {
    Tick,
    Bars,
    Boll,
    Full,
}

#[derive(Clone, Copy, Deserialize, Serialize, Debug)]
#[serde(deny_unknown_fields)]
struct Job {
    seed: u64,
    variant: Variant,
    #[serde(default)]
    guards: bool,
    #[serde(default)]
    protection: u8,
    #[serde(default)]
    loss_only: bool,
}

#[derive(Clone, Default, Serialize)]
struct Bar {
    o: i64,
    h: i64,
    l: i64,
    c: i64,
    v: i64,
    whale: i64,
    // Aggressive retail volume only. Indices 0 = buys, 1 = sells.
    open: [i64; 2],
    close: [i64; 2],
    loss: [i64; 2],
    stop: [i64; 2],
    forced: [i64; 2],
    first: [i64; 2],
    depth: [i64; 2],
    spread: i64,
    quotes: i64,
    oi: i64,
    #[serde(skip_serializing_if = "Option::is_none")]
    trace: Option<study::Trace>,
}
impl Bar {
    fn new(p: i64) -> Self {
        Self {
            o: p,
            h: p,
            l: p,
            c: p,
            ..Self::default()
        }
    }
}

#[derive(Clone, Default)]
struct Account {
    pos: i64,
    avg: f32,
    ledger: i64,
    peak: f32,
    entered: usize,
    last_loss: Option<usize>,
    order: u64,
    post_opened: [bool; 2],
    learning: study::Memory,
}
impl Account {
    fn pnl(&self, p: i64) -> f32 {
        (p as f32 - self.avg) * self.pos.signum() as f32
    }
    fn fill(&mut self, n: i64, price: i64, t: usize) {
        let new = self.pos + n;
        if self.pos * n < 0 && self.pnl(price) < 0. {
            self.last_loss = Some(t);
        }
        if self.pos * new <= 0 {
            self.avg = price as f32;
            self.entered = t;
            self.peak = 0.;
        } else if self.pos * n > 0 {
            self.avg = (self.avg * self.pos.abs() as f32 + price as f32 * n.abs() as f32)
                / new.abs() as f32;
        }
        self.pos = new;
        self.ledger += n * price;
    }
    fn private(&mut self, last: i64, t: usize, unit: f32, scale: f32) -> [f32; 10] {
        let pos = (self.pos as f32 / 12.).clamp(-1., 1.);
        let profit = self.pnl(last) / (unit * 4.);
        self.peak = self.peak.max(profit);
        let cooldown = self
            .last_loss
            .map_or(0., |s| 1. - ((t - s) as f32 / (20. * scale)).min(1.));
        [
            1.,
            pos,
            pos * (-profit).clamp(0., 2.),
            pos * profit.clamp(0., 2.),
            pos * (self.peak - profit).clamp(0., 2.),
            pos * ((t - self.entered) as f32 / (30. * scale)).min(1.),
            cooldown,
            0.,
            0.,
            pos.abs(),
        ]
    }
}

#[derive(Clone, Copy, PartialEq)]
enum Reason {
    Normal,
    Guard,
    Margin,
    Profit,
}

#[derive(Default)]
struct PulseEpisode {
    // One cohort established just before the first pulse in all paired branches.
    never_long: Vec<bool>,
    first_active: i64,
    first_passive: i64,
    passive_short: i64,
    whale_notional: i64,
    ask_samples: i64,
    ask_lots: i64,
}

impl PulseEpisode {
    fn observe(&mut self, buyer: usize, active: bool, position: i64, lots: i64) {
        if buyer > 0 && self.never_long[buyer] && position + lots > 0 {
            self.never_long[buyer] = false;
            if active {
                self.first_active += 1;
            } else {
                self.first_passive += 1;
            }
        }
    }
}

#[derive(Default)]
struct AcceptanceFlow {
    makers: Option<MakerFills>,
    spillover: Option<Spillover>,
    support: Option<PullbackBids>,
    release: Option<ReleaseFlow>,
    profitable_longs: i64,
    closed_longs: i64,
    entrants: std::collections::HashSet<usize>,
    quotes: Vec<[i64; 3]>,
    episode: Option<PulseEpisode>,
}

#[derive(Default)]
struct Spillover {
    covered_loss: i64,
    // Voluntary long exits at a loss, all voluntary sales and guard sales,
    // separately for directly treated and untouched accounts.
    lost: [i64; 2],
    sold: [i64; 2],
    guarded: [i64; 2],
}

#[derive(Default)]
struct MakerFills {
    retail: usize,
    // Passive buys and sells, active buys and sells, passive sales to whale.
    lots: [i64; 5],
    retail_loss: [i64; 2],
}

#[derive(Default)]
struct PullbackBids {
    stop: i64,
    last_order: u64,
    old_fills: i64,
    new_fills: i64,
    open_longs: i64,
    cover_shorts: i64,
}

#[derive(Default)]
struct ReleaseFlow {
    first_wave: usize,
    third_price: i64,
    solvent_at_stop: Vec<Option<(usize, f32)>>,
    defer: bool,
    pure_exit_only: bool,
    initial_losers: Option<Vec<Option<usize>>>,
    profit_orders: [i64; 2],
    high_loss: i64,
    new_loss: i64,
    high_new_loss: i64,
    new_sellers: std::collections::HashSet<usize>,
}

struct World {
    measured: Option<AcceptanceFlow>,
    book: StockMarket,
    a: Vec<Account>,
    history: Vec<Bar>,
    bar: Bar,
    seq: u64,
    expiry: [u64; LIFE],
    clock: usize,
    rng: ChaCha8Rng,
    context: Option<study::Context>,
    fixed_price: Option<i64>,
    periods: lab::Periods,
    population: usize,
    probe: lab::Probe,
    trader_volume: i64,
    trader_passive: i64,
    far_passive: i64,
    grid_expiry: usize,
}
impl World {
    fn new(seed: u64) -> Self {
        Self {
            measured: None,
            book: StockMarket::new(START, 1),
            a: vec![Account::default(); N + 1],
            history: vec![Bar::new(START)],
            bar: Bar::default(),
            seq: 0,
            expiry: [0; LIFE],
            clock: 0,
            rng: ChaCha8Rng::seed_from_u64(seed),
            context: None,
            fixed_price: None,
            periods: Default::default(),
            population: N,
            probe: Default::default(),
            trader_volume: 0,
            trader_passive: 0,
            far_passive: 0,
            grid_expiry: 0,
        }
    }
    fn branch(&self) -> Self {
        let mut book = StockMarket::new(self.book.last, 1);
        // Resting orders iterate in FIFO order within each price.
        for order in self.book.resting_orders() {
            book.add(order.clone());
        }
        let mut history = Vec::with_capacity(self.history.len() + 512);
        history.extend_from_slice(&self.history);
        Self {
            measured: None,
            book,
            a: self.a.clone(),
            history,
            bar: Bar::default(),
            seq: self.seq,
            expiry: self.expiry,
            clock: self.clock,
            rng: self.rng.clone(),
            context: self.context,
            fixed_price: self.fixed_price,
            periods: self.periods,
            population: self.population,
            probe: Default::default(),
            trader_volume: self.trader_volume,
            trader_passive: self.trader_passive,
            far_passive: self.far_passive,
            grid_expiry: self.grid_expiry,
        }
    }
    fn audit(&self) {
        assert_eq!(self.a.iter().map(|a| a.ledger).sum::<i64>(), 0);
        assert_eq!(self.a.iter().map(|a| a.pos).sum::<i64>(), 0);
        if let (Some(b), Some(a)) = (self.book.best(Buy), self.book.best(Sell)) {
            assert!(b < a);
        }
        for o in self.book.resting_orders() {
            assert_eq!(o.id, self.a[o.account as usize].order);
        }
    }
    fn submit(&mut self, i: usize, n: i64, limit: i64, rest: bool, why: Reason) {
        let timer = self.probe.start();
        // Experimental fixed-price auction. Do not manufacture willingness:
        // a bid below the price or an offer above it cannot participate.
        let limit = if let Some(price) = self.fixed_price {
            if (n > 0 && limit < price) || (n < 0 && limit > price) {
                return;
            }
            price
        } else {
            limit
        };
        let t = self.history.len();
        let side = if n > 0 { Buy } else { Sell };
        // A paired diagnostic temporarily withholds marketable sell orders from
        // underwater retail longs. Resting orders and other accounts still trade.
        if n < 0
            && i > 0
            && i <= self.population
            && self
                .measured
                .as_ref()
                .and_then(|f| f.release.as_ref())
                .is_some_and(|r| {
                    r.defer
                        && (!r.pure_exit_only || -n <= self.a[i].pos)
                        && r.initial_losers
                            .as_ref()
                            .is_none_or(|v| v[i] == Some(self.a[i].entered))
                })
            && self.a[i].pos > 0
            && self.a[i].pnl(self.book.last) < 0.
            && self.book.best(Buy).is_some_and(|bid| bid >= limit)
        {
            return;
        }
        let j = usize::from(n < 0);
        let mut left = n.abs();
        let before_order = self.a[i].pos;
        let mut prior = self.book.last;
        for f in self.book.take(
            side,
            Some(limit),
            left,
            i as u32,
            self.clock as u32,
            &mut |_, q| q,
        ) {
            let maker = f.account as usize;
            assert_ne!(maker, i);
            if let Some(flow) = &mut self.measured {
                if let Some(test) = &mut flow.spillover {
                    if i > 0
                        && n > 0
                        && why != Reason::Margin
                        && self.a[i].pos < 0
                        && self.a[i].pnl(f.price) < 0.
                    {
                        test.covered_loss += (-self.a[i].pos).min(f.qty);
                    }
                    if i > 0 && n < 0 && why != Reason::Margin {
                        let k = usize::from(!Spillover::treated(i));
                        test.sold[k] += f.qty;
                        if why == Reason::Guard {
                            test.guarded[k] += f.qty;
                        }
                        if self.a[i].pos > 0 && self.a[i].pnl(f.price) < 0. {
                            test.lost[k] += self.a[i].pos.min(f.qty);
                        }
                    }
                }
                if let Some(desk) = &mut flow.makers {
                    if maker > desk.retail && maker <= self.population {
                        desk.lots[1 - j] += f.qty;
                        if i == 0 && j == 0 {
                            desk.lots[4] += f.qty;
                        }
                    }
                    if i > desk.retail && i <= self.population {
                        desk.lots[2 + j] += f.qty;
                    }
                    if i > 0
                        && i <= desk.retail
                        && why != Reason::Margin
                        && self.a[i].pos * n < 0
                        && self.a[i].pnl(f.price) < 0.
                    {
                        desk.retail_loss[j] += self.a[i].pos.abs().min(f.qty);
                    }
                }
                if let Some(s) = &mut flow.support {
                    if n < 0 && (1..=self.population).contains(&maker) && f.price < s.stop {
                        let covered = (-self.a[maker].pos).clamp(0, f.qty);
                        s.cover_shorts += covered;
                        s.open_longs += f.qty - covered;
                        if f.id <= s.last_order {
                            s.old_fills += f.qty;
                        } else {
                            s.new_fills += f.qty;
                        }
                    }
                }
                if let Some(r) = &mut flow.release {
                    let a = &self.a[i];
                    if why == Reason::Profit {
                        r.profit_orders[j] += f.qty.min(a.pos.abs());
                    }
                    if i > 0 && n < 0 && a.pos > 0 && a.pnl(f.price) < 0. {
                        let closed = a.pos.min(f.qty);
                        if a.entered >= r.first_wave && a.avg >= r.third_price as f32 {
                            r.high_loss += closed;
                        }
                        if r.solvent_at_stop.get(i).copied().flatten().is_some_and(
                            |(entry, cost)| entry == a.entered && (f.price as f32) < cost,
                        ) {
                            r.new_loss += closed;
                            if a.entered >= r.first_wave && a.avg >= r.third_price as f32 {
                                r.high_new_loss += closed;
                            }
                            r.new_sellers.insert(i);
                        }
                    }
                }
                let seller = if n < 0 { i } else { maker };
                if let Some(episode) = &mut flow.episode {
                    let buyer = if n > 0 { i } else { maker };
                    episode.observe(buyer, n > 0, self.a[buyer].pos, f.qty);
                    if n > 0 && seller > 0 {
                        episode.passive_short += f.qty - self.a[seller].pos.clamp(0, f.qty);
                    }
                    if i == 0 {
                        episode.whale_notional += f.qty * f.price;
                    }
                }
                if seller != 0 && seller <= self.population {
                    let a = &self.a[seller];
                    let closing = a.pos.clamp(0, f.qty);
                    flow.closed_longs += closing;
                    if (f.price as f32) > a.avg {
                        flow.profitable_longs += closing;
                    }
                }
                if i > 0
                    && i <= self.population
                    && n > 0
                    && self.a[i].pos <= 0
                    && self.a[i].pos + f.qty > 0
                {
                    flow.entrants.insert(i);
                }
            }
            let a = &mut self.a[i];
            let close = if a.pos * n < 0 {
                f.qty.min(a.pos.abs())
            } else {
                0
            };
            if i > self.population || maker > self.population {
                self.trader_volume += f.qty;
                if maker > self.population {
                    self.trader_passive += f.qty;
                    if self
                        .context
                        .is_some_and(|ctx| (f.price - prior).abs() > ctx.unit as i64)
                    {
                        self.far_passive += f.qty;
                    }
                }
            }
            prior = f.price;
            if i == 0 {
                self.bar.whale += n.signum() * f.qty;
            } else if i <= self.population {
                self.bar.close[j] += close;
                if a.pnl(f.price) < 0. {
                    self.bar.loss[j] += close;
                }
                if why == Reason::Guard {
                    self.bar.stop[j] += close;
                }
                if why == Reason::Margin {
                    self.bar.forced[j] += close;
                }
                self.bar.open[j] += f.qty - close;
                if f.qty > close && !a.post_opened[j] {
                    self.bar.first[j] += 1;
                    a.post_opened[j] = true;
                }
            }
            let signed = n.signum() * f.qty;
            if let Some(trace) = &mut self.bar.trace {
                if i == 0 || maker == 0 {
                    trace.whale_fill(f.price);
                    if maker == 0 {
                        self.bar.whale -= signed;
                        trace.passive += f.qty;
                    }
                }
                if i != 0 && i <= self.population && f.qty > close {
                    if before_order == 0 {
                        trace.fresh[j] += f.qty;
                    } else if before_order * n < 0 {
                        trace.reversal[j] += f.qty - close;
                    } else {
                        trace.add[j] += f.qty;
                    }
                }
            }
            if let Some(ctx) = self.context.filter(|c| c.memory) {
                ctx.observe(a, signed, f.price, t);
                ctx.observe(&mut self.a[maker], -signed, f.price, t);
            }
            self.a[i].fill(signed, f.price, t);
            self.a[maker].fill(-signed, f.price, t);
            self.bar.v += f.qty;
            self.bar.h = self.bar.h.max(f.price);
            self.bar.l = self.bar.l.min(f.price);
            self.bar.c = f.price;
            left -= f.qty;
        }
        if rest && left > 0 {
            self.seq += 1;
            self.book.add(Resting {
                id: self.seq,
                account: i as u32,
                side,
                price: limit,
                qty: left,
                reserve_per_share: 0,
            });
            self.a[i].order = self.seq;
            if i != 0 && i <= self.population {
                self.expiry[self.clock % LIFE] = self.seq;
            }
        }
        lab::Probe::add(timer, &mut self.probe.matching);
    }
    fn retail(&mut self, brain: &Brain, job: Job, forecast: [f32; 4]) {
        if self.grid_expiry == self.clock {
            strategies::cancel_grid(self);
        }
        let slot = self.clock % LIFE;
        let old = std::mem::take(&mut self.expiry[slot]);
        if old != 0 {
            self.book.cancel(old);
        }
        // Consume a fixed random packet even on an inactive decision.
        let r: [u32; 6] = self.rng.gen();
        let u = |k: usize| (r[k] >> 8) as f32 / 16777216.;
        let i = 1 + r[0] as usize
            % if r[1].is_multiple_of(2) {
                self.population / 10
            } else {
                self.population
            };
        let group = self.periods.group(i);
        if !self.periods.awake(group, r[1]) {
            return;
        }
        let (forecast, unit, scale, stop) = self.periods.inputs(group, forecast, brain.unit);
        let a = &mut self.a[i];
        if a.order != 0 {
            self.book.cancel(std::mem::take(&mut a.order));
        }
        let last = self.book.last;
        let t = self.history.len();
        let private = a.private(last, t, unit, scale);
        let pos = a.pos;
        let equity = 40_000 + pos * last - a.ledger;
        let cap = (equity / (last / 10).max(1)).clamp(0, 36);
        let forced = pos.abs() > cap;
        let protected = job.guards || ((i * 37) % 100) < job.protection as usize;
        let guard = protected && pos != 0 && a.pnl(last) <= -stop * (2. + (i % 4) as f32);
        if forced || guard {
            let (qty, limit) = self.periods.exit(pos, last, brain.unit as i64, forced);
            self.submit(
                i,
                qty,
                limit,
                false,
                if forced {
                    Reason::Margin
                } else {
                    Reason::Guard
                },
            );
            return;
        }
        let (b, bq, _) = self
            .book
            .price_levels(Buy)
            .next_back()
            .unwrap_or((last - 1, 0, 0));
        let (s, sq, _) = self
            .book
            .price_levels(Sell)
            .next()
            .unwrap_or((last + 1, 0, 0));
        let micro = [
            (bq - sq) as f32 / (bq + sq).max(1) as f32,
            (s - b - 1).clamp(0, 5) as f32,
            (2 * last - b - s).clamp(-1, 1) as f32,
        ];
        let timer = self.probe.start();
        let (mut p, active) =
            brain.policy((i - 1) % N + 1, private, forecast, micro, job.loss_only);
        lab::Probe::add(timer, &mut self.probe.policy);
        if let Some(trace) = &mut self.bar.trace {
            if pos == 0 {
                trace.flat += 1;
                if let Some(ctx) = self.context.filter(|c| c.memory) {
                    ctx.adjust(&a.learning, t, &mut p, trace);
                }
            }
        }
        let sign = if u(2) < p[0] {
            -1
        } else if u(2) < p[0] + p[1] {
            return;
        } else {
            1
        };
        let qty = (1 + r[3] as i64 % 5).min(cap - sign * pos);
        if qty <= 0 {
            return;
        }
        // The placement kernel is common to all variants. No inventory or
        // directional signal here. More active prints favor immediate orders.
        let cross = u(4) < 0.12 + 0.38 * active;
        // Sensitivity only. Normal agents need a nearby quote before they
        // will cross or use a two-sided midpoint. No synthetic replacement.
        let near = self.periods.take_near();
        let radius = brain.unit as i64;
        if near && cross && (if sign > 0 { s - last } else { last - b }) > radius {
            return;
        }
        let price = if cross {
            if sign > 0 {
                s
            } else {
                b
            }
        } else {
            let away = (u(5) * brain.unit * 0.75) as i64;
            let twice_mid = if bq > 0
                && sq > 0
                && (!self.periods.mid_near() || (s - last <= radius && last - b <= radius))
            {
                b + s
            } else {
                2 * last
            };
            if sign > 0 {
                (twice_mid / 2).min(s - 1) - away
            } else {
                ((twice_mid + 1) / 2).max(b + 1) + away
            }
        };
        self.submit(i, sign * qty, price.max(1), !cross, Reason::Normal);
    }
    fn minute(&mut self, brain: &Brain, job: Job, external: i64) {
        self.advance(brain, job, RATE, study::Order::sweep(external));
    }
    fn advance(&mut self, brain: &Brain, job: Job, rate: usize, order: study::Order) {
        let timer = self.probe.start();
        let mut forecast = brain.forecast(job.variant, &self.history);
        if let Some(ctx) = self.context {
            for (v, m) in forecast[..3].iter_mut().zip(ctx.direction) {
                *v *= m;
            }
        }
        self.periods.update(brain, &self.history, self.context);
        lab::Probe::add(timer, &mut self.probe.public);
        self.bar = Bar::new(self.book.last);
        if self.context.is_some() {
            self.bar.trace = Some(study::Trace {
                rate,
                ..Default::default()
            });
        }
        let start = self.a[0].pos;
        for slice in 0..30 {
            for k in slice * rate / 30..(slice + 1) * rate / 30 {
                self.clock += 1;
                if k == slice * rate / 30 {
                    order.execute(self, start, slice);
                }
                self.retail(brain, job, forecast);
            }
            if let (Some((b, q, _)), Some((s, r, _))) = (
                self.book.price_levels(Buy).next_back(),
                self.book.price_levels(Sell).next(),
            ) {
                assert!(b < s);
                self.bar.quotes += 1;
                self.bar.depth[0] += q;
                self.bar.depth[1] += r;
                self.bar.spread += s - b;
            }
        }
        self.bar.oi = self.a.iter().map(|a| a.pos.max(0)).sum();
        self.history.push(std::mem::take(&mut self.bar));
        self.book.tape.clear();
    }
}

fn demand(case: &str, t: usize, size: i64) -> i64 {
    match case {
        "up" if t == 9 => size,
        "down" if t == 9 => -size,
        "rise" | "concentrated" => size / 3,
        "fall" => -size / 3,
        "breakout" if t >= 8 => size / 2,
        "retry" if !(3..7).contains(&t) => size / 2,
        _ => 0,
    }
}
const CASES: [&str; 9] = [
    "idle",
    "up",
    "down",
    "rise",
    "fall",
    "breakout",
    "retry",
    "concentrated",
    "concentrated_idle",
];
#[derive(Serialize)]
struct Run {
    job: Job,
    size: i64,
    pre: Vec<Bar>,
    runs: Vec<(&'static str, Vec<Bar>)>,
}
fn simulate(m: &Brain, job: Job) -> Run {
    let mut base = World::new(job.seed);
    for _ in 0..BURN + 30 {
        base.minute(m, job, 0);
    }
    base.audit();
    let pre = base.history[base.history.len() - 30..].to_vec();
    let size = 90;
    let mut runs = vec![];
    for case in CASES {
        let mut w = base.branch();
        if case.starts_with("concentrated") {
            // Reset reference costs only. Preserve positions and economic equity.
            for a in &mut w.a[1..] {
                a.avg = w.book.last as f32;
                a.peak = 0.;
            }
        }
        for t in 0..10 {
            w.minute(m, job, demand(case, t, size));
        }
        for a in &mut w.a {
            a.post_opened = [false, false];
        }
        for _ in 0..60 {
            w.minute(m, job, 0);
        }
        w.audit();
        runs.push((case, w.history.split_off(base.history.len())));
    }
    Run {
        job,
        size,
        pre,
        runs,
    }
}
fn main() -> Result<()> {
    let args: Vec<_> = std::env::args().collect();
    if args.len() == 5 && args[1] == "player" {
        return macd::horizons::player::run(Path::new(&args[2]), &args[3], Path::new(&args[4]));
    }
    if (args.len() == 4 && args[1] == "horizons")
        || (matches!(args.len(), 4 | 5) && args[1] == "plans")
    {
        return macd::horizons::run(
            Path::new(&args[2]),
            &args[3],
            args[1] == "plans",
            args.get(4).map(Path::new),
        );
    }
    if args.len() == 6 && args[1] == "panel-bench" {
        return panel::benchmark(
            Path::new(&args[2]),
            &args[3],
            args[4].parse()?,
            Path::new(&args[5]),
        );
    }
    if (matches!(args.len(), 5 | 6) && args[4] == "macd")
        || (args.len() == 6 && args[4] == "two-lines")
    {
        return macd::run(
            Path::new(&args[1]),
            &args[2],
            Path::new(&args[3]),
            args.get(5).filter(|_| args[4] == "macd").map(Path::new),
            args.get(5)
                .filter(|_| args[4] == "two-lines")
                .map(Path::new),
        );
    }
    if args.len() == 5 {
        return study::research(Path::new(&args[1]), &args[2], Path::new(&args[3]), &args[4]);
    }
    if args.len() == 4 {
        return study::run(Path::new(&args[1]), &args[2], Path::new(&args[3]));
    }
    ensure!(args.len() == 3, "usage: retail-lab MODEL_DIR PRODUCT");
    let brain = Brain::load(Path::new(&args[1]), &args[2])?;
    for line in io::stdin().lock().lines() {
        let job: Job = serde_json::from_str(&line?)?;
        ensure!(job.protection <= 100, "invalid stop coverage");
        println!("{}", serde_json::to_string(&simulate(&brain, job))?);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn branch_preserves_fifo_and_classifies_reversal() {
        let mut w = World::new(17);
        w.bar = Bar::new(START);
        w.submit(1, -3, START, true, Reason::Normal);
        w.submit(2, -3, START, true, Reason::Normal);
        let mut b = w.branch();
        b.submit(3, 4, START, false, Reason::Normal);
        assert_eq!((b.a[1].pos, b.a[2].pos, b.a[3].pos), (-3, -1, 4));
        assert_eq!(w.a[1].pos, 0);
        b.book.cancel(b.a[2].order);
        b.submit(4, -6, START + 3, true, Reason::Normal);
        b.submit(1, 5, START + 3, false, Reason::Normal);
        assert_eq!((b.a[1].pos, b.a[1].avg), (2, (START + 3) as f32));
        assert_eq!(
            (b.bar.close[0], b.bar.loss[0], b.bar.open[0], b.bar.stop[0]),
            (3, 3, 6, 0)
        );
        b.submit(2, 1, START + 3, false, Reason::Guard);
        assert_eq!(b.bar.stop[0], 1);
        b.audit();
    }

    #[test]
    fn windows_agree_with_numpy_reference() {
        let bars: Vec<_> = (0..700)
            .map(|i| {
                let c = START + i * 17 % 29;
                Bar {
                    o: c - 1,
                    h: c + 3,
                    l: c - 2,
                    c,
                    v: i % 19 + 10,
                    ..Bar::default()
                }
            })
            .collect();
        let x = net::features(&bars, 4.);
        let expected = [
            [
                0.25, 0.75, 0.5, -3., 4.25, 0.24748, 0.46188, 8.24379, 0.2625, -0.27252, 4.14286,
                0.03030, -0.75, -2.25, 6.,
            ],
            [
                1.22984, 0.33541, 2.68328, -0.22361, -0.22361, 0.17888, 0.36341, 4.16869, 0.10062,
                -0.06215, 3.15445, 0.01884, 0.59256, -1.00623, 2.68328,
            ],
            [
                0.04564, 0.41079, 1.09545, -0.54772, 0.77594, 0.01812, 0.41759, 1.50510, 0.04793,
                -0.04976, 1.50624, 0.03027, -0.13693, -0.41079, 1.09545,
            ],
        ];
        for (a, b) in x.iter().flatten().zip(expected.iter().flatten()) {
            assert!((a - b).abs() < 0.0005, "{a} vs {b}");
        }
    }

    #[test]
    fn shared_prefix_and_silent_post_window() {
        let mut job = Job {
            seed: 73,
            variant: Variant::Full,
            guards: false,
            loss_only: false,
            protection: 0,
        };
        let dir = Path::new(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../../models/retail-v2"
        ));
        for code in ["v", "l", "pp", "p", "bu"] {
            let brain = Brain::load(dir, code).unwrap();
            let mut w = World::new(job.seed);
            for _ in 0..5 {
                w.minute(&brain, job, 0);
            }
            let mut b = w.branch();
            w.minute(&brain, job, 0);
            b.minute(&brain, job, 0);
            assert_eq!(
                serde_json::to_string(&w.history).unwrap(),
                serde_json::to_string(&b.history).unwrap()
            );
            b.minute(&brain, job, 90);
            assert!(b.a[0].pos > 0);
            let pos = b.a[0].pos;
            b.minute(&brain, job, 0);
            assert_eq!(pos, b.a[0].pos);
            b.audit();
            job.protection += 5;
        }
    }
}
