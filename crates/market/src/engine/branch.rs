//! Short forks of a single-worker private dividend run. This module is
//! compiled only for explicit counterfactual audits. A branch is never used
//! to continue the main line. Only a normal single-worker tick is replayed,
//! in (tick, account) order, including all pending maker notifications.
use super::*;
use anyhow::{ensure, Context};

pub struct Replay<'s, 'cfg> {
    market: &'s mut Shared<'cfg>,
    next: Tick,
    obs: Observation,
}

pub struct Trial {
    pub stock: usize,
    pub cash: Money,
    pub length: Tick,
    pub clip: Qty,
    /// Include original taker sell reasons through this open tick (zero disables).
    pub seller_ticks: Tick,
    pub trace_book: bool,
}

/// An order restriction on a single stock, in inclusive open ticks. The
/// account range is half-open. Legacy plans pause buys. An explicit sell
/// pause leaves all live orders alone, including bids.
#[derive(Clone, Debug, serde::Deserialize, serde::Serialize)]
#[serde(deny_unknown_fields)]
pub struct BuyPause {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub side: Option<Side>,
    pub accounts: std::ops::Range<usize>,
    pub start: Tick,
    pub end: Tick,
    pub clear: bool,
}

/// Omit fresh orders from a cohort for a finite window. Existing orders can
/// still fill or be cancelled, and the desks keep observing the live book.
#[derive(Clone, Debug, serde::Deserialize, serde::Serialize)]
#[serde(deny_unknown_fields)]
pub struct OrderPause {
    pub styles: Vec<String>,
    pub side: Side,
    pub start: Tick,
    pub end: Tick,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub follow: Option<FollowPause>,
}

/// Reapply a strategy restriction later, either to named incumbents or
/// their complement. A replacement in the same slot is a different person.
#[derive(Clone, Debug, serde::Deserialize, serde::Serialize)]
#[serde(deny_unknown_fields)]
pub struct FollowPause {
    pub start: Tick,
    pub end: Tick,
    pub members: Vec<(usize, u32)>,
    pub except: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub mode: Option<FollowMode>,
}

impl FollowPause {
    fn validate(&self, previous: Tick, limit: Tick, accounts: usize) -> Result<()> {
        ensure!(previous < self.start && self.start <= self.end && self.end <= limit);
        ensure!(self.except || !self.members.is_empty());
        ensure!(self.members.iter().all(|&(slot, _)| slot < accounts));
        ensure!(self.members.windows(2).all(|p| p[0] < p[1]));
        Ok(())
    }

    fn blocks(&self, slot: usize, generation: u32) -> bool {
        self.members.binary_search(&(slot, generation)).is_ok() != self.except
    }
}

