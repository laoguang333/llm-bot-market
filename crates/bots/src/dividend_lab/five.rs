//! A funded account can outlive its operator. A vacancy is never a deposit,
//! a deletion of inventory, or a right to trade at the mark.
use super::*;
use bot_api::{DividendPolicy, DividendStatement, DividendTenure, DividendTurnover};
#[path = "selection.rs"]
mod selection;
use rand::{Rng, SeedableRng};
use rand_chacha::ChaCha8Rng;
use selection::Allocator;
pub use selection::{Assessment, Draw, Succession, DELAY, STYLES};
use serde::Serialize;
use std::{cmp::Reverse, collections::BinaryHeap, sync::Mutex};

#[cfg(test)]
#[path = "five_tests.rs"]
mod tests;

#[derive(Default, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum LearnQuotes {
    #[default]
    Off,
    Maker,
    Spread,
    Both,
    Horizon,
}

impl LearnQuotes {
    pub(super) fn applies(self, bilateral: bool) -> bool {
        match self {
            Self::Off => false,
            Self::Maker | Self::Horizon => bilateral,
            Self::Spread => !bilateral,
            Self::Both => true,
        }
    }
}

#[derive(Clone, Copy)]
pub struct Behavior {
    pub aware: bool,
    pub guard_quotes: bool,
    pub pace_sales: bool,
    pub maker_reserve: bool,
    pub maker_budget: bool,
    pub cash_rebid: bool,
    pub learn_quotes: LearnQuotes,
    pub confirm_pct: u32,
    pub short_trend_pct: u32,
}

#[derive(Serialize)]
pub struct Event {
    pub tick: Tick,
    pub account: usize,
    pub group: &'static str,
    pub generation: u32,
    pub kind: &'static str,
    pub entered: Tick,
    pub entry_equity: Money,
    pub reviewed: Tick,
    pub review_equity: Money,
    pub loss_bps: u32,
    pub active_loss_bps: Option<u32>,
    pub reference: Money,
    pub breached: Option<Tick>,
    pub deadline: Option<Tick>,
    pub equity: Money,
    pub cash: Money,
    pub shares: Vec<Qty>,
    pub offered: Qty,
    pub sold: Qty,
    pub fees: Money,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub statement: Option<DividendStatement>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub marks: Option<[Money; 5]>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub assessment: Option<Assessment>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub draw: Option<Draw>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub entry_withdrawn: Option<Money>,
    #[serde(skip)]
    pub entry_deposited: Money,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub paced_sells: Option<Tick>,
}

struct Admissions {
    // Each slot can fund one absence at a time. The timestamp prevents an
    // earlier personal tick reusing a slot just returned on another worker.
    available: BinaryHeap<Reverse<Tick>>,
    transitions: Vec<Event>,
    allocator: Option<Allocator>,
}

/// Only transitions share state. Selection uses aged group statistics at entry.
/// No per-tick cross-account scan, synchronisation or balance comparison.
pub struct Roster {
    pub size: usize,
    pub floor: usize,
    rule: DividendTurnover,
    selection: Succession,
    ledger: Mutex<Admissions>,
}

impl Roster {
    pub fn new(rule: DividendTurnover, size: usize) -> Arc<Self> {
        Self::with_selection(rule, size, Succession::Inherit, [0; 9])
    }
    pub fn with_selection(
        rule: DividendTurnover,
        size: usize,
        selection: Succession,
        prior: [usize; 9],
    ) -> Arc<Self> {
        let floor = (size * rule.floor_pct as usize).div_ceil(100);
        Arc::new(Self {
            size,
            floor,
            rule,
            selection,
            ledger: Mutex::new(Admissions {
                available: BinaryHeap::from(vec![Reverse(0); size - floor]),
                transitions: Vec::new(),
                allocator: (selection != Succession::Inherit)
                    .then(|| Allocator::new(selection, prior)),
            }),
        })
    }

    fn reserve(&self, tick: Tick) -> bool {
        let mut log = self.ledger.lock().unwrap();
        if log.available.peek().is_some_and(|v| v.0 <= tick) {
            log.available.pop();
            true
        } else {
            false
        }
    }

