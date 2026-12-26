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

    fn regular_tick(&mut self, t: Tick, n: usize) {
        // The lower median of completed ticks advances after floor(n/2)+1.
        // A supplementary seat never changes this reference for incumbents.
        for i in 0..n {
            let reference = t + Tick::from(i > n / 2);
            self.market
                .step_with_observation(i, t, reference, &mut self.obs);
        }
    }

    pub fn through(&mut self, t: Tick) -> Result<()> {
        ensure!(self.next <= t + 1 && t < self.market.cfg.ticks);
        for tick in self.next..=t {
            self.regular_tick(tick, self.market.n_accounts());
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
        plans: &mut [(Qty, Vec<P>)],
        reset_participants: impl Fn(),
        mut decide: impl FnMut(&mut P, Tick, &View) -> Option<Action>,
        mut report: impl FnMut(&[P], &Shared<'cfg>) -> Result<()>,
    ) -> Result<()> {
        let Trial {
            stock,
            cash,
            length,
            clip,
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
        for (shares, desks) in plans {
            ensure!((1..=2).contains(&desks.len()));
            let shares = *shares;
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
            let open = daily.start_trial();
            let mut age = 0;
            for tick in self.next..self.market.cfg.ticks {
                self.regular_tick(tick, n);
                if tick % period >= open {
                    continue;
                }
                age += 1;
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
            report(desks, m)?;
            m.accounts.truncate(n);
            m.mailboxes.truncate(n);
            m.initial_cash -= cash * desks.len() as i64;
            m.initial_shares[stock] -= shares * desks.len() as i64;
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
