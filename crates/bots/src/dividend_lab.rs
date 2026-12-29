//! Strategies exclusively for the private-dividend study. No dependency on the
//! engine, scheduled shocks, dividend groups, or latent individual paths.
pub mod activity;
mod client_cash;
pub mod evolution;
pub mod five;
pub mod funds;
mod paired_quotes;
mod research;
pub use research::research_seat;
pub mod styles;
use styles::{Profile, Proposal};
#[cfg(test)]
#[path = "dividend_lab/tests.rs"]
mod tests;
use activity::{Budget, Clock, Recorder, Settings};
use bot_api::{
    Action, Bot, DividendPanel, DividendRest, Money, Observation, Price, Qty, Side, Start, Tick,
    Tif,
};
use std::sync::Arc;

pub fn participant(
    start: &Start,
    timing: Settings,
    ordinary: &Arc<Recorder>,
    a: styles::Assignment,
) -> Box<dyn Bot> {
    participant_with_log(start, timing, ordinary, a, None)
}

pub fn participant_with_log(
    start: &Start,
    timing: Settings,
    ordinary: &Arc<Recorder>,
    a: styles::Assignment,
    log: Option<&Arc<styles::CostLog>>,
) -> Box<dyn Bot> {
    let clock = Clock::new(start, timing, false, Arc::clone(ordinary));
    let mut agent = Learner::new(start, Some(clock));
    let mut profile = Profile::new(start, a);
    if let Some(log) = log {
        profile.log_costs(log);
    }
    agent.profile = Some(profile);
    Box::new(agent)
}

pub fn factory(name: &str, start: &Start) -> Option<Box<dyn Bot>> {
    match name {
        "learner" => Some(Box::new(Learner::new(start, None))),
        "chart" | "oracle" => Some(Box::new(Trader::new(start, None))),
        _ => None,
    }
}

/// The CLI owns the collectors. Only this account's clock is built here.
pub fn timed_factory(
    name: &str,
    start: &Start,
    settings: Settings,
    learners: &Arc<Recorder>,
    seats: &Arc<Recorder>,
) -> Option<Box<dyn Bot>> {
    let seat = name != "learner";
    let clock = Clock::new(
        start,
        settings,
        seat,
        Arc::clone(if seat { seats } else { learners }),
    );
    match name {
        "learner" => Some(Box::new(Learner::new(start, Some(clock)))),
        "chart" | "oracle" => Some(Box::new(Trader::new(start, Some(clock)))),
        _ => None,
    }
}

/// A short-lived target, not a promise to trade. The account's settled
/// position and the live order are authoritative, even after partial fills.
#[derive(Clone, Copy)]
struct Intent {
    window: Tick,
    started: Tick,
    until: Tick,
    stock: usize,
    side: Side,
    previous: Qty,
    target: Qty,
    waited: bool,
}

impl Intent {
    fn remaining(self, q: Qty) -> Qty {
        match self.side {
            Side::Buy => self.target - q,
            Side::Sell => q - self.target,
        }
    }
}

#[derive(Clone, Copy)]
struct Belief {
    mean: f64,
    anchor: f64,
    initial: Qty,
    opening: Price,
}

impl Belief {
    fn target(&self, equity: i64, mark: Price, stocks: usize, capital: bool) -> f64 {
        if capital {
            // Equal-weight half the portfolio. A fall in price allows a larger
            // position without increasing exposure as a share of net worth.
            (equity.max(0) as f64 / (2 * stocks) as f64 / mark as f64).max(1.)
        } else {
            self.initial as f64
        }
    }
    fn limit(&self, equity: i64, bid: Price, stocks: usize, capital: bool) -> Qty {
        if capital {
            (equity.max(0) as i128 * 2 / stocks as i128 / i128::from(bid)) as Qty
        } else {
            4 * self.initial
        }
    }
}