/// Secondary intervention, relative to the quote immediately before
/// this actor's turn. Without an override, omit orders on the original side.
#[derive(Clone, Copy, Debug, serde::Deserialize, serde::Serialize)]
pub enum FollowMode {
    JoinBid,
    PassiveBuy,
    NoSell,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub(super) enum LimitRule {
    Omit(Side),
    CapBid(Price),
}

impl FollowMode {
    fn rule(self, bid: Option<Price>, ask: Option<Price>) -> LimitRule {
        match self {
            // With no bid there is no queue to join. With no ask any
            // limit buy can rest. Never increase a proposed price.
            Self::JoinBid => LimitRule::CapBid(bid.unwrap_or(0)),
            Self::PassiveBuy => LimitRule::CapBid(ask.map_or(Price::MAX, |p| p - 1)),
            Self::NoSell => LimitRule::Omit(Side::Sell),
        }
    }
}

impl OrderPause {
    fn for_turn(&self, slot: usize, age: Tick, stock: usize, m: &Shared<'_>) -> OrderBlock<'_> {
        let follow = self.follow.as_ref().filter(|_| age > self.end);
        let rule = match follow.and_then(|p| p.mode) {
            None => LimitRule::Omit(self.side),
            Some(mode) => {
                let book = m.markets[stock].read();
                mode.rule(book.best(Side::Buy), book.best(Side::Sell))
            }
        };
        OrderBlock::Cohort {
            stock,
            styles: &self.styles,
            slot,
            follow,
            rule,
        }
    }

    fn active(&self, age: Tick) -> bool {
        (self.start..=self.end).contains(&age)
            || self
                .follow
                .as_ref()
                .is_some_and(|p| (p.start..=p.end).contains(&age))
    }
}

/// Vacant slots may admit a different strategy during on_tick. Resolve
/// cohort membership only after the submitting bot has finished its decision.
pub(super) enum OrderBlock<'a> {
    Desk(usize, Side),
    Cohort {
        stock: usize,
        styles: &'a [String],
        slot: usize,
        follow: Option<&'a FollowPause>,
        rule: LimitRule,
    },
}

impl OrderBlock<'_> {
    pub(super) fn resolve(self, bot: &dyn Bot) -> Option<(usize, LimitRule)> {
        match self {
            Self::Desk(s, side) => Some((s, LimitRule::Omit(side))),
            Self::Cohort {
                stock,
                styles,
                slot,
                follow,
                rule,
            } => {
                let who = bot.dividend_policy()?;
                if !styles.iter().any(|style| style == who.style) {
                    return None;
                }
                if let Some(follow) = follow {
                    let generation = who.tenure.map_or(0, |x| x.generation);
                    if !follow.blocks(slot, generation) {
                        return None;
                    }
                }
                Some((stock, rule))
            }
        }
    }
}

#[derive(Default, serde::Serialize)]
struct BookTrace {
    // Each row is (open tick, actor, signed price, change in displayed
    // shares). Positive price is a bid, negative an ask. All changes within
    // one actor's turn are netted. The tape identifies actual executions.
    // -1 marks the opening snapshot or a forced intervention.
    changes: Vec<[i64; 4]>,
    opening: Vec<Qty>,
    closing: Vec<Qty>,
    // Open tick, slot, new style, generation, shares issued on admission.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    entries: Vec<(Tick, usize, &'static str, u32, Qty)>,
    #[serde(skip)]
    levels: [Vec<(Price, Qty)>; 2],
}

impl BookTrace {
    fn positions(m: &Shared<'_>, stock: usize) -> Vec<Qty> {
        m.accounts
            .iter()
            .enumerate()
            .map(|(i, a)| {
                let settled = a.lock().shares[stock];
                let pending: Qty = m.mailboxes[i]
                    .lock()
                    .iter()
                    .filter(|f| f.stock == stock)
                    .map(|f| if f.side == Side::Buy { f.qty } else { -f.qty })
                    .sum();
                settled + pending
            })
            .collect()
    }

    fn record(&mut self, m: &Shared<'_>, stock: usize, age: Tick, actor: i64) {
        let b = m.markets[stock].read();
        for (index, side) in [Side::Buy, Side::Sell].into_iter().enumerate() {
            let levels = || b.price_levels(side).map(|(p, q, _)| (p, q));
            let old = &mut self.levels[index];
            if levels().eq(old.iter().copied()) {
                continue;
            }
            let sign = if side == Side::Buy { 1 } else { -1 };
            let mut changes = |p: Price, dq: Qty| {
                if dq != 0 {
                    self.changes.push([i64::from(age), actor, sign * p, dq]);
                }
            };
            let mut prev = old.iter().copied().peekable();
            for (p, q) in levels() {
                while let Some((px, size)) = prev.next_if(|&(px, _)| px < p) {
                    changes(px, -size);
                }
                let last = prev.next_if(|&(px, _)| px == p).map_or(0, |(_, size)| size);
                changes(p, q - last);
            }
            for (p, q) in prev {
                changes(p, -q);
            }
            old.clear();
            old.extend(levels());
        }
    }
}

pub struct Fork<P> {
    pub shares: Qty,
    pub desks: Vec<P>,
    pub pause: Option<BuyPause>,
    pub mute: Option<OrderPause>,
}

#[derive(Default, serde::Serialize)]
pub struct Diagnostics {
    pub cleared: Qty,
    sells: Vec<Sale>,
    #[serde(skip_serializing_if = "Option::is_none")]
    book: Option<BookTrace>,
}

