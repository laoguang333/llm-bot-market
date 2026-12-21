//! Post-run evidence. Never hold market locks or reconstruct the buy-and-hold
//! alternative while a match is executing.
use super::*;
use crate::engine::{RunOutput, Shared};
use bot_api::Side;
use serde_json::{json, Value};
use std::io::{BufWriter, Write};

const BAR: Tick = 5;

#[derive(Default, Serialize)]
struct Bar {
    end: Tick,
    open: Option<i64>,
    high: Option<i64>,
    low: Option<i64>,
    close: Option<i64>,
    trades: usize,
    volume: i64,
    turnover_cents: i64,
    net_early: i64,
    net_late: i64,
    net_resilient: i64,
    net_oracle: i64,
    net_chart: i64,
    mean_center: f64,
    positive_fraction: f64,
    mean_sample: f64,
    positive_sample_fraction: f64,
}

#[derive(Default, Serialize)]
struct Cohort {
    count: u64,
    start: i64,
    marked: i64,
    hold_marked: i64,
    paid: i64,
    passive_paid: i64,
    fees: i64,
    active: u64,
    decisions: u64,
    skipped: u64,
    over_budget: u64,
    orders: u64,
    rejects: u64,
    liquidations: u64,
    bad_debt: i64,
}

pub fn report(shared: &Shared<'_>, run: &RunOutput, seed: u64, dir: &Path) -> Result<Value> {
    let w = shared.dividends.as_ref().context("not a dividend lab")?;
    let cfg = shared.cfg;
    let n = shared.n_accounts();
    let stocks = &cfg.stocks;
    let names: Vec<_> = stocks.iter().map(|s| &s.name).collect();
    let mut bars: Vec<Vec<Bar>> = (0..w.width)
        .map(|_| {
            (0..cfg.ticks.div_ceil(BAR))
                .map(|i| Bar {
                    end: ((i + 1) * BAR).min(cfg.ticks) - 1,
                    ..Default::default()
                })
                .collect()
        })
        .collect();
    let mut hold = vec![0_i64; n];
    let initial: Vec<_> = shared
        .accounts
        .iter()
        .flat_map(|a| a.lock().initial_shares.clone())
        .collect();
    let mut remainders = vec![0_i64; initial.len()];
    let mut min_positive = vec![w.earners; w.width];
    // Recreate each exogenous sample for a passive account at its exact original
    // stake. Signed cents truncate toward zero every tick, including sign flips.
    for t in 0..cfg.ticks {
        let f = w.frame(t);
        for (s, tot) in f.totals.iter().enumerate() {
            min_positive[s] = min_positive[s].min(tot.positive);
            if t == bars[s][(t / BAR) as usize].end {
                let b = &mut bars[s][(t / BAR) as usize];
                b.mean_center = tot.centers as f64 / w.earners as f64;
                b.positive_fraction = tot.positive as f64 / w.earners as f64;
                b.mean_sample = tot.realized as f64 / w.earners as f64;
                b.positive_sample_fraction = f
                    .rows
                    .chunks_exact(w.width)
                    .filter(|row| row[s].realized > 0)
                    .count() as f64
                    / w.earners as f64;
            }
        }
        if t == 0 {
            continue;
        }
        for (i, row) in f.rows.chunks_exact(w.width).enumerate() {
            for (s, x) in row.iter().enumerate() {
                let k = i * w.width + s;
                let units = initial[k] * i64::from(x.realized) + remainders[k];
                hold[i] += units / w.scale;
                remainders[k] = units % w.scale;
            }
        }
    }
    let marks = shared.marks();
    let opening: Vec<_> = stocks.iter().map(|s| s.initial_price).collect();
    let mut metrics = Vec::new();
    let samples = shared.book_samples.lock();
    let mut trades = 0;
    for (s, market) in shared.markets.iter().enumerate() {
        let m = market.read();
        trades += m.tape.len();
        for fill in &m.tape {
            let b = &mut bars[s][(fill.tick / BAR) as usize];
            b.open.get_or_insert(fill.price);
            b.close = Some(fill.price);
            b.low = Some(b.low.map_or(fill.price, |v| v.min(fill.price)));
            b.high = Some(b.high.map_or(fill.price, |v| v.max(fill.price)));
            b.trades += 1;
            b.volume += fill.qty;
            b.turnover_cents += fill.qty * fill.price;
            let sign = if fill.aggressor == Side::Buy { 1 } else { -1 };
            for (a, direction) in [(fill.taker as usize, sign), (fill.maker as usize, -sign)] {
                let net = match w.roles[a] {
                    Role::Oracle => &mut b.net_oracle,
                    Role::Chart => &mut b.net_chart,
                    Role::Earner => match w.contracts[a * w.width + s].cohort {
                        EARLY => &mut b.net_early,
                        LATE => &mut b.net_late,
                        _ => &mut b.net_resilient,
                    },
                };
                *net += direction * fill.qty;
            }
        }
        let series = &bars[s];
        let float = shared.initial_shares[s];
        let mut gap = 0;
        let mut longest = 0;
        for b in series {
            if b.volume == 0 {
                gap += 1;
            } else {
                gap = 0;
            }
            longest = longest.max(gap);
        }
        let books: Vec<_> = samples
            .iter()
            .filter(|x| x.stock == s && x.tick > 0)
            .collect();
        let depth: Vec<_> = books
            .iter()
            .filter_map(|x| Some((x.ask? - x.bid?, x.ask_shares.min(x.bid_shares))))
            .collect();
        let late = cfg.ticks * 3 / 4;
        metrics.push(json!({
            "stock":names[s],"initial_shares":float,"mark":marks[s],
            "min_positive":min_positive[s],"trades":m.tape.len(),
            "last_trade_tick":m.tape.iter().map(|x|x.tick).max(),
            "active_bars":series.iter().filter(|b|b.trades>0).count(),
            "longest_empty_bars":longest,
            "turnover":series.iter().map(|b|b.volume).sum::<i64>() as f64/float as f64,
            "last_quarter_turnover":m.tape.iter().filter(|x|x.tick>=late).map(|x|x.qty).sum::<i64>() as f64/float as f64,
            "book_samples":books.len(),"two_sided":depth.len(),
            "mean_spread_cents":(!depth.is_empty()).then(||depth.iter().map(|p|p.0).sum::<i64>() as f64/depth.len() as f64),
            "mean_thinner_depth":(!depth.is_empty()).then(||depth.iter().map(|p|p.1).sum::<i64>() as f64/depth.len() as f64),
        }));
    }
    drop(samples);
    let mut groups = std::collections::BTreeMap::<String, Cohort>::new();
    let mut seats = Vec::new();
    let mut audit_rows = 0;
    let mut file = BufWriter::new(std::fs::File::create(dir.join("accounts.jsonl"))?);
    let mut idx = 0;
    for group in &cfg.bots {
        let label = if group.bot == "learner" {
            format!("learner_{}", group.params.get("memory").unwrap_or(&40.))
        } else {
            group.bot.clone()
        };
        let g = groups.entry(label.clone()).or_default();
        for _ in 0..group.count {
            let a = shared.accounts[idx].lock();
            let st = &a.stats;
            ensure!(
                st.bot_errors == 0 && a.disabled.is_none(),
                "disabled or failing bot {}",
                a.name
            );
            if let Some(audit) = &a.private.as_ref().unwrap().audit {
                ensure!(audit.next == cfg.ticks, "missing private payments");
                audit_rows += u64::from(audit.next);
            }
            let value =
                |shares: &[Qty], p: &[Money]| shares.iter().zip(p).map(|(q, p)| q * p).sum::<i64>();
            let start = a.initial_cash + value(&a.initial_shares, &opening);
            let passive = a.initial_cash + hold[idx] + value(&a.initial_shares, &marks);
            let marked = a.cash + value(&a.shares, &marks);
            let residual: Vec<_> = a
                .shares
                .iter()
                .zip(&a.initial_shares)
                .map(|(q, q0)| q - q0)
                .collect();
            let row = json!({"id":idx,"name":a.owner,"group":label,"initial":start,"cash":a.cash,
                "initial_cash":a.initial_cash, "marked":marked,"passive":passive,
                "excess":marked-passive, "cash_change":a.cash-a.initial_cash,
                "residual_abs_shares":residual.iter().map(|x|x.abs()).sum::<i64>(),
                "dividends":st.dividends, "passive_dividends":hold[idx],
                "fees":st.trade_fees,"trades":st.trades,"inventory_change":residual,
                "residual_mark":value(&residual,&marks),"bad_debt":st.bad_debt});
            writeln!(file, "{row}")?;
            if w.roles[idx] != Role::Earner {
                seats.push(row);
            }
            g.count += 1;
            g.start += start;
            g.marked += marked;
            g.hold_marked += passive;
            g.paid += st.dividends;
            g.passive_paid += hold[idx];
            g.fees += st.trade_fees;
            g.active += u64::from(st.trades > 0);
            g.decisions += st.decisions;
            g.skipped += st.skipped;
            g.over_budget += st.over_budget_decisions;
            g.orders += st.orders;
            g.rejects += st.rejects;
            g.liquidations += st.liquidations;
            g.bad_debt += st.bad_debt;
            idx += 1;
        }
    }
    file.flush()?;
    std::fs::write(
        dir.join("bars.json"),
        serde_json::to_vec(&json!({"stocks":names,"width":BAR,"bars":bars}))?,
    )?;
    Ok(
        json!({"seed":seed,"ticks":cfg.ticks,"threads":run.threads,"engine_seconds":run.wall_seconds,
        "max_tick_skew":cfg.schedule.max_tick_skew,"accounts":n,"earners":w.earners,"trades":trades,
        "audits":shared.audits.load(Ordering::Relaxed),"audited_account_ticks":audit_rows,
        "treasury": shared.treasury.load(Ordering::Relaxed),"scale":w.scale,"settings":w.settings,
        "sample_capacity_bytes":w.frames.len()*w.width*n*std::mem::size_of::<DividendSample>(),
        "groups":groups,"stocks":metrics,"seats":seats}),
    )
}
