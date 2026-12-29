//! Frozen contest accounting. No signal is sent to participants. Reuse the
//! exchange's settled accounts, receipt stream, closing book and 5-tick bars.
use anyhow::{ensure, Context, Result};
use bot_api::{Action, Fill, Money, Observation, Price, Qty, Side, Tick};
use market::{
    account::Account,
    dividend_lab::{self, Bar, BAR},
    engine::{MatchObserver, Shared},
};
use serde::Serialize;
use serde_json::{json, Value};
use std::{cmp::Reverse, collections::BTreeMap, sync::Mutex};

const SAMPLE: Tick = 50;

#[derive(Default, Serialize)]
struct Group {
    count: usize,
    active: usize,
    start: Money,
    marked: Money,
    pnl: Money,
    passive: Money,
    excess: Money,
    sum_account_return: f64,
    initial_cash: Money,
    cash: Money,
    cash_change: Money,
    opening_shares: [Qty; 5],
    closing_shares: [Qty; 5],
    dividends: Money,
    positive_dividends: Money,
    negative_dividends: Money,
    combo_dividends: Money,
    positive_combos: Money,
    negative_combos: Money,
    passive_dividends: Money,
    fees: Money,
    trades: u64,
    notional: Money,
    volume: Qty,
    taker_volume: Qty,
    taker_notional: Money,
    max_drawdown: f64,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    daily_equity: Vec<Money>,
    #[serde(skip)]
    peak: Money,
    #[serde(skip)]
    receipt_fees: Money,
    #[serde(flatten)]
    exit: Exit,
}

impl Group {
    fn sample(&mut self, value: Money) {
        self.peak = self.peak.max(value);
        self.max_drawdown = self.max_drawdown.max(1.0 - value as f64 / self.peak as f64);
    }

    fn close(&mut self, a: &Account, marks: &[Price], opening: &[Price]) {
        let start = a.initial_cash + value(&a.initial_shares, opening);
        let end = a.equity(marks);
        self.count += 1;
        self.active += usize::from(a.stats.trades > 0);
        self.marked += end;
        self.sum_account_return += (end - start) as f64 / start as f64;
        self.initial_cash += a.initial_cash;
        self.cash += a.cash;
        for s in 0..5 {
            self.opening_shares[s] += a.initial_shares[s];
            self.closing_shares[s] += a.shares[s];
        }
        let (negative, penalty) = dividend_lab::negative_payments(a);
        self.dividends += a.stats.dividends + a.stats.combo_dividends;
        self.positive_dividends += a.stats.dividends - negative;
        self.negative_dividends += negative;
        self.combo_dividends += a.stats.combo_dividends;
        self.positive_combos += a.stats.combo_dividends - penalty;
        self.negative_combos += penalty;
        self.fees += a.stats.trade_fees;
        self.trades += a.stats.trades;
        self.notional += a.stats.volume_notional;
    }
}

fn value(shares: &[Qty], marks: &[Price]) -> Money {
    shares.iter().zip(marks).map(|(q, m)| q * m).sum()
}

#[derive(Default, Serialize)]
struct Exit {
    exit_cost: Money,
    exit_fees: Money,
    exit_volume: Qty,
    exit_uncovered: Qty,
    exit_uncovered_mark: Money,
    exit_uncovered_by_stock: [Qty; 5],
}

impl Exit {
    // One hypothetical market sell per holder, in account order. A maker
    // order split between sellers incurs a separate rounded fee on each fill.
    fn sweep(
        &mut self,
        stock: usize,
        mark: Price,
        sizes: impl Iterator<Item = Qty>,
        mut bids: impl Iterator<Item = (Price, Qty)>,
        fee: impl Fn(Price, Qty) -> Money,
    ) {
        let mut bid = bids.next();
        for mut qty in sizes {
            while qty > 0 {
                let Some((price, left)) = bid else { break };
                let fill = left.min(qty);
                let fees = fee(price, fill);
                self.exit_volume += fill;
                self.exit_cost += (mark - price) * fill + fees;
                self.exit_fees += fees;
                qty -= fill;
                bid = if fill == left {
                    bids.next()
                } else {
                    Some((price, left - fill))
                };
            }
            self.exit_uncovered += qty;
            self.exit_uncovered_mark += qty * mark;
            self.exit_uncovered_by_stock[stock] += qty;
        }
    }
}

fn estimate_exits(shared: &Shared<'_>, group: &[usize], marks: &[Price], rows: &mut [Group]) {
    for (s, market) in shared.markets.iter().enumerate() {
        let book = market.read();
        let mut bids: Vec<_> = book
            .resting_orders()
            .filter(|o| o.side == Side::Buy)
            .collect();
        // Stable sort preserves the book's FIFO order within each price.
        bids.sort_by_key(|o| Reverse(o.price));
        for (id, row) in rows.iter_mut().enumerate() {
            let sizes = shared
                .accounts
                .iter()
                .zip(group)
                .filter(|&(_, &g)| g == id)
                .map(|(a, _)| a.lock().shares[s]);
            let outside = bids
                .iter()
                .filter(|o| group[o.account as usize] != id)
                .map(|o| (o.price, o.qty));
            row.exit.sweep(s, marks[s], sizes, outside, |p, q| {
                shared.rules.fill_fee(p, q)
            });
        }
    }
}