#[derive(serde::Serialize)]
struct Sale {
    age: Tick,
    slot: usize,
    qty: Qty,
    cid: u64,
    style: String,
    state: Option<&'static str>,
    defensive: bool,
    remaining: Qty,
}

pub(super) fn filter_orders(
    mut actions: Vec<Action>,
    pause: Option<(usize, LimitRule)>,
) -> Vec<Action> {
    if let Some((s, rule)) = pause {
        actions.retain_mut(|a| match (a, rule) {
            (
                Action::Limit { stock, side, .. } | Action::Market { stock, side, .. },
                LimitRule::Omit(blocked),
            ) => *stock != s || *side != blocked,
            (
                Action::Limit {
                    stock,
                    side: Side::Buy,
                    price,
                    ..
                },
                LimitRule::CapBid(cap),
            ) if *stock == s => {
                *price = (*price).min(cap);
                *price > 0
            }
            (
                Action::Market {
                    stock,
                    side: Side::Buy,
                    ..
                },
                LimitRule::CapBid(_),
            ) if *stock == s => false,
            _ => true,
        });
    }
    actions
}

impl BuyPause {
    fn clear_bids(&self, m: &Shared<'_>, stock: usize) -> Qty {
        let mut cleared = 0;
        for i in self.accounts.clone() {
            let mut a = m.accounts[i].lock();
            m.drain_mailbox(&mut a);
            let ids: Vec<_> = a
                .orders
                .iter()
                .filter(|(_, o)| o.live && o.stock == stock && o.side == Side::Buy)
                .map(|(id, o)| (*id, o.remaining))
                .collect();
            for (id, qty) in ids {
                m.cancel_order(&mut a, id, AckStatus::Cancelled);
                cleared += qty;
            }
        }
        cleared
    }
}

fn policy(a: &Account) -> Option<DividendPolicy> {
    a.bot.as_ref().and_then(|bot| bot.dividend_policy())
}

impl Diagnostics {
    // Read just-filled taker orders before delivery of the next observation.
    // No private information goes into a trading decision or the public tape.
    fn record(&mut self, a: &Account, tick: Tick, age: Tick, stock: usize, before: Tick) {
        for fill in a
            .inbox
            .fills
            .iter()
            .filter(|f| f.tick == tick && !f.maker && f.stock == stock && f.side == Side::Sell)
        {
            let p = policy(a);
            let cid = a
                .inbox
                .acks
                .iter()
                .find(|ack| ack.order_id == fill.order_id)
                .map_or(0, |ack| ack.cid);
            self.sells.push(Sale {
                age,
                slot: a.idx,
                qty: fill.qty,
                cid,
                style: p.map_or(a.strategy.as_str(), |p| p.style).to_owned(),
                state: p.and_then(|p| p.tenure).map(|t| t.state),
                defensive: p.is_some_and(|p| p.defensive_ticks > before),
                remaining: a.shares[stock],
            });
        }
    }
}

/// The supplementary desk cannot read the other desks' positions, private
/// dividends, forecasts, maker identities, hidden depth or future prices.
pub struct View {
    pub last: Price,
    pub bids: Vec<Level>,
    pub asks: Vec<Level>,
    pub shares: Qty,
    pub cash: Money,
    pub resting: bool,
    pub session_end: bool,
}

struct State {
    accounts: Vec<Account>,
    mail: Vec<Vec<Mail>>,
    books: Vec<(StockMarket, usize)>,
    treasury: Money,
    burned: Vec<Qty>,
    batches: Vec<[Money; 3]>,
    samples: usize,
    order_id: OrderId,
}

