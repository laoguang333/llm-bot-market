//! Explicit single-worker order-book audit. Only the optional order filter
//! can change behaviour. The observer consumes actual acknowledgements and
//! receipts, never the unexecuted portion of a proposed order.
use anyhow::{ensure, Context, Result};
use bot_api::{
    AckStatus, Action, Bot, DividendPolicy, DividendRest, Money, Observation, OrderId, Price, Qty,
    Side, Tick, Tif,
};
use bots::dividend_lab::styles::{PROFIT_TAG, TRAIL_TAG};
use market::{
    account::Account,
    config::{Config, MAX_PRICE},
    dividend_lab::FUND_NAMES,
    engine::{MatchObserver, Shared},
};
use serde::Serialize;
use std::{
    collections::BTreeMap,
    hash::{DefaultHasher, Hash, Hasher},
    io::{BufWriter, Write},
    path::Path,
    sync::{
        atomic::{AtomicU32, AtomicU64, Ordering::Relaxed},
        Arc, Mutex,
    },
};

const GROUPS: &[&str] = &[
    "carry",
    "rotation",
    "discount",
    "shield",
    "trend",
    "fade",
    "spread",
    "maker",
    "flow",
    "turtle",
    "sma",
    "bollinger",
    "pairs",
];

#[derive(Serialize)]
pub struct Plan {
    stock: usize,
    start: Tick,
    end: Tick,
    rules: Vec<String>,
    groups: Vec<String>,
    #[serde(skip_serializing_if = "BTreeMap::is_empty")]
    only_traders: BTreeMap<usize, u32>,
    first: Tick,
    last: Tick,
    changed: AtomicU64,
    first_change: AtomicU32,
}

fn fields(s: &str, n: usize) -> Result<Vec<&str>> {
    let v: Vec<_> = s.split(':').collect();
    ensure!(v.len() == n, "wrong number of fields in {s}");
    Ok(v)
}

fn cohort(spec: &str, ordinary: &[bool]) -> Result<BTreeMap<usize, u32>> {
    let mut entries = BTreeMap::new();
    for value in spec.split(',') {
        let (id, generation) = value
            .split_once('.')
            .context("expected ACCOUNT.GENERATION")?;
        let id = id.parse::<usize>()?;
        ensure!(
            ordinary.get(id) == Some(&true),
            "not an ordinary account: {id}"
        );
        ensure!(
            entries.insert(id, generation.parse()?).is_none(),
            "duplicate slot {id}"
        );
    }
    Ok(entries)
}