#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
struct Learner {
    rights: u8,
    profile: Option<Profile>,
    max_actions: usize,
    max_orders: usize,
    clock: Option<Clock>,
    intent: Option<Intent>,
    assets: Vec<Belief>,
    alpha: f64,
    horizon: f64,
    every: Tick,
    phase: Tick,
    lot: Qty,
    hurdle: f64,
    fee: i64,
    min_fee: i64,
    scale: f64,
    capital: bool,
    yield_hurdle: bool,
    cash_rebid: bool,
    maker_budget: bool,
    owner_budget: bool,
    // Unfrozen trading cash earmarked by this desk for its own investor.
    redemption: Option<Money>,
}

impl Learner {
    fn new(s: &Start, clock: Option<Clock>) -> Self {
        let hurdle = s.param("hurdle", 25.0);
        let every = s.param("every", 3.0) as Tick;
        let assets = s
            .rules
            .stocks
            .iter()
            .zip(&s.shares)
            .map(|(stock, &q)| Belief {
                mean: hurdle,
                anchor: stock.initial_price as f64,
                initial: q.max(1),
                opening: stock.initial_price,
            })
            .collect();
        Self {
            clock,
            rights: u8::MAX,
            profile: None,
            max_actions: s.rules.max_actions_per_tick,
            max_orders: s.rules.max_open_orders,
            intent: None,
            assets,
            alpha: 1.0 / s.param("memory", 40.0),
            horizon: s.param("horizon", 500.0),
            every,
            phase: s.account_index as Tick,
            lot: s.param("lot", 8.0) as Qty,
            hurdle,
            scale: s.rules.dividend_scale as f64,
            fee: s.rules.trade_fee_bps,
            min_fee: s.rules.min_fee_per_share,
            capital: s.param("value_inventory", 0.) == 1.,
            yield_hurdle: s.param("yield_hurdle", 0.) == 1.,
            cash_rebid: false,
            maker_budget: false,
            owner_budget: false,
            redemption: None,
        }
    }

    fn observe(&mut self, samples: impl Iterator<Item = (Money, Price)>) {
        if self.profile.as_ref().is_some_and(|p| p.stats.trading_only) {
            return;
        }
        let legacy = self.profile.as_ref().is_none_or(Profile::legacy_anchor);
        for (b, (sample, mark)) in self.assets.iter_mut().zip(samples) {
            b.mean += self.alpha * (sample as f64 - b.mean);
            if legacy {
                b.anchor += (mark as f64 - b.anchor) / 150.0;
            }
        }
    }

    fn original(&self, o: &Observation, s: usize) -> Proposal {
        let b = self.assets[s];
        let book = &o.books[s];
        let q = o.account.shares[s];
        // A forecast of resale plus privately estimated carry, less a charge for
        // concentration. No order is guaranteed a counterparty at that value.
        let inventory =
            q as f64 / b.target(o.account.equity, book.mark, self.assets.len(), self.capital) - 1.0;
        let hurdle = if self.yield_hurdle {
            self.hurdle * b.anchor / b.opening as f64
        } else {
            self.hurdle
        };
        let fair =
            b.anchor * (1.0 - inventory * 0.028) + (b.mean - hurdle) * self.horizon / self.scale;
        let edge = fair - book.mark as f64;
        let tolerance = 1.5_f64.max(0.0015 * b.anchor);
        let cap = (book.mark / 40).max(2);
        if edge > tolerance {
            let p = ((fair - 1.).floor() as Price)
                .min(book.mark + cap)
                .min(book.best_ask().unwrap_or(book.mark + cap))
                .clamp(1, 100_000_000);
            Proposal::Limit(Side::Buy, p, self.lot)
        } else if edge < -tolerance && q > 0 {
            let p = ((fair + 1.).ceil() as Price)
                .max(book.mark - cap)
                .max(book.best_bid().unwrap_or(book.mark - cap))
                .clamp(1, 100_000_000);
            Proposal::Limit(Side::Sell, p, self.lot)
        } else {
            Proposal::Wait
        }
    }