fn fork_account(a: &Account) -> Result<Account> {
    ensure!(a.holder.is_none() && a.social.is_none() && a.private.is_some());
    ensure!(a.disabled.is_none() && a.stats.bot_errors == 0);
    let bot = a
        .bot
        .as_ref()
        .and_then(|bot| bot.dividend_fork())
        .with_context(|| format!("{} does not support a branch", a.name))?;
    Ok(Account {
        idx: a.idx,
        name: a.name.clone(),
        owner: a.owner.clone(),
        strategy: a.strategy.clone(),
        cash: a.cash,
        shares: a.shares.clone(),
        reserved_sell: a.reserved_sell.clone(),
        reserved_buy: a.reserved_buy,
        orders: a.orders.clone(),
        equity_sum: a.equity_sum,
        loan_sum: a.loan_sum,
        samples: a.samples,
        loan_samples: a.loan_samples,
        credit_notional: a.credit_notional,
        idle_fee_carry: a.idle_fee_carry,
        share_frac: a.share_frac.clone(),
        inbox: a.inbox.clone(),
        tape_seen: a.tape_seen.clone(),
        delivery_cursor: a.delivery_cursor,
        season_cursor: a.season_cursor,
        hint_cursor: a.hint_cursor,
        skipped_since: a.skipped_since,
        consecutive_errors: a.consecutive_errors,
        decision_pace: a.decision_pace.clone(),
        social: None,
        stats: a.stats.clone(),
        liquidation_events: a.liquidation_events.clone(),
        bot: Some(bot),
        disabled: a.disabled.clone(),
        holder: None,
        private: a.private.clone(),
        initial_cash: a.initial_cash,
        initial_shares: a.initial_shares.clone(),
    })
}

impl State {
    fn save(m: &Shared<'_>) -> Result<Self> {
        Ok(Self {
            accounts: m
                .accounts
                .iter()
                .map(|a| fork_account(&a.lock()))
                .collect::<Result<_>>()?,
            mail: m.mailboxes.iter().map(|a| a.lock().clone()).collect(),
            books: m
                .markets
                .iter()
                .map(|b| {
                    let b = b.read();
                    (b.fork_book(), b.tape.len())
                })
                .collect(),
            treasury: m.treasury.load(Ordering::Relaxed),
            burned: m.burned.iter().map(|n| n.load(Ordering::Relaxed)).collect(),
            batches: m.dividends.as_ref().unwrap().batch_balances(),
            samples: m.book_samples.lock().len(),
            order_id: m.next_order_id.load(Ordering::Relaxed),
        })
    }

    fn rewind(&self, m: &mut Shared<'_>) -> Result<()> {
        ensure!(m.accounts.len() == self.accounts.len());
        for (i, a) in self.accounts.iter().enumerate() {
            *m.accounts[i].get_mut() = fork_account(a)?;
            m.mailboxes[i].get_mut().clone_from(&self.mail[i]);
        }
        for (i, (book, len)) in self.books.iter().enumerate() {
            let b = m.markets[i].get_mut();
            ensure!(b.tape.len() >= *len);
            let mut tape = std::mem::take(&mut b.tape);
            tape.truncate(*len);
            *b = book.fork_book();
            b.tape = tape;
            *m.marks[i].get_mut() = book.mark;
            *m.mark_ticks[i].get_mut() = book.mark_tick();
            *m.burned[i].get_mut() = self.burned[i];
        }
        *m.treasury.get_mut() = self.treasury;
        *m.next_order_id.get_mut() = self.order_id;
        m.book_samples.get_mut().truncate(self.samples);
        // The exogenous dividend frames support rewinding. Their per-slot
        // entitlement cursors rebuild on backwards reads. The cash batches
        // are endogenous and must be restored.
        m.dividends.as_mut().unwrap().restore_batches(&self.batches);
        Ok(())
    }
}

impl<'s, 'cfg> Replay<'s, 'cfg> {
    pub fn new(m: &'s mut Shared<'cfg>) -> Result<Self> {
        ensure!(m.cfg.schedule.threads == 1 && m.markets.len() == 5);
        ensure!(m
            .dividends
            .as_ref()
            .and_then(|d| d.daily.as_ref())
            .is_some());
        ensure!(m.observer.is_none() && m.social_groups.is_empty());
        ensure!(m.accounts.iter().all(|a| a.lock().samples == 0));
        let obs = m.empty_observation();
        Ok(Self {
            market: m,
            next: 0,
            obs,
        })
    }