impl Plan {
    pub fn parse(
        cfg: &Config,
        spec: &str,
        gate: Option<&str>,
        only: Option<&str>,
    ) -> Result<Arc<Self>> {
        let v = fields(spec, 3)?;
        let stock = cfg.stock_index(v[0])?;
        let (start, end): (Tick, Tick) = (v[1].parse()?, v[2].parse()?);
        ensure!(
            start <= end && end < cfg.ticks && cfg.schedule.threads == 1,
            "book study requires a valid inclusive window and --threads 1"
        );
        let mut plan = Plan {
            stock,
            start,
            end,
            rules: vec![],
            groups: vec![],
            only_traders: BTreeMap::new(),
            first: start,
            last: end,
            changed: AtomicU64::new(0),
            first_change: AtomicU32::new(Tick::MAX),
        };
        if let Some(change) = gate {
            let fields = fields(change, 4)?;
            for rule in fields[0].split(',') {
                ensure!(
                    matches!(
                        rule,
                        "keep-bid"
                            | "skip-replace"
                            | "join-ask"
                            | "post-sell"
                            | "no-sell"
                            | "no-profit"
                            | "no-buy"
                            | "no-cross-sell"
                            | "no-cross-buy"
                            | "no-post-sell"
                            | "no-post-buy"
                    ),
                    "unknown intervention {rule}"
                );
                plan.rules.push(rule.into());
            }
            ensure!(
                !plan.has("skip-replace") || plan.rules.len() == 1,
                "skip-replace is a separate control for keep-bid"
            );
            ensure!(
                !plan.has("no-profit") || plan.rules.len() == 1,
                "no-profit is a separate control for actual profit-taking orders"
            );
            for g in fields[1].split(',') {
                ensure!(
                    GROUPS.contains(&g)
                        || matches!(g, "all" | "exit" | "defensive")
                        || ((FUND_NAMES.contains(&g) || g == "funds")
                            && cfg.bots.iter().any(|b| FUND_NAMES.contains(&b.bot.as_str())
                                && (g == "funds" || g == b.bot))),
                    "unknown desk {g}"
                );
                if g == "funds" || FUND_NAMES.contains(&g) {
                    ensure!(
                        plan.rules.iter().all(|r| matches!(
                            r.as_str(),
                            "no-sell"
                                | "no-buy"
                                | "no-cross-sell"
                                | "no-cross-buy"
                                | "no-post-sell"
                                | "no-post-buy"
                        )),
                        "fund interventions only support order-side filters"
                    );
                }
                plan.groups.push(g.into());
            }
            ensure!(
                !plan.has_group("exit") || (plan.groups.len() == 1 && plan.rules == ["post-sell"]),
                "use post-sell:exit to keep protected exit IOCs off bids"
            );
            plan.first = fields[2].parse()?;
            plan.last = fields[3].parse()?;
            ensure!(
                start <= plan.first && plan.first <= plan.last && plan.last <= end,
                "intervention must be inside the order-book audit"
            );
        }
        if let Some(names) = only {
            ensure!(
                !plan.groups.is_empty()
                    && !plan.has_group("funds")
                    && !FUND_NAMES.iter().any(|name| plan.has_group(name)),
                "--only-traders is for ordinary interventions"
            );
            let ordinary: Vec<bool> = cfg
                .bots
                .iter()
                .flat_map(|b| (0..b.count).map(|_| b.bot == "learner"))
                .collect();
            plan.only_traders = cohort(names, &ordinary)?;
        }
        Ok(Arc::new(plan))
    }

    fn has_group(&self, group: &str) -> bool {
        self.groups.iter().any(|g| g == group)
    }
    fn has(&self, rule: &str) -> bool {
        self.rules.iter().any(|x| x == rule)
    }

    pub fn wrap(self: &Arc<Self>, bot: Box<dyn Bot>, slot: usize) -> Box<dyn Bot> {
        let generation = self.only_traders.get(&slot).copied();
        if generation.is_none() && !self.only_traders.is_empty() {
            return bot;
        }
        if !self
            .groups
            .iter()
            .any(|g| g != "funds" && !FUND_NAMES.contains(&g.as_str()))
        {
            return bot;
        }
        Box::new(Filter {
            bot,
            plan: Arc::clone(self),
            fund: false,
            generation,
        })
    }

    pub fn wrap_fund(self: &Arc<Self>, bot: Box<dyn Bot>, name: &str) -> Box<dyn Bot> {
        // "all" keeps its historical meaning of all ordinary desks.
        if !self.has_group("funds") && !self.has_group(name) {
            return bot;
        }
        Box::new(Filter {
            bot,
            plan: Arc::clone(self),
            fund: true,
            generation: None,
        })
    }

    fn apply(
        &self,
        o: &Observation,
        after: DividendPolicy,
        defensive: bool,
        actions: &mut Vec<Action>,
    ) {
        let phase = after.tenure.map_or("trading", |x| x.state);
        if phase == "unwind" {
            if !self.has_group("exit") {
                return;
            }
        } else if phase != "trading"
            || !(self.has_group("all")
                || self.has_group(after.style)
                || (defensive && self.has_group("defensive")))
        {
            return;
        }
        self.filter_orders(o, actions);
    }