    // Private-dividend desks cannot borrow. Displayed buying power has a
    // zero floor, so releasing a bid may first cover a shortfall on old bids.
    fn cash_after_cancel(o: &Observation, released: Money) -> Money {
        let remaining = (o.account.reserved_buy - released).max(0);
        (o.account.cash - remaining)
            .max(0)
            .min(o.account.buying_power + released)
    }

    fn quote(
        &self,
        o: &Observation,
        s: usize,
        intent: Option<Intent>,
        proposal: Proposal,
    ) -> (Vec<Action>, Option<(Side, Qty)>) {
        let b = self.assets[s];
        let q = o.account.shares[s];
        let original = matches!(proposal, Proposal::Original);
        let proposal = if original {
            self.original(o, s)
        } else {
            proposal
        };
        let old = o.open_orders.iter().find(|ord| ord.stock == s);
        let mut actions = Vec::new();
        let reserve = |price: Price| price + self.min_fee.max((price * self.fee + 9999) / 10000);
        let affordable = |p| {
            let release = old
                .filter(|ord| ord.side == Side::Buy)
                .map_or(0, |ord| reserve(ord.price) * ord.remaining);
            let budget = if self.cash_rebid || self.redemption.is_some() {
                Self::cash_after_cancel(o, release)
            } else {
                o.account.buying_power + release
            };
            let afford = (budget - self.redemption.unwrap_or(0)).max(0) / reserve(p);
            let limit = b.limit(o.account.equity, p, self.assets.len(), self.capital);
            afford.min(limit - q)
        };
        if let Proposal::Cross {
            side,
            limit,
            qty,
            tag,
            rest,
        } = proposal
        {
            if let Some(order) = old {
                actions.push(Action::Cancel {
                    order_id: order.order_id,
                });
            }
            let qty = qty.min(self.lot).min(if side == Side::Sell {
                q
            } else {
                affordable(limit)
            });
            if qty <= 0 {
                return (actions, None);
            }
            actions.push(Action::Limit {
                stock: s,
                side,
                price: limit,
                qty,
                tif: if rest { Tif::Gtc } else { Tif::Ioc },
                cid: tag,
            });
            return (actions, Some((side, qty)));
        }
        if let Proposal::TakeProfit {
            bid,
            quantity,
            unit_cost,
        } = proposal
        {
            if let Some(order) = old {
                actions.push(Action::Cancel {
                    order_id: order.order_id,
                });
            }
            let qty = quantity.min(self.lot).min(q);
            actions.push(Action::Limit {
                stock: s,
                side: Side::Sell,
                price: bid,
                qty,
                tif: Tif::Ioc,
                cid: styles::PROFIT_TAG | unit_cost as u64,
            });
            return (actions, Some((Side::Sell, qty)));
        }
        let mut desired = None;
        let mut replace = |side, p, mut qty: Qty| {
            if let Some(plan) = intent.filter(|i| i.side == side) {
                qty = qty.min(plan.remaining(q));
            }
            if let Some(order) = old {
                if order.side == side
                    && order.price == p
                    && qty > 0
                    && (original || order.remaining <= qty)
                {
                    desired = Some((side, order.remaining));
                    return;
                }
                actions.push(Action::Cancel {
                    order_id: order.order_id,
                });
            }
            if qty > 0 {
                actions.push(Action::limit(s, side, p, qty));
                desired = Some((side, qty));
            }
        };
        if let Proposal::Limit(Side::Buy, p, amount) = proposal {
            replace(Side::Buy, p, amount.min(self.lot).min(affordable(p)));
        } else if let Proposal::Limit(Side::Sell, p, amount) = proposal {
            replace(Side::Sell, p, amount.min(self.lot).min(q));
        } else if let Some(order) = old {
            actions.push(Action::Cancel {
                order_id: order.order_id,
            });
        }
        (actions, desired)
    }