fn stocks(shared: &Shared<'_>, bars: &[Vec<Bar>], period: Tick, closed: Tick) -> Vec<Value> {
    let samples = shared.book_samples.lock();
    bars.iter()
        .enumerate()
        .map(|(s, series)| {
            let close_path: Vec<_> = series
                .chunks((period / BAR) as usize)
                .map(|day| day.iter().rev().find_map(|bar| bar.close))
                .collect();
            // Exclude closed hours and the t=0 empty book. Keep empty trading
            // intervals in the denominator of the two-sided quote rate.
            let mut book_samples = 0;
            let mut two_sided = 0;
            let mut spread = 0;
            let mut thinner = 0;
            for b in samples
                .iter()
                .filter(|b| b.stock == s && b.tick > 0 && b.tick % period < period - closed)
            {
                book_samples += 1;
                if let (Some(bid), Some(ask)) = (b.bid, b.ask) {
                    two_sided += 1;
                    spread += ask - bid;
                    thinner += b.bid_shares.min(b.ask_shares);
                }
            }
            let mean = |v: i64| (two_sided != 0).then(|| v as f64 / f64::from(two_sided));
            json!({"stock":shared.cfg.stocks[s].name,
            "volume":series.iter().map(|b|b.volume).sum::<Qty>(),
            "notional":series.iter().map(|b|b.turnover_cents).sum::<i128>(),
            "book_samples":book_samples,"two_sided":two_sided,
            "mean_spread_cents":mean(spread),"mean_thinner_depth":mean(thinner),
            "close_path":close_path})
        })
        .collect()
}

pub struct Scores<'a> {
    next: Option<&'a dyn MatchObserver>,
    group: Vec<usize>,
    rows: Mutex<Vec<Group>>,
}

impl<'a> Scores<'a> {
    pub fn new(shared: &Shared<'a>, round: usize) -> Self {
        let marks = shared.marks();
        let league = shared
            .cfg
            .dividend_lab
            .as_ref()
            .and_then(|s| s.five.as_ref())
            .and_then(|f| f.league);
        let group: Vec<_> = (0..shared.n_accounts())
            .map(|i| dividend_lab::contest::member(round, league, i).unwrap_or(0))
            .collect();
        let mut rows: Vec<Group> = (0..=round).map(|_| Group::default()).collect();
        for (i, account) in shared.accounts.iter().enumerate() {
            rows[group[i]].start += account.lock().equity(&marks);
        }
        for g in &mut rows {
            g.sample(g.start);
            if league.is_some() {
                g.daily_equity.push(g.start);
            }
        }
        Self {
            next: shared.observer,
            group,
            rows: Mutex::new(rows),
        }
    }

    fn record(&self, i: usize, fills: &[Fill]) {
        if fills.is_empty() {
            return;
        }
        let g = &mut self.rows.lock().unwrap()[self.group[i]];
        for f in fills {
            g.volume += f.qty;
            g.receipt_fees += f.fee;
            if !f.maker {
                g.taker_volume += f.qty;
                g.taker_notional += f.price * f.qty;
            }
        }
    }

