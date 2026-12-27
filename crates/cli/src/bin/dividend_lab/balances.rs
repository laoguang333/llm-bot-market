//! Optional samples of post-step account balances, binned by personal
//! time. A sample is not a synchronised clearing snapshot. It can still
//! exclude queued maker receipts, so final reconciliation uses accounts.jsonl.
use anyhow::Result;
use bot_api::{Action, ComboRule, Money, Observation, Price, Qty, Tick};
use bots::dividend_lab::styles::ClassicReason;
use market::{account::Account, engine::MatchObserver};
use serde::Serialize;
use std::{
    collections::BTreeMap,
    io::{BufWriter, Write},
    sync::Mutex,
};

#[derive(Default, Serialize)]
struct Row {
    tick: Tick,
    group: &'static str,
    count: usize,
    trading: usize,
    unwind: usize,
    vacant: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    holding: Option<usize>,
    cash: Money,
    available: Money,
    fully_reserved: usize,
    equity: Money,
    received: Money,
    combos: Money,
    fees: Money,
    #[serde(skip_serializing_if = "Option::is_none")]
    deposited: Option<Money>,
    #[serde(skip_serializing_if = "Option::is_none")]
    withdrawn: Option<Money>,
    #[serde(skip_serializing_if = "Option::is_none")]
    rebates: Option<Money>,
    shares: [Qty; 5],
    sets: Vec<Qty>,
}

/// One real sell IOC, including unfilled attempts. Only built in audit mode.
#[derive(Serialize)]
struct Sale {
    tick: Tick,
    account: usize,
    generation: u32,
    stock: usize,
    limit: Price,
    offered: Qty,
    filled: Qty,
    turnover_cents: i128,
    fees: Money,
}

/// A tagged daily-strategy order and only the taker fills it received.
#[derive(Serialize)]
struct ClassicOrder {
    tick: Tick,
    account: usize,
    generation: u32,
    group: &'static str,
    reason: ClassicReason,
    stock: usize,
    last: Price,
    limit: Price,
    submitted: Qty,
    filled: Qty,
    notional: Money,
    fees: Money,
}

// A diagnostic build can examine rejections without paying for a full
// settlement audit. Normal builds have no fields or branches for this trace.
#[cfg(feature = "dividend-reject-audit")]
#[derive(Serialize)]
struct RejectedStep {
    tick: Tick,
    account: usize,
    group: Option<&'static str>,
    cash: Money,
    reserved: Money,
    power: Money,
    previous: Vec<bot_api::OpenOrder>,
    submitted: Vec<Action>,
    rejected: Vec<bot_api::Reject>,
    cash_after: Money,
    reserved_after: Money,
}

#[derive(Default)]
pub struct Samples<'a> {
    pub next: Option<&'a dyn MatchObserver>,
    pub flows: Option<&'a market::dividend_lab::RoleFlows>,
    pub defense: Option<super::defense::Study>,
    pub pairs: &'a [ComboRule],
    pub ticks: Tick,
    pub audit: bool,
    pub collect_balances: bool,
    pub audit_log: bool,
    pub shifts: std::sync::OnceLock<(Tick, Vec<bots::dividend_lab::activity::Shift>)>,
    #[cfg(feature = "dividend-profit-audit")]
    pub profits: Option<super::profit::Study>,
    bins: Mutex<BTreeMap<(Tick, &'static str), Row>>,
    sales: Mutex<Vec<Sale>>,
    pub classic_audit: bool,
    classic_orders: Mutex<Vec<ClassicOrder>>,
    #[cfg(feature = "dividend-reject-audit")]
    rejected: Mutex<Vec<RejectedStep>>,
}

impl<'a> Samples<'a> {
    pub fn new(
        ticks: Tick,
        pairs: &'a [ComboRule],
        audit: bool,
        next: Option<&'a dyn MatchObserver>,
    ) -> Self {
        Self {
            ticks,
            pairs,
            audit,
            collect_balances: true,
            audit_log: true,
            next,
            ..Self::default()
        }
    }