    fn regular_tick(
        &mut self,
        t: Tick,
        n: usize,
        stock: usize,
        age: Tick,
        restrictions: (Option<&BuyPause>, Option<&OrderPause>),
        mut trace: Option<&mut Diagnostics>,
    ) {
        // The lower median of completed ticks advances after floor(n/2)+1.
        // A supplementary seat never changes this reference for incumbents.
        for i in 0..n {
            let reference = t + Tick::from(i > n / 2);
            let (pause, mute) = restrictions;
            let (info, issued) = if trace.is_some() {
                let a = self.market.accounts[i].lock();
                (
                    policy(&a),
                    crate::dividend_lab::issued(&a).map_or(0, |q| q[stock]),
                )
            } else {
                (None, 0)
            };
            let blocked = if let Some(p) = pause.filter(|p| p.accounts.contains(&i)) {
                Some(OrderBlock::Desk(stock, p.side.unwrap_or(Side::Buy)))
            } else {
                mute.map(|p| p.for_turn(i, age, stock, self.market))
            };
            self.market
                .step_with_observation(i, t, reference, &mut self.obs, blocked);
            if let Some(log) = &mut trace {
                let a = self.market.accounts[i].lock();
                log.record(&a, t, age, stock, info.map_or(0, |p| p.defensive_ticks));
                if let Some(book) = &mut log.book {
                    if let Some(prev) = info
                        .and_then(|p| p.tenure)
                        .filter(|tenure| tenure.state == "vacant")
                    {
                        if let Some(next) = policy(&a) {
                            if let Some(tenure) =
                                next.tenure.filter(|x| x.generation != prev.generation)
                            {
                                let total = crate::dividend_lab::issued(&a).map_or(0, |q| q[stock]);
                                book.entries.push((
                                    age,
                                    i,
                                    next.style,
                                    tenure.generation,
                                    total - issued,
                                ));
                            }
                        }
                    }
                    drop(a);
                    book.record(self.market, stock, age, i as i64);
                }
            }
        }
    }

    pub fn through(&mut self, t: Tick) -> Result<()> {
        ensure!(self.next <= t + 1 && t < self.market.cfg.ticks);
        for tick in self.next..=t {
            self.regular_tick(tick, self.market.n_accounts(), 0, 0, (None, None), None);
            let interval = self.market.cfg.schedule.check_interval;
            if interval > 0 && (tick + 1).is_multiple_of(interval) {
                self.market.audit()?;
            }
        }
        self.next = t + 1;
        self.market.audit()
    }