    fn select(&mut self, o: &Observation) -> Option<(usize, Budget, Option<Intent>)> {
        let t = o.tick + self.phase % self.every;
        let fixed = self.clock.as_ref().is_none_or(Clock::is_fixed);
        if fixed && !t.is_multiple_of(self.every) {
            return None;
        }
        let budget = match &mut self.clock {
            Some(clock) => clock.enter(o.tick)?,
            None => Budget {
                start: o.tick,
                left: 1,
            },
        };
        if fixed {
            let s = ((t / self.every + self.phase / self.every) as usize) % self.assets.len();
            return Some((s, budget, None));
        }
        let clock = self.clock.as_mut().unwrap();
        if let Some(mut plan) = self
            .intent
            .take()
            .filter(|i| i.window == budget.start && o.tick < i.until)
        {
            let q = o.account.shares[plan.stock];
            let progressed = plan.remaining(q) < plan.remaining(plan.previous);
            clock.recheck(o.tick, progressed, plan.waited);
            if plan.remaining(q) > 0 {
                plan.waited |= !progressed;
                return Some((plan.stock, budget, Some(plan)));
            }
        }
        Some((clock.next_stock(self.assets.len()), budget, None))
    }
}

impl Bot for Learner {
    #[cfg(feature = "dividend-branch-audit")]
    fn dividend_fork(&self) -> Option<Box<dyn Bot>> {
        Some(Box::new(self.clone()))
    }

    fn on_dividend_rights(&mut self, active: u8) {
        let changed = self.rights ^ active;
        self.rights = active;
        for (s, asset) in self.assets.iter_mut().enumerate() {
            if changed & (1 << s) != 0 {
                // A new contract starts from the prior. An expired one earns
                // exactly zero, even if the previous estimate was very high.
                asset.mean = if active & (1 << s) == 0 {
                    0.
                } else {
                    self.hurdle
                };
            }
        }
        if self.intent.is_some_and(|p| changed & (1 << p.stock) != 0) {
            self.intent = None;
        }
        if let Some(p) = &mut self.profile {
            p.rights_changed(active);
        }
    }

    fn dividend_policy(&self) -> Option<bot_api::DividendPolicy> {
        self.profile.as_ref().map(|p| p.stats)
    }

    fn dividend_estimate(&self, stock: usize) -> Option<f64> {
        if self.profile.as_ref().is_some_and(|p| p.stats.trading_only) {
            return None;
        }
        self.assets.get(stock).map(|b| b.mean)
    }

    fn dividend_waiting(&mut self, tick: Tick) -> bool {
        self.clock.as_mut().is_some_and(|clock| clock.waiting(tick))
    }

    fn on_dividend_rest(&mut self, rest: DividendRest<'_>) {
        self.intent = None;
        self.observe(rest.samples.iter().copied().zip(rest.marks.iter().copied()));
    }