    pub fn save(&self, files: market::dividend_lab::Reports<'_>) -> Result<()> {
        files.json(
            "balances.json",
            &self.bins.lock().unwrap().values().collect::<Vec<_>>(),
        )?;
        let dir = files.dir;
        #[cfg(feature = "dividend-profit-audit")]
        if let Some(study) = &self.profits {
            study.save(dir)?;
        }
        if let Some(study) = &self.defense {
            study.save(dir, self.ticks)?;
        }
        #[cfg(feature = "dividend-reject-audit")]
        if self.audit_log {
            let mut rows = self.rejected.lock().unwrap();
            rows.sort_unstable_by_key(|r| (r.tick, r.account));
            let mut file = BufWriter::new(std::fs::File::create(dir.join("rejections.json"))?);
            serde_json::to_writer(&mut file, &*rows)?;
            file.flush()?;
        }
        if self.audit_log && self.classic_audit {
            let mut orders = self.classic_orders.lock().unwrap();
            orders.sort_unstable_by_key(|r| (r.tick, r.account));
            let mut file = BufWriter::new(std::fs::File::create(dir.join("classic_orders.json"))?);
            serde_json::to_writer(&mut file, &*orders)?;
            file.flush()?;
        }
        if self.audit_log && self.audit {
            let mut rows = self.sales.lock().unwrap();
            rows.sort_unstable_by_key(|r| (r.tick, r.account));
            let mut file = BufWriter::new(std::fs::File::create(dir.join("unwind.json"))?);
            serde_json::to_writer(&mut file, &*rows)?;
            file.flush()?;
        }
        Ok(())
    }

    fn audit_classic(
        &self,
        a: &Account,
        o: &Observation,
        actions: &[Action],
        p: bot_api::DividendPolicy,
    ) {
        for act in actions {
            let Action::Limit {
                stock,
                price,
                side,
                qty,
                tif,
                cid,
            } = *act
            else {
                continue;
            };
            let Some(reason) = ClassicReason::from_tag(cid) else {
                continue;
            };
            assert!(p.trading_only && tif == bot_api::Tif::Ioc);
            let buy = side == bot_api::Side::Buy;
            assert_eq!(
                buy,
                matches!(
                    reason,
                    ClassicReason::Enter
                        | ClassicReason::Add
                        | ClassicReason::RotateIn
                        | ClassicReason::ReverseIn
                )
            );
            let book = &o.books[stock];
            assert_eq!(
                Some(price),
                if buy {
                    book.best_ask()
                } else {
                    book.best_bid()
                }
            );
            let mut row = ClassicOrder {
                tick: o.tick,
                account: a.idx,
                generation: p.tenure.map_or(0, |t| t.generation),
                group: p.style,
                reason,
                stock,
                last: book.last,
                limit: price,
                submitted: qty,
                filled: 0,
                notional: 0,
                fees: 0,
            };
            for f in &a.inbox.fills {
                assert!(!f.maker && f.stock == stock && f.side == side && f.tick == o.tick);
                assert!(a
                    .inbox
                    .acks
                    .iter()
                    .any(|ack| ack.order_id == f.order_id && ack.cid == cid));
                row.filled += f.qty;
                row.notional += f.price * f.qty;
                row.fees += f.fee;
            }
            assert!(row.filled <= qty);
            let sign = if buy { 1 } else { -1 };
            assert_eq!(a.shares[stock] - o.account.shares[stock], sign * row.filled);
            assert_eq!(a.cash - o.account.cash, -sign * row.notional - row.fees);
            if self.audit_log {
                self.classic_orders.lock().unwrap().push(row);
            }
        }
    }

    fn audit_sale(
        &self,
        a: &Account,
        obs: Option<&Observation>,
        actions: &[Action],
        generation: u32,
    ) {
        let (stock, limit, offered) = match actions {
            [] | [Action::CancelAll { .. }] => return,
            [Action::Limit {
                stock,
                side: bot_api::Side::Sell,
                price,
                qty,
                tif: bot_api::Tif::Ioc,
                ..
            }] => (*stock, *price, *qty),
            _ => panic!("invalid unwind action"),
        };
        let o = obs.expect("a sale needs a decision");
        let mut sale = Sale {
            tick: o.tick,
            account: a.idx,
            generation,
            stock,
            limit,
            offered,
            filled: 0,
            turnover_cents: 0,
            fees: 0,
        };
        // Observation consumed all earlier receipts. These are the actual
        // partial fills returned by the single order issued on this step.
        for f in &a.inbox.fills {
            assert!(!f.maker && f.side == bot_api::Side::Sell);
            assert!(f.stock == stock && f.tick == o.tick && f.price >= limit);
            sale.filled += f.qty;
            sale.turnover_cents += i128::from(f.price) * i128::from(f.qty);
            sale.fees += f.fee;
        }
        assert!(sale.filled <= offered);
        assert_eq!(o.account.shares[stock] - a.shares[stock], sale.filled);
        assert_eq!(
            i128::from(a.cash) - i128::from(o.account.cash),
            sale.turnover_cents - i128::from(sale.fees)
        );
        if self.audit_log {
            self.sales.lock().unwrap().push(sale);
        }
    }
}