    fn record(&self, e: Event) {
        let mut log = self.ledger.lock().unwrap();
        if e.kind == "entry" {
            log.available.push(Reverse(e.tick));
        }
        if let (Some(a), Some(v)) = (&mut log.allocator, e.assessment) {
            a.record(e.tick, e.group, v.bps);
        }
        log.transitions.push(e);
    }

    pub fn take_events(&self) -> Vec<Event> {
        let mut rows = std::mem::take(&mut self.ledger.lock().unwrap().transitions);
        rows.sort_unstable_by_key(|e| (e.tick, e.account));
        rows
    }
}

fn operator(
    start: &Start,
    clock: Clock,
    a: styles::Assignment,
    behavior: Behavior,
    log: Option<&Arc<styles::CostLog>>,
) -> Learner {
    let mut trader = Learner::new(start, Some(clock));
    trader.cash_rebid = behavior.cash_rebid;
    let mut p = Profile::new(start, a);
    p.five(start, a, behavior);
    trader.maker_budget = behavior.maker_budget && p.bilateral();
    if let Some(log) = log {
        p.log_costs(log);
    }
    trader.profile = Some(p);
    trader
}

pub fn participant(
    start: &Start,
    timing: Settings,
    recorder: &Arc<Recorder>,
    a: styles::Assignment,
    behavior: Behavior,
    roster: Option<&Arc<Roster>>,
    log: Option<&Arc<styles::CostLog>>,
) -> Box<dyn Bot> {
    let clock = Clock::new(start, timing, false, Arc::clone(recorder));
    let trader = operator(start, clock, a, behavior, log);
    let Some(roster) = roster else {
        return Box::new(trader);
    };
    Box::new(Desk::new(
        start,
        a,
        behavior,
        Arc::clone(roster),
        log.cloned(),
        trader,
    ))
}

#[derive(Clone, Copy)]
enum Phase {
    Trading,
    Unwind(Tick),
    Vacant(Tick),
}

struct Desk {
    roster: Arc<Roster>,
    template: Start,
    core: Vec<Qty>,
    keep: Vec<Qty>,
    assignment: styles::Assignment,
    behavior: Behavior,
    log: Option<Arc<styles::CostLog>>,
    agent: Learner,
    policy: DividendPolicy,
    opening_style: &'static str,
    statement: Option<DividendStatement>,
    entry_withdrawn: Money,
    entry_deposited: Money,
    review_net: Money,
    tenure: DividendTenure,
    phase: Phase,
    breached: Option<Tick>,
    retry: Tick,
    due: Tick,
    cursor: usize,
    offered: Qty,
    sold: Qty,
    fees: Money,
}

impl Desk {
    fn new(
        s: &Start,
        a: styles::Assignment,
        behavior: Behavior,
        roster: Arc<Roster>,
        log: Option<Arc<styles::CostLog>>,
        agent: Learner,
    ) -> Self {
        let initial = s.cash
            + s.shares
                .iter()
                .zip(&s.rules.stocks)
                .map(|(&q, b)| q * b.initial_price)
                .sum::<Money>();
        let mut desk = Self {
            roster,
            template: s.clone(),
            core: s.shares.clone(),
            keep: Vec::new(),
            assignment: a,
            behavior,
            log,
            policy: agent.dividend_policy().unwrap(),
            opening_style: agent.dividend_policy().unwrap().style,
            statement: None,
            entry_withdrawn: 0,
            entry_deposited: 0,
            review_net: 0,
            agent,
            tenure: DividendTenure {
                generation: 0,
                entered: 0,
                initial_equity: initial,
                reviewed: 0,
                review_equity: initial,
                loss_bps: 0,
                active_loss_bps: None,
                state: "trading",
                vacant: 0,
                vacant_decisions: 0,
            },
            phase: Phase::Trading,
            breached: None,
            retry: 0,
            due: Tick::MAX,
            cursor: s.account_index % s.shares.len(),
            offered: 0,
            sold: 0,
            fees: 0,
        };
        desk.draw_limits();
        desk
    }