    fn filter_orders(&self, o: &Observation, actions: &mut Vec<Action>) {
        let s = self.stock;
        let book = &o.books[s];
        let bid = book.best_bid().unwrap_or(0);
        let ask = book.best_ask();
        let mut changed = false;
        // Do not interfere with a blanket risk/window cancellation or an
        // exit. While retaining a buy, also forgo its replacement. The cash
        // stays encumbered and the original order keeps its queue priority.
        // The comparison allows the original cancellation but suppresses
        // the same new instructions as keep-bid.
        let keep = self.has("keep-bid");
        if (keep || self.has("skip-replace"))
            && !actions
                .iter()
                .any(|a| matches!(a, Action::CancelAll { .. }))
        {
            if let Some(old) = o.open_orders.iter().find(|r| {
                r.stock == s
                    && r.side == Side::Buy
                    && o.tick.saturating_sub(r.placed_tick) < 12
                    && actions
                        .iter()
                        .any(|a| matches!(a, Action::Cancel {order_id} if *order_id == r.order_id))
            }) {
                changed = suppress_replacement(actions, s, old.order_id, keep);
            }
        }
        actions.retain_mut(|a| {
            let (stock, side) = match a {
                Action::Limit { stock, side, .. } | Action::Market { stock, side, .. } => {
                    (*stock, *side)
                }
                _ => return true,
            };
            if stock != s {
                return true;
            }
            // The client marks only explicit profit-taking sell IOCs.
            // Do not undo a cancellation or remove any other profitable sale.
            if self.has("no-profit") && profit_sale(a, s) {
                changed = true;
                return false;
            }
            if (side == Side::Buy && self.has("no-buy"))
                || (side == Side::Sell && self.has("no-sell"))
                || order_class(a, bid, ask).is_some_and(|rule| self.has(rule))
            {
                changed = true;
                return false;
            }
            if let Action::Limit {
                price,
                side: Side::Sell,
                tif,
                ..
            } = a
            {
                if *price <= bid && self.has("post-sell") && bid < MAX_PRICE {
                    // An IOC remains IOC and expires, never becomes a GTC.
                    *price = ask.unwrap_or(bid + 1);
                    changed = true;
                } else if *tif == Tif::Gtc && *price > bid && self.has("join-ask") {
                    if let Some(best) = ask.filter(|v| *v > *price) {
                        *price = best;
                        changed = true;
                    }
                }
            }
            true
        });
        if changed {
            self.changed.fetch_add(1, Relaxed);
            self.first_change.fetch_min(o.tick, Relaxed);
        }
    }
}

// Classify the original instruction at the observed touch, before filtering.
// Nonmarketable IOCs expire and never add depth.
fn order_class(a: &Action, bid: Price, ask: Option<Price>) -> Option<&'static str> {
    match *a {
        Action::Market {
            side: Side::Buy, ..
        } => Some("no-cross-buy"),
        Action::Market {
            side: Side::Sell, ..
        } => Some("no-cross-sell"),
        Action::Limit {
            side: Side::Buy,
            price,
            ..
        } if ask.is_some_and(|p| price >= p) => Some("no-cross-buy"),
        Action::Limit {
            side: Side::Sell,
            price,
            ..
        } if price <= bid => Some("no-cross-sell"),
        Action::Limit {
            side: Side::Buy,
            tif: Tif::Gtc,
            ..
        } => Some("no-post-buy"),
        Action::Limit {
            side: Side::Sell,
            tif: Tif::Gtc,
            ..
        } => Some("no-post-sell"),
        _ => None,
    }
}

fn profit_sale(a: &Action, s: usize) -> bool {
    matches!(a,Action::Limit {stock, cid, side:Side::Sell, tif:Tif::Ioc,..} if *stock==s && cid & (PROFIT_TAG | TRAIL_TAG) != 0)
}

fn suppress_replacement(actions: &mut Vec<Action>, s: usize, id: OrderId, keep: bool) -> bool {
    let n = actions.len();
    actions.retain(|a| match a {
        Action::Cancel { order_id } => !keep || *order_id != id,
        Action::Limit { stock, .. } | Action::Market { stock, .. } => *stock != s,
        _ => true,
    });
    n != actions.len()
}

// Filters receive no extra observation. Capital-cycle and timing callbacks
// must still reach the actual desk before, during and after the window.
struct Filter {
    bot: Box<dyn Bot>,
    plan: Arc<Plan>,
    fund: bool,
    generation: Option<u32>,
}