impl MatchObserver for Samples<'_> {
    fn step(
        &self,
        a: &Account,
        t: Tick,
        obs: Option<&Observation>,
        actions: &[Action],
        gross: Money,
    ) {
        if self.audit {
            if let Some((period, shifts)) = self.shifts.get() {
                let shift = &shifts[a.idx];
                assert_eq!(shift.account, a.idx);
                if !(shift.start..shift.end).contains(&(t % period)) {
                    assert!(obs.is_none() && actions.is_empty(), "off-shift action");
                }
            }
        }
        if let Some(next) = self.next {
            next.step(a, t, obs, actions, gross);
        }
        #[cfg(feature = "dividend-profit-audit")]
        if let (Some(study), Some(o)) = (&self.profits, obs) {
            study.step(a, o, actions);
        }
        if let (Some(r), Some(o)) = (self.flows, obs) {
            r.observe(a, o, !actions.is_empty());
        }
        #[cfg(feature = "dividend-reject-audit")]
        if let Some(o) = obs.filter(|_| self.audit_log && !a.inbox.rejects.is_empty()) {
            // observation() drains earlier rejections before apply_actions().
            self.rejected.lock().unwrap().push(RejectedStep {
                tick: t,
                account: a.idx,
                group: a
                    .bot
                    .as_ref()
                    .and_then(|b| b.dividend_policy())
                    .map(|p| p.style),
                cash: o.account.cash,
                reserved: o.account.reserved_buy,
                power: o.account.buying_power,
                previous: o.open_orders.clone(),
                submitted: actions.to_vec(),
                rejected: a.inbox.rejects.clone(),
                cash_after: a.cash,
                reserved_after: a.reserved_buy,
            });
        }
        let sample = self.collect_balances && ((t + 1).is_multiple_of(50) || t + 1 == self.ticks);
        if !sample && !self.audit {
            return;
        }
        let Some(policy) = a.bot.as_ref().and_then(|b| b.dividend_policy()) else {
            return;
        };
        let phase = policy.tenure.map_or("trading", |r| r.state);
        if self.audit {
            if self.classic_audit && !actions.is_empty() {
                self.audit_classic(
                    a,
                    obs.expect("classic order without decision"),
                    actions,
                    policy,
                );
            }
            if let Some(study) = &self.defense {
                study.step(a, t, obs, policy);
            }
            match phase {
                "holding" => assert!(
                    matches!(actions, [] | [Action::CancelAll { stock: None }])
                        && a.orders.is_empty()
                ),
                "vacant" => assert!(actions.is_empty() && a.orders.is_empty()),
                "unwind" => self.audit_sale(a, obs, actions, policy.tenure.unwrap().generation),
                _ => (),
            }
        }
        if !sample {
            return;
        }
        let mut bins = self.bins.lock().unwrap();
        let r = bins.entry((t, policy.style)).or_insert_with(|| Row {
            tick: t,
            group: policy.style,
            sets: vec![0; self.pairs.len()],
            ..Row::default()
        });
        r.count += 1;
        match phase {
            "trading" => r.trading += 1,
            "holding" => *r.holding.get_or_insert(0) += 1,
            "unwind" => r.unwind += 1,
            "vacant" => r.vacant += 1,
            _ => unreachable!(),
        }
        r.cash += a.cash;
        r.available += (a.cash - a.reserved_buy).max(0);
        r.fully_reserved += usize::from(a.cash <= a.reserved_buy);
        r.equity += a.cash + gross;
        r.received += a.stats.dividends;
        r.combos += a.stats.combo_dividends;
        r.fees += a.stats.trade_fees;
        if let Some(f) = market::dividend_lab::statement(a) {
            *r.deposited.get_or_insert(0) += f.deposited;
            *r.withdrawn.get_or_insert(0) += f.withdrawn;
            *r.rebates.get_or_insert(0) += f.rebates;
        }
        for (sum, &q) in r.shares.iter_mut().zip(&a.shares) {
            *sum += q;
        }
        if !policy.trading_only {
            let mask = market::dividend_lab::private_mask(a);
            for (sets, pair) in r.sets.iter_mut().zip(self.pairs) {
                if let Some(active) = mask {
                    let both = (1 << pair.a) | (1 << pair.b);
                    if active & both != both {
                        continue;
                    }
                }
                *sets += pair.sets(&a.shares);
            }
        }
    }

    fn finish(&self, a: &Account) {
        #[cfg(feature = "dividend-profit-audit")]
        if let Some(study) = &self.profits {
            study.finish(a);
        }
        if let Some(r) = self.flows {
            r.finish(a);
        }
        if let Some(next) = self.next {
            next.finish(a);
        }
    }
}