    pub fn report(
        &self,
        shared: &Shared<'_>,
        summary: &Value,
        bars: &[Vec<Bar>],
        sessions: Option<(Tick, Tick)>,
    ) -> Result<Value> {
        let (period, closed) = sessions.context("contest requires sessions")?;
        let marks = shared.marks();
        let opening: Vec<_> = shared.cfg.stocks.iter().map(|s| s.initial_price).collect();
        let mut rows = self.rows.lock().unwrap();
        let mut public_income_accounts = 0;
        let mut public_rights_accounts = 0;
        for (i, account) in shared.accounts.iter().enumerate() {
            let a = account.lock();
            let id = self.group[i];
            if id != 0 {
                let negative = dividend_lab::negative_payments(&a);
                public_income_accounts += usize::from(
                    a.stats.dividends != 0 || a.stats.combo_dividends != 0 || negative != (0, 0),
                );
                public_rights_accounts += usize::from(dividend_lab::private_mask(&a).is_some());
            }
            rows[id].close(&a, &marks, &opening);
        }
        // Only D has any contracts. This reuses the engine's signed-remainder
        // passive ledger, including all paired payments and rotations.
        let mut passive_paid = 0;
        let mut hold_marked = 0;
        for group in summary["groups"]
            .as_object()
            .context("missing cohorts")?
            .values()
        {
            passive_paid += group["passive_paid"]
                .as_i64()
                .context("missing passive income")?;
            hold_marked += group["hold_marked"]
                .as_i64()
                .context("missing hold equity")?;
        }
        rows[0].passive_dividends = passive_paid;
        for g in &mut *rows {
            g.pnl = g.marked - g.start;
            g.passive = g.initial_cash + value(&g.opening_shares, &marks) + g.passive_dividends;
            g.excess = g.marked - g.passive;
            g.cash_change = g.cash - g.initial_cash;
            g.sample(g.marked);
            if !g.daily_equity.is_empty() && shared.cfg.ticks.is_multiple_of(1200) {
                g.daily_equity.push(g.marked);
            }
        }
        estimate_exits(shared, &self.group, &marks, &mut rows);
        let stocks = stocks(shared, bars, period, closed);
        let rights = dividend_lab::contest::rights_summary(shared)?;
        let treasury = summary["treasury"].as_i64().context("missing treasury")?;
        let volume = bars.iter().flatten().map(|b| b.volume).sum::<Qty>();
        let notional = bars
            .iter()
            .flatten()
            .map(|b| b.turnover_cents)
            .sum::<i128>();
        let sum = |f: fn(&Group) -> i64| rows.iter().map(f).sum::<i64>();
        let share_error: [Qty; 5] = std::array::from_fn(|s| {
            rows.iter().map(|g| g.closing_shares[s]).sum::<Qty>() - shared.initial_shares[s]
        });
        let checks = json!({
            "cash_error":sum(|g|g.cash) + treasury - shared.initial_cash,
            "treasury_error":treasury - sum(|g|g.fees - g.dividends),
            "share_error":share_error,
            "volume_error":sum(|g|g.volume) - 2 * volume,
            "notional_error":i128::from(sum(|g|g.notional)) - 2 * notional,
            "taker_volume_error":sum(|g|g.taker_volume) - volume,
            "taker_notional_error":i128::from(sum(|g|g.taker_notional)) - notional,
            "fees_error":sum(|g|(g.fees - g.receipt_fees).abs()),
            "passive_error":sum(|g|g.passive) - hold_marked,
            "public_income_accounts":public_income_accounts,
            "public_rights_accounts":public_rights_accounts,
        });
        ensure!(
            checks
                .as_object()
                .unwrap()
                .values()
                .all(|v| v == 0 || v == &json!([0, 0, 0, 0, 0])),
            "contest accounting mismatch {checks}"
        );
        let groups: BTreeMap<_, _> = rows
            .iter()
            .enumerate()
            .map(|(i, row)| {
                (
                    if i == 0 {
                        "D".to_owned()
                    } else {
                        format!("A{i}")
                    },
                    row,
                )
            })
            .collect();
        Ok(json!({"groups":groups,"stocks":stocks,"rights":rights,
            "checks":checks,"sample_ticks":SAMPLE}))
    }
}

impl MatchObserver for Scores<'_> {
    fn ordered_tick(&self, shared: &Shared<'_>, tick: Tick) {
        if let Some(next) = self.next {
            next.ordered_tick(shared, tick);
        }
        // The final point comes from fully settled accounts in report().
        if !(tick + 1).is_multiple_of(SAMPLE) || tick + 1 == shared.cfg.ticks {
            return;
        }
        let marks = shared.marks();
        let mut rows = self.rows.lock().unwrap();
        let mut sample = vec![0; rows.len()];
        for (i, account) in shared.accounts.iter().enumerate() {
            let v = &mut sample[self.group[i]];
            *v += account.lock().equity(&marks);
            for m in shared.mailboxes[i].lock().iter() {
                *v += m.cash_effect() + m.share_effect() * marks[m.stock];
            }
        }
        for (g, v) in rows.iter_mut().zip(sample) {
            g.sample(v);
            if !g.daily_equity.is_empty() && (tick + 1).is_multiple_of(1200) {
                g.daily_equity.push(v);
            }
        }
    }

    fn step(
        &self,
        a: &Account,
        t: Tick,
        o: Option<&Observation>,
        actions: &[Action],
        gross: Money,
    ) {
        if let Some(o) = o {
            self.record(a.idx, &o.fills);
        }
        if let Some(next) = self.next {
            next.step(a, t, o, actions, gross);
        }
    }

    fn finish(&self, a: &Account) {
        self.record(a.idx, &a.inbox.fills);
        if let Some(next) = self.next {
            next.finish(a);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exit_splits_fees_and_keeps_unpriced_inventory_separate() {
        let mut exit = Exit::default();
        exit.sweep(
            2,
            100,
            [2, 7].into_iter(),
            [(99, 5), (93, 1)].into_iter(),
            |_, _| 1,
        );
        assert_eq!(exit.exit_volume, 6);
        assert_eq!(exit.exit_fees, 3);
        assert_eq!(exit.exit_cost, 5 + 7 + 3);
        assert_eq!(exit.exit_uncovered, 3);
        assert_eq!(exit.exit_uncovered_by_stock, [0, 0, 3, 0, 0]);
        assert_eq!(exit.exit_uncovered_mark, 300);
    }

    #[test]
    fn drawdown_is_relative_to_the_prior_group_peak() {
        let mut group = Group::default();
        for v in [100, 90, 120, 90, 150] {
            group.sample(v);
        }
        assert_eq!(group.max_drawdown, 0.25);
    }
}