impl Bot for Filter {
    fn dividend_admission(&self) -> Option<u32> {
        self.bot.dividend_admission()
    }
    fn on_dividend_statement(&mut self, statement: bot_api::DividendStatement) {
        self.bot.on_dividend_statement(statement);
    }
    fn on_end(&mut self, result: &bot_api::FinalResult) {
        self.bot.on_end(result);
    }
    fn on_dividend_rights(&mut self, active: u8) {
        self.bot.on_dividend_rights(active);
    }
    fn dividend_policy(&self) -> Option<DividendPolicy> {
        self.bot.dividend_policy()
    }
    fn dividend_estimate(&self, s: usize) -> Option<f64> {
        self.bot.dividend_estimate(s)
    }
    fn dividend_waiting(&mut self, t: Tick) -> bool {
        self.bot.dividend_waiting(t)
    }
    fn on_dividend_rest(&mut self, r: DividendRest<'_>) {
        self.bot.on_dividend_rest(r)
    }
    fn on_tick(&mut self, o: &Observation) -> Vec<Action> {
        if !(self.plan.first..=self.plan.last).contains(&o.tick) {
            return self.bot.on_tick(o);
        }
        if self.fund {
            let mut actions = self.bot.on_tick(o);
            self.plan.filter_orders(o, &mut actions);
            return actions;
        }
        let before = self.bot.dividend_policy().unwrap();
        let mut actions = self.bot.on_tick(o);
        let p = self.bot.dividend_policy().unwrap();
        // A fixed roster keeps its initial generation. Replacements must not
        // inherit a filter selected for the previous investor in their slot.
        if self
            .generation
            .is_some_and(|want| p.tenure.map_or(0, |x| x.generation) != want)
        {
            return actions;
        }
        let defensive = p.defensive_ticks > before.defensive_ticks;
        self.plan.apply(o, p, defensive, &mut actions);
        actions
    }
}

#[derive(Default)]
struct Levels {
    bids: BTreeMap<Price, Qty>,
    asks: BTreeMap<Price, Qty>,
}
impl Levels {
    fn touch(&self, side: Side) -> (Price, Qty) {
        match side {
            Side::Buy => self.bids.last_key_value(),
            Side::Sell => self.asks.first_key_value(),
        }
        .map_or((0, 0), |(&p, &q)| (p, q))
    }
    fn change<const AUDIT: bool>(&mut self, side: Side, price: Price, amount: Qty) {
        let levels = if side == Side::Buy {
            &mut self.bids
        } else {
            &mut self.asks
        };
        let q = levels.entry(price).or_default();
        *q += amount;
        if AUDIT {
            assert!(*q >= 0);
        }
        if *q == 0 {
            levels.remove(&price);
        }
    }
    fn point(&self, tick: Tick, last: Price, prefix: u64) -> Point {
        let (bid, bid_qty) = self.touch(Side::Buy);
        let (ask, ask_qty) = self.touch(Side::Sell);
        // Keep the two depth definitions distinct. A wide spread can
        // leave the midpoint band empty, even with a large resting bid.
        let (mut bid_2pct, mut ask_2pct) = (0, 0);
        if bid > 0 && ask > 0 {
            let mid2 = bid + ask;
            bid_2pct = self
                .bids
                .range((mid2 * 98 + 199) / 200..)
                .map(|(_, q)| q)
                .sum();
            ask_2pct = self.asks.range(..=mid2 * 102 / 200).map(|(_, q)| q).sum();
        }
        Point {
            tick,
            last,
            bid,
            bid_qty,
            ask,
            ask_qty,
            bid_5c: self.bids.range(bid - 5..).map(|(_, q)| q).sum(),
            ask_5c: self.asks.range(..=ask + 5).map(|(_, q)| q).sum(),
            bid_2pct,
            ask_2pct,
            prefix: format!("{prefix:016x}"),
        }
    }
}