    fn on_tick(&mut self, o: &Observation) -> Vec<Action> {
        self.observe(o.books.iter().map(|b| (b.dividend, b.mark)));
        if let Some(p) = &mut self.profile {
            p.receive(o);
        }
        let Some((mut s, budget, mut plan)) = self.select(o) else {
            return Vec::new();
        };
        let mut focused = false;
        let proposal = if let Some(p) = &mut self.profile {
            p.set_opening(self.clock.as_ref().is_some_and(|c| c.reopening(o.tick)));
            p.update(o, &mut self.assets);
            if self.clock.as_ref().is_some_and(|c| !c.is_fixed()) {
                p.window_left = budget.left;
            }
            if budget.left == 1
                && self.clock.as_ref().is_some_and(|c| {
                    (!c.is_fixed() && p.guard_quotes) || c.last_of_session(o.tick, budget)
                })
            {
                // One real cancellation on the last available tick. Orders
                // still trade through an unexpected lag skip or a lost race.
                let actions = if o.open_orders.is_empty() {
                    Vec::new()
                } else {
                    vec![Action::CancelAll { stock: None }]
                };
                let clock = self.clock.as_ref().unwrap();
                clock.record(o.tick, !actions.is_empty(), false);
                if clock.trace {
                    clock.inspect(o, budget, s, false, None, &actions);
                }
                return actions;
            }
            if self.owner_budget || self.redemption.is_some() {
                p.size_inventory(o, &self.assets, self.redemption.unwrap_or(0));
            }
            if self
                .redemption
                .is_some_and(|due| due > 0 && o.account.cash - o.account.reserved_buy < due)
            {
                // A redemption may require cancelling both sides. Never leave
                // the other half of a paired quote live during an urgent sale.
                let (stock, actions) = self.prepare_redemption(o, s);
                if let Some(clock) = &self.clock {
                    clock.record(o.tick, !actions.is_empty(), false);
                    if clock.trace {
                        clock.inspect(o, budget, stock, false, None, &actions);
                    }
                }
                return actions;
            }
            if let Some((stock, proposal)) = p.focus(o, budget.left, s) {
                s = stock;
                plan = None;
                focused = true;
                proposal
            } else {
                let request = p.proposal(o, &self.assets, s, plan);
                let decision = p.cost_decision(o, s, request);
                let decision = if p.stats.paced_sells.is_some() {
                    p.pace_sale(o, s, decision)
                } else {
                    decision
                };
                p.stage(o, s, budget, plan, decision)
            }
        } else {
            Proposal::Original
        };
        let paired_stop = matches!(proposal, Proposal::Both { .. })
            && self.profile.as_ref().is_some_and(|p| p.switched);
        let (mut actions, desired) = if paired_stop {
            // Two quotes per stock may exceed the per-tick cancel budget.
            (vec![Action::CancelAll { stock: None }], None)
        } else if let Proposal::Both { bid, ask, band } = proposal {
            // Paired quotes are maintained stock by stock; following a
            // one-way target here would starve the other nine books.
            let (actions, bidding, offering) = self.paired_quotes(o, s, bid, ask, band);
            let stats = &mut self.profile.as_mut().unwrap().stats;
            stats.bid_ticks += u32::from(bidding);
            stats.ask_ticks += u32::from(offering);
            (actions, None)
        } else {
            self.quote(o, s, plan, proposal)
        };
        let repriced = plan.is_some() && actions.len() == 2;
        if let Some(p) = &mut self.profile {
            p.withdraw(o, s, &mut actions, self.max_actions);
            match desired {
                Some((Side::Buy, _)) => p.stats.bid_ticks += 1,
                Some((Side::Sell, _)) => p.stats.ask_ticks += 1,
                None => (),
            }
            if p.switched && !paired_stop {
                let room = self.max_actions.saturating_sub(actions.len());
                actions.extend(
                    o.open_orders
                        .iter()
                        .filter(|ord| ord.stock != s)
                        .take(room)
                        .map(|ord| Action::Cancel {
                            order_id: ord.order_id,
                        }),
                );
            }
        }
        if let Some(clock) = &self.clock {
            if clock.trace {
                let goal = desired.map(|(side, qty)| {
                    o.account.shares[s] + if side == Side::Buy { qty } else { -qty }
                });
                clock.inspect(o, budget, s, plan.is_some(), goal, &actions);
            }
            clock.record(o.tick, !actions.is_empty(), repriced);
            if !focused && clock.follow && budget.left > 1 {
                if let Some((side, qty)) = desired {
                    let q = o.account.shares[s];
                    // Spend part of the remaining time on this idea. Keep the
                    // original deadline on rechecks so a dry book cannot renew
                    // the time allocation forever. Resting GTCs may outlive it.
                    let old = plan.filter(|i| i.side == side);
                    let until = old.map_or_else(
                        || o.tick + 1 + (budget.left - 1).div_ceil(self.assets.len() as Tick),
                        |i| i.until,
                    );
                    if until > o.tick + 1 {
                        self.intent = Some(Intent {
                            window: budget.start,
                            started: old.map_or(o.tick, |i| i.started),
                            until,
                            stock: s,
                            side,
                            previous: q,
                            target: q + if side == Side::Buy { qty } else { -qty },
                            waited: old.is_some_and(|i| i.waited),
                        });
                    }
                }
            }
        }
        actions
    }
}