    fn seed(&self) -> u64 {
        self.assignment.seed ^ (self.tenure.generation as u64).wrapping_mul(0xbe38_216a_8431_63b7)
    }
    fn draw(&self, [lo, hi]: [u32; 2], stream: u64) -> u32 {
        let salt = (self.template.account_index as u64).wrapping_mul(0xa71c_85bf_3039_9c55);
        ChaCha8Rng::seed_from_u64(self.seed() ^ stream ^ salt).gen_range(lo..=hi)
    }
    fn draw_limits(&mut self) {
        self.tenure.loss_bps = self.draw(self.roster.rule.loss_bps, 0x4180_6382_f1a8_2a15);
        self.tenure.active_loss_bps = self
            .roster
            .rule
            .active_loss_bps
            .map(|v| self.draw(v, 0x2f64_0193_4c53_7ac1));
        self.schedule_review(self.tenure.entered, self.tenure.initial_equity);
    }
    fn schedule_review(&mut self, tick: Tick, equity: Money) {
        self.review_net = self.net_to_client();
        self.tenure.reviewed = tick;
        self.tenure.review_equity = equity;
        self.due = self.roster.rule.review_ticks.map_or(Tick::MAX, |range| {
            tick.saturating_add(self.draw(range, 0xd147_bc3a_b653_c129 ^ u64::from(tick)))
        });
    }
    // The desk can mark the inventory held at the last review. It cannot reconstruct
    // hypothetical personal dividends for shares it no longer owns.
    fn reference(&self, o: &Observation) -> Money {
        self.template.cash
            + self
                .template
                .shares
                .iter()
                .zip(&o.books)
                .map(|(&q, b)| q * b.mark)
                .sum::<Money>()
    }
    // Subscriptions buy real inventory but aren't strategy profits. Measure
    // net distributions relative to the current operator, including redemptions.
    fn net_to_client(&self) -> Money {
        self.statement.map_or(0, |s| {
            (s.withdrawn - self.entry_withdrawn) - (s.deposited - self.entry_deposited)
        })
    }
    fn assessment(&self, o: &Observation) -> Option<Assessment> {
        self.statement.map(|_| {
            Assessment::new(
                self.tenure.reviewed,
                o.tick,
                self.tenure.review_equity,
                self.reference(o),
                o.account.equity + self.net_to_client() - self.review_net,
            )
        })
    }
    fn event(
        &self,
        o: &Observation,
        kind: &'static str,
        deadline: Option<Tick>,
        assessment: Option<Assessment>,
        draw: Option<Draw>,
    ) {
        let t = self.tenure;
        self.roster.record(Event {
            tick: o.tick,
            account: self.template.account_index,
            group: self.policy.style,
            generation: t.generation,
            kind,
            entered: t.entered,
            entry_equity: t.initial_equity,
            reviewed: t.reviewed,
            review_equity: t.review_equity,
            loss_bps: t.loss_bps,
            active_loss_bps: t.active_loss_bps,
            reference: self.reference(o),
            breached: self.breached,
            deadline,
            equity: o.account.equity,
            cash: o.account.cash,
            shares: o.account.shares.clone(),
            offered: self.offered,
            sold: self.sold,
            fees: self.fees,
            statement: self.statement,
            marks: self
                .statement
                .map(|_| std::array::from_fn(|i| o.books[i].mark)),
            assessment,
            draw,
            entry_withdrawn: self.statement.map(|_| self.entry_withdrawn),
            entry_deposited: self.entry_deposited,
            paced_sells: if kind == "exit" {
                self.policy.paced_sells
            } else {
                None
            },
        });
    }