#[derive(Serialize)]
struct Point {
    tick: Tick,
    last: Price,
    bid: Price,
    bid_qty: Qty,
    ask: Price,
    ask_qty: Qty,
    bid_5c: Qty,
    ask_5c: Qty,
    bid_2pct: Qty,
    ask_2pct: Qty,
    prefix: String,
}

#[derive(Serialize)]
struct Change {
    tick: Tick,
    account: usize,
    order: OrderId,
    kind: &'static str,
    // Side of the *resting* order. A hit to a bid is an aggressive sell.
    side: Side,
    price: Price,
    qty: Qty,
    before: Price,
    after: Price,
    held: Qty,
    age: Tick,
    defensive: bool,
    phase: &'static str,
    fill_index: Option<usize>,
    maker: Option<u32>,
}

struct Log {
    book: Levels,
    events: Vec<Change>,
    points: Vec<Point>,
    opening: Option<Point>,
    defensive: Vec<(u32, Tick)>,
    fills: usize,
    last: Price,
    prefix: DefaultHasher,
}

impl Log {
    fn apply(&mut self, plan: &Plan, mut change: Change) {
        let (price, _) = self.book.touch(change.side);
        change.before = price;
        let amount = match change.kind {
            "post" => change.qty,
            "hit" => {
                assert_eq!(change.price, price);
                change.fill_index = Some(self.fills);
                self.fills += 1;
                self.last = change.price;
                -change.qty
            }
            "cancel" | "pull" => -change.qty,
            _ => unreachable!(),
        };
        self.book.change::<true>(change.side, change.price, amount);
        change.after = self.book.touch(change.side).0;
        (
            change.tick,
            change.account,
            change.order,
            change.kind,
            change.side,
            change.price,
            change.qty,
        )
            .hash(&mut self.prefix);
        if change.tick >= plan.start {
            self.events.push(change);
        }
    }

    fn decision(&mut self, plan: &Plan, a: &Account, o: &Observation, actions: &[Action]) {
        let s = plan.stock;
        let b = &o.books[s];
        // Check displayed prices and quantities at every actual observation.
        assert_eq!(self.last, b.last);
        for (side, levels) in [(Side::Buy, &b.bids), (Side::Sell, &b.asks)] {
            let mut it = self.book.bids.iter().rev();
            let mut jt = self.book.asks.iter();
            for x in levels {
                let item = if side == Side::Buy {
                    it.next()
                } else {
                    jt.next()
                };
                assert_eq!(item, Some((&x.price, &x.qty)));
            }
            assert_eq!(levels.is_empty(), self.book.touch(side).0 == 0);
        }
        let p = a.bot.as_ref().and_then(|bot| bot.dividend_policy());
        let tenure = p.and_then(|p| p.tenure);
        let phase = tenure.map_or("trading", |r| r.state);
        let gen = tenure.map_or(0, |r| r.generation);
        let old = &mut self.defensive[a.idx];
        let count = p.map_or(0, |p| p.defensive_ticks);
        let defensive = count > if old.0 == gen { old.1 } else { 0 };
        *old = (gen, count);
        if a.inbox.acks.is_empty() {
            return;
        }
        let t = o.tick;
        let make = |order, kind, side, price, qty, age| Change {
            tick: t,
            account: a.idx,
            order,
            kind,
            side,
            price,
            qty,
            age,
            before: 0,
            after: 0,
            held: o.account.shares[s],
            defensive,
            phase,
            fill_index: None,
            maker: None,
        };
        changes::<true>(a, o, actions, |stock, id, kind, side, price, qty, age| {
            if stock == s {
                self.apply(plan, make(id, kind, side, price, qty, age));
            }
        });
    }
}