/// The control and informed seats use the same budget, clock and execution.
/// The extra input is a cross-sectional mean of current centers or realized
/// samples. No access to who has cash, shares or outstanding orders.
#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
struct Trader {
    overlay: Vec<research::Position>,
    clock: Option<Clock>,
    intent: Option<Intent>,
    initial: Vec<Qty>,
    fast: Vec<f64>,
    slow: Vec<f64>,
    normal: Vec<f64>,
    scale: f64,
    offset: usize,
    fee: i64,
    min_fee: i64,
    max_actions: usize,
    use_samples: bool,
}

impl Trader {
    fn new(s: &Start, clock: Option<Clock>) -> Self {
        let slow: Vec<f64> = s
            .rules
            .stocks
            .iter()
            .map(|x| x.initial_price as f64)
            .collect();
        Self {
            clock,
            intent: None,
            overlay: Vec::new(),
            initial: s.shares.clone(),
            fast: slow.clone(),
            slow,
            normal: vec![0.; s.shares.len()],
            scale: s.rules.dividend_scale as f64,
            offset: s.param("offset", 0.) as usize,
            fee: s.rules.trade_fee_bps,
            min_fee: s.rules.min_fee_per_share,
            max_actions: s.rules.max_actions_per_tick,
            use_samples: s.param("use_samples", 0.) == 1.,
        }
    }
    fn observe(
        &mut self,
        tick: Tick,
        marks: impl Iterator<Item = Price>,
        panel: Option<DividendPanel<'_>>,
        s: usize,
    ) -> f64 {
        let mut surprise = 0.;
        let (price_memory, income_memory) = if self.overlay.is_empty() {
            (64., 120.)
        } else {
            (160., 600.)
        };
        for (i, mark) in marks.enumerate() {
            self.fast[i] += (mark as f64 - self.fast[i]) / 8.;
            self.slow[i] += (mark as f64 - self.slow[i]) / price_memory;
            if let Some(p) = &panel {
                let totals = &p.totals[i];
                let sum = if self.use_samples {
                    totals.realized
                } else {
                    totals.centers
                };
                let signal = sum as f64 / p.earners as f64;
                if tick == 0 {
                    self.normal[i] = signal;
                }
                if i == s {
                    surprise = (signal - self.normal[i]) / self.scale;
                }
                self.normal[i] += (signal - self.normal[i]) / income_memory;
            }
        }
        surprise
    }