    pub fn market(&self) -> &Shared<'cfg> {
        self.market
    }

    pub fn trials<P>(
        &mut self,
        spec: &Trial,
        plans: &mut [Fork<P>],
        reset_participants: impl Fn(),
        mut decide: impl FnMut(&mut P, Tick, &View) -> Option<Action>,
        mut report: impl FnMut(&Fork<P>, &Shared<'cfg>, &Diagnostics) -> Result<()>,
    ) -> Result<()> {
        let Trial {
            stock,
            cash,
            length,
            clip,
            seller_ticks,
            trace_book,
        } = *spec;
        let m = &mut *self.market;
        let daily = m
            .dividends
            .as_ref()
            .unwrap()
            .daily
            .as_ref()
            .unwrap()
            .clone();
        let period = daily.period();
        ensure!(self.next > 0 && length > 0 && length <= m.cfg.ticks - self.next);
        ensure!(stock < m.markets.len() && clip > 0 && cash >= 0);
        let saved = State::save(m)?;
        let n = m.n_accounts();
        let mut desk_shares = vec![0; m.markets.len()];
        for fork in plans {
            let desks = &mut fork.desks;
            let pause = fork.pause.as_ref();
            if let Some(p) = pause {
                ensure!(
                    !p.clear || p.side != Some(Side::Sell),
                    "cannot clear bids in a sell pause"
                );
                ensure!(!p.accounts.is_empty() && p.accounts.end <= n);
                ensure!(p.start > 0 && p.start <= p.end && p.end <= length);
            }
            if let Some(p) = &fork.mute {
                ensure!(
                    !p.styles.is_empty()
                        && p.start > 0
                        && p.start <= p.end
                        && p.end <= seller_ticks
                );
                if let Some(follow) = &p.follow {
                    follow.validate(p.end, seller_ticks, n)?;
                }
            }
            let mut log = Diagnostics::default();
            ensure!((1..=2).contains(&desks.len()));
            let shares = fork.shares;
            ensure!((0..=crate::config::MAX_SHARES).contains(&shares));
            desk_shares[stock] = shares;
            // Extra seats have their own inventory, cash, mailboxes and
            // clip limits. The incumbents' roles and public rules stay fixed.
            let m = &mut *self.market;
            for j in 0..desks.len() {
                m.initial_cash += cash;
                m.initial_shares[stock] += shares;
                m.accounts.push(Mutex::new(Account::new(
                    n + j,
                    format!("trial-{j}"),
                    format!("trial-{j}"),
                    "trial".into(),
                    cash,
                    desk_shares.clone(),
                )));
                m.mailboxes.push(Mutex::new(Vec::new()));
            }
            if trace_book {
                ensure!(seller_ticks > 0 && seller_ticks <= length && desks.len() == 1);
                let mut book = BookTrace {
                    opening: BookTrace::positions(m, stock),
                    ..Default::default()
                };
                book.record(m, stock, 0, -1);
                log.book = Some(book);
            }
            let open = daily.start_trial();
            let mut age = 0;
            for tick in self.next..self.market.cfg.ticks {
                let trading = tick % period < open;
                age += Tick::from(trading);
                let active = pause.filter(|p| trading && (p.start..=p.end).contains(&age));
                if let Some(p) = active.filter(|p| p.clear && age == p.start) {
                    // Remove old bids before even the first regular account acts.
                    log.cleared = p.clear_bids(self.market, stock);
                    if let Some(book) = log.book.as_mut().filter(|_| age <= seller_ticks) {
                        book.record(self.market, stock, age, -1);
                    }
                }
                let trace = (trading && age <= seller_ticks).then_some(&mut log);
                let mute = fork.mute.as_ref().filter(|p| trading && p.active(age));
                self.regular_tick(tick, n, stock, age, (active, mute), trace);
                if !trading {
                    continue;
                }
                let m = &*self.market;
                for (j, plan) in desks.iter_mut().enumerate() {
                    let mut a = m.accounts[n + j].lock();
                    m.drain_mailbox(&mut a);
                    let view = {
                        let b = m.markets[stock].read();
                        View {
                            last: b.last,
                            bids: b.depth(Side::Buy, m.rules.book_depth),
                            asks: b.depth(Side::Sell, m.rules.book_depth),
                            cash: a.cash,
                            shares: a.shares[stock],
                            resting: a.live_orders() != 0,
                            session_end: tick % period + 1 == open,
                        }
                    };
                    if let Some(order) = decide(plan, age, &view) {
                        match &order {
                            Action::Limit { stock: s, qty, .. } => {
                                ensure!(*s == stock && (1..=clip).contains(qty) && !view.resting)
                            }
                            Action::CancelAll { stock: Some(s) } => {
                                ensure!(*s == stock && view.resting)
                            }
                            _ => bail!("trial: only one limit order or cancellation"),
                        }
                        m.apply_actions(&mut a, tick, vec![order]);
                        ensure!(
                            a.stats.rejects == 0,
                            "trial rejected: {:?}",
                            a.inbox.rejects
                        );
                    }
                }
                if let Some(book) = log.book.as_mut().filter(|_| age <= seller_ticks) {
                    book.record(m, stock, age, n as i64);
                    if age == seller_ticks {
                        book.closing = BookTrace::positions(m, stock);
                    }
                }
                if age.is_multiple_of(40) || age == length {
                    m.audit()?;
                }
                if age == length {
                    break;
                }
            }
            ensure!(age == length, "open session extends beyond the calendar");
            let m = &mut *self.market;
            ensure!(m.accounts.iter().all(|a| a.lock().stats.bot_errors == 0));
            for j in n..m.n_accounts() {
                ensure!(
                    m.accounts[j].lock().live_orders() == 0 && m.mailboxes[j].lock().is_empty()
                );
            }
            report(fork, m, &log)?;
            m.accounts.truncate(n);
            m.mailboxes.truncate(n);
            m.initial_cash -= cash * fork.desks.len() as i64;
            m.initial_shares[stock] -= shares * fork.desks.len() as i64;
            daily.end_trial();
            reset_participants();
            saved.rewind(m)?;
            m.audit()?;
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn restrictions_use_the_strategy_that_produced_the_orders() {
        struct Seat(&'static str);
        impl Bot for Seat {
            fn on_tick(&mut self, _: &Observation) -> Vec<Action> {
                vec![]
            }
            fn dividend_policy(&self) -> Option<DividendPolicy> {
                Some(DividendPolicy {
                    style: self.0,
                    ..Default::default()
                })
            }
        }
        let rule = OrderPause {
            styles: vec!["rotation".to_owned()],
            side: Side::Buy,
            start: 1,
            end: 9,
            follow: None,
        };
        let mut seat = Seat("carry");
        let turn = || OrderBlock::Cohort {
            stock: 0,
            styles: &rule.styles,
            slot: 1,
            follow: None,
            rule: LimitRule::Omit(rule.side),
        };
        assert!(turn().resolve(&seat).is_none());
        let block = turn();
        seat.0 = "rotation";
        assert_eq!(block.resolve(&seat), Some((0, LimitRule::Omit(Side::Buy))));
        let block = turn();
        seat.0 = "discount";
        assert!(block.resolve(&seat).is_none());
        assert_eq!(
            OrderBlock::Desk(1, Side::Buy).resolve(&seat),
            Some((1, LimitRule::Omit(Side::Buy)))
        );
        assert_eq!(
            OrderBlock::Desk(1, Side::Sell).resolve(&seat),
            Some((1, LimitRule::Omit(Side::Sell)))
        );
    }

    #[test]
    fn follow_filters_exact_incumbents_and_preserves_the_gap() {
        let mut later = FollowPause {
            start: 12,
            end: 15,
            members: vec![(1, 2), (9, 0)],
            except: false,
            mode: None,
        };
        later.validate(9, 15, 10).unwrap();
        assert!(later.validate(12, 15, 10).is_err());
        assert!(later.validate(9, 14, 10).is_err());
        assert!(later.validate(9, 15, 9).is_err());
        assert!(later.blocks(1, 2));
        assert!(!later.blocks(1, 3));
        later.except = true;
        assert!(!later.blocks(1, 2));
        assert!(later.blocks(1, 3));
        let rule = OrderPause {
            styles: vec!["rotation".to_owned()],
            side: Side::Buy,
            start: 4,
            end: 9,
            follow: Some(later),
        };
        for t in 0..=16 {
            assert_eq!(
                rule.active(t),
                (4..=9).contains(&t) || (12..=15).contains(&t)
            );
        }
    }

    #[test]
    fn pause_filters_only_new_orders_on_the_selected_side_and_stock() {
        let keep = vec![
            Action::Cancel { order_id: 3 },
            Action::ioc(0, Side::Sell, 125, 7),
            Action::market(0, Side::Sell, 3),
            Action::limit(1, Side::Buy, 100, 8),
            Action::CancelAll { stock: None },
        ];
        let mut all = keep.clone();
        all.insert(1, Action::limit(0, Side::Buy, 98, 10));
        all.push(Action::market(0, Side::Buy, 2));
        all.push(Action::ioc(0, Side::Buy, 101, 1));
        assert_eq!(filter_orders(all.clone(), None), all);
        assert_eq!(
            filter_orders(all, Some((0, LimitRule::Omit(Side::Buy)))),
            keep
        );
        assert_eq!(
            filter_orders(keep.clone(), Some((0, LimitRule::Omit(Side::Sell)))),
            vec![keep[0].clone(), keep[3].clone(), keep[4].clone()]
        );
    }

    #[test]
    fn a_passive_bid_can_improve_the_price_without_lifting_the_ask() {
        let orders = vec![
            Action::limit(0, Side::Buy, 105, 7),
            Action::limit(0, Side::Buy, 95, 8),
            Action::limit(0, Side::Sell, 109, 4),
            Action::limit(1, Side::Buy, 120, 9),
            Action::Cancel { order_id: 3 },
            Action::market(0, Side::Buy, 4),
        ];
        for (mode, expected) in [(FollowMode::JoinBid, 100), (FollowMode::PassiveBuy, 102)] {
            let rule = mode.rule(Some(100), Some(103));
            let got = filter_orders(orders.clone(), Some((0, rule)));
            assert_eq!(got[0], Action::limit(0, Side::Buy, expected, 7));
            assert_eq!(got[1..], orders[1..5]);
        }
        assert_eq!(FollowMode::JoinBid.rule(None, None), LimitRule::CapBid(0));
        assert_eq!(
            FollowMode::PassiveBuy.rule(None, None),
            LimitRule::CapBid(Price::MAX)
        );
        assert_eq!(
            FollowMode::NoSell.rule(None, None),
            LimitRule::Omit(Side::Sell)
        );
    }

    #[test]
    fn clearing_respects_pending_fills_and_leaves_other_orders_alone() {
        let path = concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../../scenarios/baseline-v6.toml"
        );
        let mut cfg = Config::load(std::path::Path::new(path)).unwrap();
        cfg.bots.truncate(1);
        cfg.bots[0].count = 2;
        cfg.bots[0].count_max = None;
        cfg.bots[0].cash = 1_000_000;
        cfg.bots[0].shares_each = 100;
        struct Idle;
        impl Bot for Idle {
            fn on_tick(&mut self, _: &Observation) -> Vec<Action> {
                vec![]
            }
        }
        let m = Shared::new(&cfg, 1, &|_, _| Some(Box::new(Idle))).unwrap();
        let place = |i: usize, order| m.place(&mut m.accounts[i].lock(), 0, order, false);
        place(0, Action::limit(0, Side::Buy, 99, 7));
        place(0, Action::limit(0, Side::Sell, 104, 8));
        place(0, Action::limit(1, Side::Buy, 96, 1));
        let mut book = BookTrace::default();
        book.record(&m, 0, 0, -1);
        assert_eq!(book.changes, [[0, -1, 99, 7], [0, -1, -104, 8]]);
        place(1, Action::ioc(0, Side::Sell, 99, 3));
        place(1, Action::limit(0, Side::Buy, 98, 2));
        book.record(&m, 0, 1, 1);
        assert_eq!(&book.changes[2..], [[1, 1, 98, 2], [1, 1, 99, -3]]);
        assert_eq!(BookTrace::positions(&m, 0), [103, 97]);
        assert!(!m.mailboxes[0].lock().is_empty());
        let pause = BuyPause {
            side: None,
            accounts: 0..1,
            start: 1,
            end: 5,
            clear: true,
        };
        assert_eq!(pause.clear_bids(&m, 0), 4);
        book.record(&m, 0, 2, -1);
        assert_eq!(&book.changes[4..], [[2, -1, 99, -4]]);
        assert_eq!(BookTrace::positions(&m, 0), [103, 97]);
        assert_eq!(m.accounts[0].lock().shares[0], 103);
        assert_eq!(m.accounts[0].lock().live_orders(), 2);
        assert_eq!(m.accounts[1].lock().live_orders(), 1);
        assert_eq!(m.markets[0].read().depth(Side::Buy, 1)[0].price, 98);
        m.audit().unwrap();
    }

    #[test]
    fn single_worker_reference_matches_regular_scheduler() {
        for n in [1, 2, 3, 20, 807] {
            let mut progress = TickProgress::new(10, n);
            for tick in 0..10 {
                for i in 0..n {
                    assert_eq!(progress.reference, tick + Tick::from(i > n / 2));
                    progress.complete(tick);
                }
            }
        }
    }
}