// Recording and auditing see the same events. Ignore rejects, unfilled IOC
// balances and maker notifications from earlier submissions.
fn changes<const AUDIT: bool>(
    a: &Account,
    o: &Observation,
    actions: &[Action],
    mut emit: impl FnMut(usize, OrderId, &'static str, Side, Price, Qty, Tick),
) {
    for ack in &a.inbox.acks {
        let id = ack.order_id;
        if ack.status == AckStatus::Cancelled {
            let old = o
                .open_orders
                .iter()
                .find(|x| x.order_id == id)
                .expect("cancelled unknown order");
            let blanket = actions
                .iter()
                .any(|x| matches!(x,Action::CancelAll{stock} if stock.is_none_or(|i|i==old.stock)));
            emit(
                old.stock,
                id,
                if blanket { "pull" } else { "cancel" },
                old.side,
                old.price,
                old.remaining,
                o.tick - old.placed_tick,
            );
            continue;
        }
        for f in a.inbox.fills.iter().filter(|f| f.order_id == id) {
            if AUDIT {
                assert!(!f.maker && f.tick == o.tick);
            }
            emit(f.stock, id, "hit", f.side.opposite(), f.price, f.qty, 0);
        }
        if let Some(r) = a.orders.get(&id).filter(|x| x.live) {
            if AUDIT {
                assert_eq!(ack.remaining, r.remaining);
            }
            emit(r.stock, id, "post", r.side, r.price, r.remaining, 0);
        }
    }
}

#[path = "liquidity.rs"]
pub mod liquidity;

pub struct Study<'a> {
    pub plan: &'a Plan,
    n: usize,
    next: &'a dyn MatchObserver,
    log: Mutex<Log>,
}

impl<'a> Study<'a> {
    pub fn new(plan: &'a Plan, cfg: &Config, next: &'a dyn MatchObserver) -> Self {
        let n = cfg.bots.iter().map(|b| b.count).sum();
        Self {
            plan,
            n,
            next,
            log: Mutex::new(Log {
                book: Levels::default(),
                events: Vec::new(),
                points: Vec::new(),
                opening: None,
                defensive: vec![(0, 0); n],
                fills: 0,
                last: cfg.stocks[plan.stock].initial_price,
                prefix: DefaultHasher::new(),
            }),
        }
    }

    pub fn save(&self, shared: &Shared<'_>, dir: &Path) -> Result<()> {
        let mut log = self.log.lock().unwrap();
        let market = shared.markets[self.plan.stock].read();
        ensure!(
            market.tape.partition_point(|f| f.tick <= self.plan.end) == log.fills,
            "missing executions"
        );
        for change in &mut log.events {
            if let Some(i) = change.fill_index {
                let f = market.tape[i];
                ensure!(
                    f.tick == change.tick
                        && f.taker as usize == change.account
                        && f.aggressor != change.side
                        && f.qty == change.qty
                        && f.price == change.price,
                    "receipt differs from actual trade"
                );
                change.maker = Some(f.maker);
            }
        }
        #[derive(Serialize)]
        struct Data<'a> {
            plan: &'a Plan,
            opening: &'a Point,
            points: &'a [Point],
            events: &'a [Change],
        }
        let mut w = BufWriter::new(std::fs::File::create(dir.join("book.json"))?);
        serde_json::to_writer(
            &mut w,
            &Data {
                plan: self.plan,
                opening: log.opening.as_ref().context("missing opening depth")?,
                points: &log.points,
                events: &log.events,
            },
        )?;
        w.flush()?;
        Ok(())
    }
}

impl MatchObserver for Study<'_> {
    fn step(
        &self,
        a: &Account,
        t: Tick,
        o: Option<&Observation>,
        actions: &[Action],
        gross: Money,
    ) {
        self.next.step(a, t, o, actions, gross);
        if t > self.plan.end {
            return;
        }
        let first = a.idx == 0 && t == self.plan.start;
        let last = a.idx + 1 == self.n && t >= self.plan.start;
        if o.is_none() && !first && !last {
            return;
        }
        let mut log = self.log.lock().unwrap();
        if first {
            log.opening = Some(log.book.point(t, log.last, log.prefix.finish()));
        }
        if let Some(o) = o {
            log.decision(self.plan, a, o, actions);
        }
        if last {
            let end = log.book.point(t, log.last, log.prefix.finish());
            log.points.push(end);
        }
    }
    fn finish(&self, a: &Account) {
        self.next.finish(a);
    }
}