    // Recheck on actual decisions. Unobserved time never supplies evidence
    // of a second loss. A recovery before confirmation resets the timer.
    fn stop(&mut self, o: &Observation) -> bool {
        let t = self.tenure;
        let rule = self.roster.rule;
        let base = i128::from(t.initial_equity);
        let wealth = i128::from(o.account.equity) + i128::from(self.net_to_client());
        let recent = wealth - i128::from(self.review_net);
        let absolute = (base - wealth) * 10_000;
        let hard = absolute >= base.max(1) * i128::from(t.loss_bps);
        let active = t.active_loss_bps.is_some_and(|cutoff| {
            let period = i128::from(t.review_equity);
            let required = period.max(1) * i128::from(cutoff);
            o.tick - t.reviewed >= rule.min_tenure
                && (period - recent) * 40_000 >= required
                && (i128::from(self.reference(o)) - recent) * 10_000 >= required
        });
        if o.tick - t.entered < rule.min_tenure || !(hard || active) {
            self.breached = None;
            // Refresh the performance benchmark only. A pending breach
            // postpones this review; no overnight forgiveness, cash, change
            // of trader, new clock or reset of the absolute loss boundary.
            if o.tick >= self.due {
                let assessment = self.assessment(o);
                self.schedule_review(o.tick, o.account.equity);
                self.template.cash = o.account.cash;
                self.template.shares.clone_from(&o.account.shares);
                self.event(o, "review", Some(self.due), assessment, None);
            }
            return false;
        }
        let since = *self.breached.get_or_insert(o.tick);
        if o.tick - since < rule.confirm_ticks || o.tick < self.retry {
            return false;
        }
        if !self.roster.reserve(o.tick) {
            self.retry = o.tick.saturating_add(20);
            return false;
        }
        let end = o.tick.saturating_add(rule.unwind_ticks);
        self.phase = Phase::Unwind(end);
        self.tenure.state = "unwind";
        self.keep = o
            .account
            .shares
            .iter()
            .zip(&self.core)
            .map(|(&qty, &core)| {
                let available = if rule.retain_core {
                    (qty - core).max(0)
                } else {
                    qty
                };
                qty - available * i64::from(rule.unwind_pct) / 100
            })
            .collect();
        let mut old = self.agent.profile.take().unwrap();
        old.retire(o.tick);
        self.policy = old.stats;
        self.agent.intent = None;
        self.event(o, "stop", Some(end), None, None);
        true
    }

    fn exit_order(&mut self, o: &Observation, end: Tick) -> Vec<Action> {
        for f in &o.fills {
            if !f.maker && f.side == Side::Sell {
                self.sold += f.qty;
                self.fees += f.fee;
            }
        }
        if !o.open_orders.is_empty() {
            return vec![Action::CancelAll { stock: None }];
        }
        let excess = |s: usize| o.account.shares[s] - self.keep[s];
        if o.tick >= end || (0..o.books.len()).all(|s| excess(s) <= 0) {
            let delay = self.draw(self.roster.rule.vacancy_ticks, 0x15ab_18bd_d3af_a60d);
            let until = o.tick.saturating_add(delay);
            self.phase = Phase::Vacant(until);
            self.tenure.state = "vacant";
            self.event(o, "exit", Some(until), self.assessment(o), None);
            return Vec::new();
        }
        // Rotate one real, price-protected IOC per opportunity. If liquidity
        // runs out the account keeps the unfilled stock, including its yield.
        for _ in 0..o.books.len() {
            let s = self.cursor;
            self.cursor = (s + 1) % o.books.len();
            let qty = o.account.sellable[s].min(self.agent.lot).min(excess(s));
            if qty <= 0 {
                continue;
            }
            let Some(bid) = o.books[s].best_bid() else {
                continue;
            };
            if bid * 100 < o.books[s].mark * 96 {
                continue;
            }
            self.offered += qty;
            return vec![Action::Limit {
                stock: s,
                side: Side::Sell,
                price: bid,
                qty,
                tif: Tif::Ioc,
                cid: 0,
            }];
        }
        Vec::new()
    }

    fn enter(&mut self, o: &Observation) {
        self.tenure.entered = o.tick;
        self.tenure.initial_equity = o.account.equity;
        self.tenure.generation += 1;
        self.entry_withdrawn = self.statement.map_or(0, |s| s.withdrawn);
        self.entry_deposited = self.statement.map_or(0, |s| s.deposited);
        let draw = if self.roster.selection != Succession::Inherit {
            let ticket = self.draw([0, u32::MAX], 0x8760_ba7e_93fe_019d);
            Some(
                self.roster
                    .ledger
                    .lock()
                    .unwrap()
                    .allocator
                    .as_ref()
                    .unwrap()
                    .select(o.tick, ticket, &mut self.assignment),
            )
        } else {
            None
        };
        self.draw_limits();
        self.tenure.state = "trading";
        let a = styles::Assignment {
            seed: self.seed(),
            ..self.assignment
        };
        self.template.cash = o.account.cash;
        self.template.shares.clone_from(&o.account.shares);
        for (stock, b) in self.template.rules.stocks.iter_mut().zip(&o.books) {
            stock.initial_price = b.mark;
        }
        let clock = self.agent.clock.take().unwrap();
        let rights = self.agent.rights;
        self.agent = operator(&self.template, clock, a, self.behavior, self.log.as_ref());
        self.agent.redemption = self.statement.and_then(|s| s.redemption);
        if rights != u8::MAX {
            self.agent.on_dividend_rights(rights);
        }
        // Risk benchmarks use actual entry holdings. Size new targets from
        // available capital, even on an all-cash mandate.
        for asset in &mut self.agent.assets {
            asset.initial = (o.account.equity / (2 * o.books.len() as i64) / asset.opening).max(1);
        }
        self.policy = self.agent.dividend_policy().unwrap();
        self.phase = Phase::Trading;
        self.breached = None;
        self.retry = 0;
        self.offered = 0;
        self.sold = 0;
        self.fees = 0;
        self.event(
            o,
            "entry",
            (self.due != Tick::MAX).then_some(self.due),
            None,
            draw,
        );
    }

