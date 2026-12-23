//! Optional samples of post-step account balances, binned by personal
//! time. A sample is not a synchronised clearing snapshot. It can still
//! exclude queued maker receipts, so final reconciliation uses accounts.jsonl.
use anyhow::Result;
use bot_api::{Action, ComboRule, Money, Observation, Qty, Tick};
use market::{account::Account, engine::MatchObserver};
use serde::Serialize;
use std::{
    collections::BTreeMap,
    io::{BufWriter, Write},
    path::Path,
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
    cash: Money,
    available: Money,
    fully_reserved: usize,
    equity: Money,
    received: Money,
    combos: Money,
    fees: Money,
    shares: [Qty; 5],
    sets: Vec<Qty>,
}

#[derive(Default)]
pub struct Samples<'a> {
    pub next: Option<&'a dyn MatchObserver>,
    pub pairs: &'a [ComboRule],
    pub ticks: Tick,
    pub audit: bool,
    bins: Mutex<BTreeMap<(Tick, &'static str), Row>>,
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
            next,
            ..Self::default()
        }
    }

    pub fn save(&self, dir: &Path) -> Result<()> {
        let mut writer = BufWriter::new(std::fs::File::create(dir.join("balances.json"))?);
        serde_json::to_writer(
            &mut writer,
            &self.bins.lock().unwrap().values().collect::<Vec<_>>(),
        )?;
        writer.flush()?;
        Ok(())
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
        if let Some(next) = self.next {
            next.step(a, t, obs, actions, gross);
        }
        let sample = (t + 1).is_multiple_of(50) || t + 1 == self.ticks;
        if !sample && !self.audit {
            return;
        }
        let Some(policy) = a.bot.as_ref().and_then(|b| b.dividend_policy()) else {
            return;
        };
        let phase = policy.tenure.map_or("trading", |r| r.state);
        if self.audit {
            match phase {
                "vacant" => assert!(actions.is_empty() && a.orders.is_empty()),
                "unwind" => assert!(actions.iter().all(|x| matches!(
                    x,
                    Action::CancelAll { .. }
                        | Action::Limit {
                            side: bot_api::Side::Sell,
                            tif: bot_api::Tif::Ioc,
                            ..
                        }
                ))),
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
        for (sum, &q) in r.shares.iter_mut().zip(&a.shares) {
            *sum += q;
        }
        if !policy.trading_only {
            for (sets, pair) in r.sets.iter_mut().zip(self.pairs) {
                *sets += pair.sets(&a.shares);
            }
        }
    }

    fn finish(&self, a: &Account) {
        if let Some(next) = self.next {
            next.finish(a);
        }
    }
}