#[test]
fn filter_selects_incumbents_not_funds_or_reused_slots() {
    let ordinary = [false, true, true, false];
    let plan = cohort("2.0,1.3", &ordinary).unwrap();
    assert_eq!(plan.get(&1), Some(&3));
    assert_eq!(plan.get(&2), Some(&0));
    for bad in ["", "1", "0.0", "3.0", "4.1", "1.0,1.1", "2.-1"] {
        assert!(cohort(bad, &ordinary).is_err(), "{bad}");
    }
}

#[test]
fn distinguish_buy_and_sell_pressure_from_new_passive_liquidity() {
    let quote = |side, price, tif| Action::Limit {
        stock: 0,
        side,
        price,
        qty: 1,
        tif,
        cid: 0,
    };
    for (side, post, cross, name, aggressive) in [
        (Side::Buy, 100, 101, "no-post-buy", "no-cross-buy"),
        (Side::Sell, 101, 100, "no-post-sell", "no-cross-sell"),
    ] {
        let class = |a: Action| order_class(&a, 100, Some(101));
        assert_eq!(class(quote(side, post, Tif::Gtc)), Some(name));
        assert_eq!(class(quote(side, post, Tif::Ioc)), None);
        assert_eq!(class(quote(side, cross, Tif::Gtc)), Some(aggressive));
        assert_eq!(class(quote(side, cross, Tif::Ioc)), Some(aggressive));
        assert_eq!(
            order_class(&quote(side, cross, Tif::Gtc), 0, None),
            Some(name)
        );
    }
    assert_eq!(
        order_class(&Action::CancelAll { stock: None }, 100, None),
        None
    );
}

#[test]
fn no_profit_removes_only_tagged_aggressive_sales_of_the_requested_stock() {
    use bots::dividend_lab::styles::{EXIT_TAG, RELEASE_TAG};
    let order = |stock, side, tif, cid| Action::Limit {
        stock,
        side,
        tif,
        cid,
        qty: 3,
        price: 1200,
    };
    for tag in [PROFIT_TAG, TRAIL_TAG] {
        assert!(profit_sale(&order(4, Side::Sell, Tif::Ioc, tag | 1050), 4));
        assert!(!profit_sale(&order(3, Side::Sell, Tif::Ioc, tag | 1050), 4));
        assert!(!profit_sale(&order(4, Side::Buy, Tif::Ioc, tag | 1050), 4));
        assert!(!profit_sale(&order(4, Side::Sell, Tif::Gtc, tag | 1050), 4));
    }
    for tag in [0, RELEASE_TAG, EXIT_TAG] {
        assert!(!profit_sale(&order(4, Side::Sell, Tif::Ioc, tag | 1050), 4));
    }
    assert!(!profit_sale(&Action::Cancel { order_id: 1 }, 4));
}

#[test]
fn skip_replacement_and_keep_differ_only_in_the_original_buy_cancellation() {
    let quote = |stock, side| Action::Limit {
        stock,
        side,
        price: 1200,
        qty: 3,
        tif: Tif::Gtc,
        cid: 7,
    };
    for keep in [false, true] {
        let mut a = vec![
            Action::Cancel { order_id: 1 },
            Action::Cancel { order_id: 2 },
            quote(3, Side::Sell),
            quote(3, Side::Buy),
            quote(0, Side::Buy),
        ];
        assert!(suppress_replacement(&mut a, 3, 1, keep));
        assert_eq!(a.len(), if keep { 2 } else { 3 });
        assert_eq!(matches!(a[0], Action::Cancel { order_id: 1 }), !keep);
        assert!(matches!(a[a.len() - 2], Action::Cancel { order_id: 2 }));
        assert!(matches!(a.last(), Some(Action::Limit { stock: 0, .. })));
    }
    let mut only = vec![Action::Cancel { order_id: 7 }];
    assert!(!suppress_replacement(&mut only, 4, 7, false));
    assert!(suppress_replacement(&mut only, 4, 7, true));
    assert!(only.is_empty());
}