    fn fixed_due(&self, tick: Tick) -> bool {
        (tick + self.agent.phase % self.agent.every).is_multiple_of(self.agent.every)
    }
}

impl Bot for Desk {
    fn on_dividend_rights(&mut self, active: u8) {
        self.agent.on_dividend_rights(active);
    }
    fn dividend_policy(&self) -> Option<DividendPolicy> {
        let mut meta = self.agent.dividend_policy().unwrap_or(self.policy);
        meta.tenure = Some(self.tenure);
        if self.roster.selection != Succession::Inherit {
            meta.opening_style = Some(self.opening_style);
        }
        Some(meta)
    }
    fn dividend_admission(&self) -> Option<u32> {
        matches!(self.phase, Phase::Vacant(_)).then_some(self.tenure.generation + 1)
    }
    fn on_dividend_statement(&mut self, statement: DividendStatement) {
        self.statement = Some(statement);
        self.agent.redemption = statement.redemption;
        let net = self.net_to_client();
        if let Some(p) = &mut self.agent.profile {
            p.net_withdrawn = net;
        }
    }
    fn dividend_estimate(&self, stock: usize) -> Option<f64> {
        if matches!(self.phase, Phase::Trading) {
            self.agent.dividend_estimate(stock)
        } else {
            None
        }
    }
    fn on_dividend_rest(&mut self, rest: DividendRest<'_>) {
        if matches!(self.phase, Phase::Trading) {
            self.agent.on_dividend_rest(rest);
        }
    }
    fn dividend_waiting(&mut self, tick: Tick) -> bool {
        let waiting = self.agent.dividend_waiting(tick);
        if matches!(self.phase, Phase::Unwind(_))
            && self.agent.clock.as_ref().unwrap().is_fixed()
            && !self.fixed_due(tick)
        {
            return true;
        }
        if let Phase::Vacant(until) = self.phase {
            let due = !waiting
                && (!self.agent.clock.as_ref().unwrap().is_fixed() || self.fixed_due(tick));
            if tick < until || !due {
                self.tenure.vacant += 1;
                self.tenure.vacant_decisions += u32::from(due);
                return true;
            }
        }
        waiting
    }

    fn on_tick(&mut self, o: &Observation) -> Vec<Action> {
        if self.agent.clock.as_ref().unwrap().is_fixed() && !self.fixed_due(o.tick) {
            if matches!(self.phase, Phase::Trading) {
                return self.agent.on_tick(o);
            }
            return Vec::new();
        }
        let actions = match self.phase {
            Phase::Vacant(until) => {
                if o.tick < until {
                    return Vec::new();
                }
                self.enter(o);
                return self.agent.on_tick(o);
            }
            Phase::Trading => {
                if !self.stop(o) {
                    return self.agent.on_tick(o);
                }
                vec![Action::CancelAll { stock: None }]
            }
            Phase::Unwind(end) => self.exit_order(o, end),
        };
        let clock = self.agent.clock.as_mut().unwrap();
        let budget = clock.enter(o.tick).unwrap();
        clock.record(o.tick, !actions.is_empty(), false);
        if clock.trace {
            let stock = match actions.first() {
                Some(Action::Limit { stock, .. }) => *stock,
                _ => self.cursor,
            };
            clock.inspect(o, budget, stock, false, None, &actions);
        }
        actions
    }
}