    fn decide(&mut self, o: &Observation, panel: Option<DividendPanel<'_>>) -> Vec<Action> {
        if !self.overlay.is_empty() {
            for f in &o.fills {
                self.overlay[f.stock].receive(f);
            }
        }
        let final_close = self
            .clock
            .as_ref()
            .map_or(o.ticks_total, |c| c.final_close(o.ticks_total));
        let wind_down = final_close.saturating_sub(o.tick) <= 120;
        let mut s = (o.tick as usize + self.offset) % o.books.len();
        let mut follow_until = None;
        if let Some(clock) = &mut self.clock {
            let Some(budget) = clock.enter(o.tick) else {
                return Vec::new();
            };
            if clock.follow && !wind_down {
                let mut until = o.tick + 1 + (budget.left - 1).div_ceil(o.books.len() as Tick);
                let mut waited = false;
                if let Some(plan) = self
                    .intent
                    .take()
                    .filter(|p| p.window == budget.start && o.tick < p.until)
                {
                    let q = o.account.shares[plan.stock];
                    let progress = plan.remaining(q) < plan.remaining(plan.previous);
                    clock.recheck(o.tick, progress, plan.waited);
                    if plan.remaining(q) > 0 {
                        s = plan.stock;
                        until = plan.until;
                        waited = plan.waited || !progress;
                    }
                }
                if until > o.tick + 1 {
                    follow_until = Some((budget.start, until, waited));
                }
            }
        }
        let surprise = self.observe(o.tick, o.books.iter().map(|b| b.mark), panel, s);
        // Both strategies try to restore every opening position through real
        // IOC orders in the closing window. Do not assume a successful exit.
        let mut orders = Vec::new();
        let mut power = o.account.buying_power;
        let scan = if wind_down { o.books.len() } else { 1 };
        for j in 0..scan {
            if orders.len() >= self.max_actions {
                break;
            }
            let stock = (s + j) % o.books.len();
            let book = &o.books[stock];
            let base = self.initial[stock];
            let signal =
                (self.fast[stock] - self.slow[stock] + surprise * 600.) / self.slow[stock].max(1.);
            let target = if wind_down {
                base
            } else if !self.overlay.is_empty() {
                self.research_target(o, stock, surprise)
            } else if signal.abs() < 0.003 {
                continue;
            } else {
                base + (base as f64 * (signal * 70.).clamp(-1., 1.)) as i64
            };
            let diff = target - o.account.shares[stock];
            if diff == 0 {
                continue;
            }
            let size = diff.abs().min((base / 6).max(1));
            if let Some((window, until, waited)) = follow_until {
                // Re-read the live quote and target even if the opposite side
                // was empty last time. No invented fills or forced liquidation.
                self.intent = Some(Intent {
                    window,
                    started: o.tick,
                    until,
                    stock,
                    waited,
                    side: if diff > 0 { Side::Buy } else { Side::Sell },
                    previous: o.account.shares[stock],
                    target,
                });
            }
            let (side, price, qty) = if diff > 0 {
                let Some(p) = book.best_ask() else {
                    continue;
                };
                let reserve = p + self.min_fee.max((p * self.fee + 9999) / 10000);
                let qty = size.min(power / reserve);
                power -= reserve * qty;
                (Side::Buy, p, qty)
            } else {
                let Some(p) = book.best_bid() else {
                    continue;
                };
                (Side::Sell, p, size.min(o.account.sellable[stock]))
            };
            if qty > 0 && (wind_down || (price - book.mark).abs() * 100 <= book.mark * 2) {
                orders.push(Action::Limit {
                    stock,
                    side,
                    price,
                    qty,
                    tif: Tif::Ioc,
                    cid: 0,
                });
            }
        }
        if let Some(clock) = &self.clock {
            clock.record(o.tick, !orders.is_empty(), false);
        }
        orders
    }
}
impl Bot for Trader {
    #[cfg(feature = "dividend-branch-audit")]
    fn dividend_fork(&self) -> Option<Box<dyn Bot>> {
        Some(Box::new(self.clone()))
    }

    fn dividend_waiting(&mut self, tick: Tick) -> bool {
        self.clock.as_mut().is_some_and(|clock| clock.waiting(tick))
    }
    fn on_dividend_rest(&mut self, rest: DividendRest<'_>) {
        self.intent = None;
        self.observe(
            rest.tick,
            rest.marks.iter().copied(),
            rest.panel,
            usize::MAX,
        );
    }

    fn on_tick(&mut self, o: &Observation) -> Vec<Action> {
        self.decide(o, None)
    }
    fn on_dividend_panel(&mut self, o: &Observation, panel: DividendPanel<'_>) -> Vec<Action> {
        self.decide(o, Some(panel))
    }
}

#[test]
fn value_budget_matches_opening_then_follows_capital_and_bid_price() {
    let b = Belief {
        mean: 25.,
        anchor: 1200.,
        initial: 100,
        opening: 1200,
    };
    for enabled in [false, true] {
        assert_eq!(b.target(2_400_000, 1200, 10, enabled), 100.);
        assert_eq!(b.limit(2_400_000, 1200, 10, enabled), 400);
    }
    assert_eq!(b.limit(2_400_000, 120, 10, false), 400);
    assert_eq!(b.limit(2_400_000, 120, 10, true), 4000);
    assert_eq!(b.target(2_400_000, 120, 10, true), 1000.);
    assert_eq!(b.limit(1_200_000, 120, 10, true), 2000);
    assert_eq!(b.limit(-1, 1, 10, true), 0);
}
