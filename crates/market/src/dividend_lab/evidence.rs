//! Aggregate trades in stock-local match order. The passive comparison and all
//! file I/O happen only after the run has settled.
use super::*;
use crate::book::{StockMarket, TapeEntry};
use crate::engine::{RunOutput, Shared};
use bot_api::Side;
use serde_json::{json, Value};
use std::io::{BufWriter, Write};

#[path = "daily_tape.rs"]
mod daily_tape;
#[path = "session_bars.rs"]
mod session_bars;
pub use daily_tape::DailyTape;

pub const BAR: Tick = 5;

#[derive(Clone, Default, Serialize)]
pub struct Bar {
    pub end: Tick,
    pub open: Option<i64>,
    pub high: Option<i64>,
    pub low: Option<i64>,
    pub close: Option<i64>,
    pub trades: usize,
    pub volume: i64,
    pub turnover_cents: i128,
    pub net_early: i64,
    pub net_late: i64,
    pub net_resilient: i64,
    pub net_oracle: i64,
    pub net_chart: i64,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub net_funds: Option<Box<[i64; FUND_NAMES.len()]>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub net_public: Option<i64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub net_slots: Option<[i64; 8]>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub net_roles: Vec<i64>,
    pub mean_center: f64,
    pub positive_fraction: f64,
    pub mean_sample: f64,
    pub positive_sample_fraction: f64,
}

const CHUNK: usize = 1024;

/// Accumulators have one slot per bar. An asynchronous taker can still update
/// an earlier bar, so a newer personal tick must not prematurely close a bar.
#[derive(Clone)]
pub(crate) struct TradeArchive {
    pub(crate) count: usize,
    last: Option<Tick>,
    late_at: Tick,
    late_volume: i64,
    bars: Vec<Bar>,
}

impl TradeArchive {
    fn new(ticks: Tick) -> Self {
        Self {
            count: 0,
            last: None,
            late_at: ticks * 3 / 4,
            late_volume: 0,
            bars: (0..ticks.div_ceil(BAR))
                .map(|i| Bar {
                    end: ((i + 1) * BAR).min(ticks) - 1,
                    ..Default::default()
                })
                .collect(),
        }
    }

    fn add(&mut self, w: &DividendWorld, s: usize, batch: &[TapeEntry]) {
        self.count += batch.len();
        for fill in batch {
            self.last = Some(self.last.unwrap_or(0).max(fill.tick));
            if fill.tick >= self.late_at {
                self.late_volume += fill.qty;
            }
            let b = &mut self.bars[(fill.tick / BAR) as usize];
            b.open.get_or_insert(fill.price);
            b.close = Some(fill.price);
            b.low = Some(b.low.map_or(fill.price, |v| v.min(fill.price)));
            b.high = Some(b.high.map_or(fill.price, |v| v.max(fill.price)));
            b.trades += 1;
            b.volume += fill.qty;
            b.turnover_cents += i128::from(fill.qty) * i128::from(fill.price);
            let sign = if fill.aggressor == Side::Buy { 1 } else { -1 };
            for (a, direction) in [(fill.taker as usize, sign), (fill.maker as usize, -sign)] {
                let net = match w.roles[a] {
                    Role::Oracle => &mut b.net_oracle,
                    Role::Chart => &mut b.net_chart,
                    Role::Fund(i) => &mut b.net_funds.get_or_insert_with(Default::default)[i],
                    Role::Public => b.net_public.get_or_insert(0),
                    Role::Earner => match w.contracts[a * w.width + s].cohort {
                        EARLY => &mut b.net_early,
                        LATE => &mut b.net_late,
                        _ => &mut b.net_resilient,
                    },
                };
                *net += direction * fill.qty;
                if let Some(slot) = w.flow_slot.as_ref().and_then(|slots| slots[a]) {
                    b.net_slots.get_or_insert([0; 8])[slot] += direction * fill.qty;
                }
            }
        }
    }
}

pub fn enable_compaction(shared: &mut Shared<'_>) -> Result<()> {
    ensure!(shared.dividends.is_some(), "not a private market");
    for market in &mut shared.markets {
        let m = market.get_mut();
        ensure!(
            m.tape.is_empty() && m.dividend_archive.is_none(),
            "enable compaction once before running"
        );
        m.dividend_archive = Some(Box::new(TradeArchive::new(shared.cfg.ticks)));
    }
    Ok(())
}

impl DividendWorld {
    pub(crate) fn compact(&self, stock: usize, m: &mut StockMarket, keep: usize) {
        let old = m.tape.len().saturating_sub(keep);
        if old >= CHUNK {
            m.dividend_archive
                .as_mut()
                .unwrap()
                .add(self, stock, &m.tape[..old]);
            m.tape.copy_within(old.., 0);
            m.tape.truncate(keep);
        }
    }
}

#[cfg(test)]
fn compare_compaction_with_full_history(keep: usize) {
    let (cfg, s) = super::tests::tiny();
    let w = DividendWorld::new(&cfg, &s, 177).unwrap();
    let mut m = StockMarket::new(1200, 20);
    m.dividend_archive = Some(Box::new(TradeArchive::new(cfg.ticks)));
    let mut raw = Vec::new();
    let mut cursors = [0; 3];
    let mut prev = [0; 3];
    for i in 0..(CHUNK * 6 + 29) {
        let fill = TapeEntry {
            // Repeated out-of-tick-order fills stress opens, closes and the exact
            // last-quarter boundary, which can be in the middle of a bar.
            tick: ((i * 13 + 5) % cfg.ticks as usize) as Tick,
            price: i as i64 + 1,
            qty: (i % 9 + 1) as i64,
            aggressor: if i % 2 == 0 { Side::Buy } else { Side::Sell },
            taker: (i % 34) as u32,
            maker: ((i + 7) % 34) as u32,
        };
        raw.push(fill);
        m.tape.push(fill);
        if i % 13 == 0 {
            w.compact(0, &mut m, keep);
        }
        for (j, stride) in [1, 7, 2201].into_iter().enumerate() {
            if i % stride != 0 {
                continue;
            }
            let expected = &raw[prev[j].max(raw.len().saturating_sub(keep))..];
            let got = m.unseen_trades(&mut cursors[j], keep);
            assert_eq!(expected.len(), got.len());
            assert!(expected.iter().zip(got).all(|(a, b)| a.price == b.price));
            prev[j] = raw.len();
            assert_eq!(cursors[j], raw.len());
            assert!(m.unseen_trades(&mut cursors[j], keep).is_empty());
        }
    }
    w.compact(0, &mut m, keep);
    let mut compacted = m.dividend_archive.take().unwrap();
    assert!(compacted.count >= CHUNK * 4);
    assert!(m.tape.len() < CHUNK + keep);
    compacted.add(&w, 0, &m.tape);
    let mut full = TradeArchive::new(cfg.ticks);
    full.add(&w, 0, &raw);
    assert_eq!(compacted.count, full.count);
    assert_eq!(compacted.last, full.last);
    assert_eq!(compacted.late_volume, full.late_volume);
    assert_eq!(
        serde_json::to_vec(&compacted.bars).unwrap(),
        serde_json::to_vec(&full.bars).unwrap()
    );
}

#[test]
fn compacted_tape_preserves_every_public_cursor_and_bar() {
    for keep in [0, 1, 8, 1123] {
        compare_compaction_with_full_history(keep);
    }
}

#[derive(Default, Serialize)]
struct Cohort {
    count: u64,
    start: i64,
    marked: i64,
    hold_marked: i64,
    #[serde(skip_serializing_if = "Option::is_none")]
    adjusted: Option<i64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    deposited: Option<i64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    withdrawn: Option<i64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    rebates: Option<i64>,
    paid: i64,
    passive_paid: i64,
    #[serde(skip_serializing_if = "Option::is_none")]
    combo_paid: Option<i64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    passive_combo_paid: Option<i64>,
    fees: i64,
    active: u64,
    decisions: u64,
    rested: u64,
    #[serde(skip_serializing_if = "Option::is_none")]
    vacant: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    vacant_decisions: Option<u64>,
    skipped: u64,
    over_budget: u64,
    orders: u64,
    rejects: u64,
    liquidations: u64,
    bad_debt: i64,
}

pub fn report(shared: &Shared<'_>, run: &RunOutput, seed: u64, dir: &Path) -> Result<Value> {
    report_with_roles(shared, run, seed, dir, None)
}

pub fn report_with_roles(
    shared: &Shared<'_>,
    run: &RunOutput,
    seed: u64,
    dir: &Path,
    roles: Option<&RoleFlows>,
) -> Result<Value> {
    report_with_sessions(shared, run, seed, dir, roles, None)
}

pub fn report_with_sessions(
    shared: &Shared<'_>,
    run: &RunOutput,
    seed: u64,
    dir: &Path,
    roles: Option<&RoleFlows>,
    calendar: Option<(Tick, Tick)>,
) -> Result<Value> {
    let (result, bars) = report_selected(
        shared,
        run,
        seed,
        Some(Reports::plain(dir)),
        roles,
        calendar,
    )?;
    let cfg = shared.cfg;
    let names: Vec<_> = cfg.stocks.iter().map(|s| &s.name).collect();
    if cfg.ticks > 100_000 {
        // Avoid a second JSON tree for hundreds of thousands of wide bars.
        let mut output = BufWriter::new(std::fs::File::create(dir.join("bars.json"))?);
        #[derive(Serialize)]
        struct History<'a> {
            stocks: Vec<&'a String>,
            width: Tick,
            bars: Vec<Vec<Bar>>,
        }
        serde_json::to_writer(
            &mut output,
            &History {
                stocks: names,
                width: BAR,
                bars,
            },
        )?;
        output.flush()?;
    } else {
        std::fs::write(
            dir.join("bars.json"),
            serde_json::to_vec(&json!({"stocks":names,"width":BAR,"bars":bars}))?,
        )?;
    }
    Ok(result)
}

/// The CLI owns the columnar format. Reuse the exact same settled series for
/// the summary, legacy exports and columnar exports, even when no files are kept.
pub fn report_selected(
    shared: &Shared<'_>,
    run: &RunOutput,
    seed: u64,
    dir: Option<Reports<'_>>,
    roles: Option<&RoleFlows>,
    calendar: Option<(Tick, Tick)>,
) -> Result<(Value, Vec<Vec<Bar>>)> {
    let w = shared.dividends.as_ref().context("not a dividend lab")?;
    let cfg = shared.cfg;
    let n = shared.n_accounts();
    let stocks = &cfg.stocks;
    let names: Vec<_> = stocks.iter().map(|s| &s.name).collect();
    let mut history = Vec::with_capacity(w.width);
    let mut bars = Vec::with_capacity(w.width);
    let mut tape_capacity_bytes = 0;
    let mut retained = 0;
    let mut archived = 0;
    for (s, market) in shared.markets.iter().enumerate() {
        let m = market.read();
        let mut h = m
            .dividend_archive
            .as_deref()
            .cloned()
            .unwrap_or_else(|| TradeArchive::new(cfg.ticks));
        archived += h.count;
        retained += m.tape.len();
        tape_capacity_bytes += m.tape.capacity() * std::mem::size_of::<TapeEntry>();
        h.add(w, s, &m.tape);
        if w.settings.pool.is_some() {
            for b in &mut h.bars {
                b.net_public.get_or_insert(0);
                b.net_slots.get_or_insert([0; 8]);
            }
        }
        if let Some(by_role) = roles {
            for (b, net) in h
                .bars
                .iter_mut()
                .zip(by_role.bars(s).chunks_exact(by_role.width()))
            {
                if shared.cfg.schedule.check_interval > 0 {
                    ensure!(
                        net[..4].iter().sum::<i64>() == b.net_early + b.net_late + b.net_resilient
                            && net[4..].iter().sum::<i64>() == b.net_public.unwrap_or(0),
                        "role receipts disagree with the tape for stock {} at {}",
                        s,
                        b.end
                    );
                }
                b.net_slots = Some(by_role.slots(net));
                b.net_roles = net.to_vec();
            }
        }
        if cfg.schedule.check_interval > 0 {
            if let Some(tape) = &w.daily {
                tape.audit(s, &h.bars)?;
            }
        }
        bars.push(std::mem::take(&mut h.bars));
        history.push(h);
    }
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
                b.mean_center = tot.centers as f64 / f.earners as f64;
                if dir.is_none() {
                    continue;
                }
                b.positive_fraction = tot.positive as f64 / f.earners as f64;
                b.mean_sample = tot.realized as f64 / f.earners as f64;
                b.positive_sample_fraction = f
                    .rows
                    .chunks_exact(w.width)
                    .filter(|row| row[s].realized > 0)
                    .count() as f64
                    / f.earners as f64;
            }
        }
        if t == 0 {
            continue;
        }
        for (i, row) in f.rows.chunks_exact(w.width).enumerate() {
            if w.roles[i] != Role::Earner {
                continue;
            }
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
    let trades = archived + retained;
    for (s, h) in history.iter().enumerate() {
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
        metrics.push(json!({
            "stock":names[s],"initial_shares":float,"mark":marks[s],
            "min_positive":min_positive[s],"trades":h.count,
            "last_trade_tick":h.last,
            "active_bars":series.iter().filter(|b|b.trades>0).count(),
            "longest_empty_bars":longest,
            "turnover":series.iter().map(|b|b.volume).sum::<i64>() as f64/float as f64,
            "last_quarter_turnover":h.late_volume as f64/float as f64,
            "book_samples":books.len(),"two_sided":depth.len(),
            "mean_spread_cents":(!depth.is_empty()).then(||depth.iter().map(|p|p.0).sum::<i64>() as f64/depth.len() as f64),
            "mean_thinner_depth":(!depth.is_empty()).then(||depth.iter().map(|p|p.1).sum::<i64>() as f64/depth.len() as f64),
        }));
    }
    drop(samples);
    let mut groups = std::collections::BTreeMap::<String, Cohort>::new();
    let mut seats = Vec::new();
    let mut funds = Vec::new();
    let mut audit_rows = 0;
    let mut overdue = 0;
    let mut late_accounts = 0;
    let mut holders = [0_usize; 5];
    let mut eligible_holders = [0_usize; 5];
    let mut eligible_shares = [0_i64; 5];
    let mut issued = [0_i64; 5];
    let (mut admissions, mut stock_entries, mut issue_cost, mut additions, mut payouts) =
        (0_i64, 0usize, 0_i64, 0_i64, 0_i64);
    let mut file = dir
        .map(|files| files.stream("accounts.jsonl"))
        .transpose()?;
    let mut idx = 0;
    for group in &cfg.bots {
        let label = if group.bot == "learner" {
            format!("learner_{}", group.params.get("memory").unwrap_or(&40.))
        } else {
            group.bot.clone()
        };
        for _ in 0..group.count {
            let a = shared.accounts[idx].lock();
            let policy = a.bot.as_ref().and_then(|bot| bot.dividend_policy());
            let label = policy.map_or(label.as_str(), |p| p.opening_style.unwrap_or(p.style));
            let g = groups.entry(label.to_string()).or_default();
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
            let mut passive_pairs = Vec::new();
            if let Some(path) = &w.five {
                if w.roles[idx] == Role::Earner {
                    for (j, pair) in path.pairs.iter().enumerate() {
                        passive_pairs.push(five::Payment::passive(
                            pair.sets(&a.initial_shares),
                            pair.bonus,
                            path.rights
                                .as_ref()
                                .map_or(cfg.ticks - 1, |r| r.pair_ticks[idx][j]),
                            w.scale,
                        ));
                    }
                }
            }
            let baseline_pairs = passive_pairs.iter().map(|p| p.paid).sum::<Money>();
            let baseline = hold[idx] + baseline_pairs;
            let paid = st.dividends + st.combo_dividends;
            let passive = a.initial_cash + baseline + value(&a.initial_shares, &marks);
            let marked = a.cash + value(&a.shares, &marks);
            let ledger = a
                .private
                .as_ref()
                .and_then(|w| w.funding.as_ref())
                .and_then(|f| f.owner.as_ref())
                .map(|o| &o.ledger);
            let detailed = file.is_some()
                || matches!(w.roles[idx], Role::Oracle | Role::Chart | Role::Fund(_));
            let mut row = if detailed {
                // Residual inventory is the sum of fills, excluding outside shares.
                let residual: Vec<_> = a
                    .shares
                    .iter()
                    .zip(&a.initial_shares)
                    .enumerate()
                    .map(|(s, (q, q0))| q - q0 - ledger.map_or(0, |l| l.issued[s]))
                    .collect();
                json!({"id":idx,"name":a.owner,"group":label,"initial":start,"cash":a.cash,
                "initial_cash":a.initial_cash, "marked":marked,"passive":passive,
                "excess":marked-passive, "cash_change":a.cash-a.initial_cash,
                "residual_abs_shares":residual.iter().map(|x|x.abs()).sum::<i64>(),
                "dividends":paid, "passive_dividends":baseline,
                "fees":st.trade_fees,"trades":st.trades,"inventory_change":residual,
                "residual_mark":value(&residual,&marks),"bad_debt":st.bad_debt})
            } else {
                Value::Null
            };
            if let Some(r) = w.five.as_ref().and_then(|p| p.rights.as_ref()) {
                if detailed {
                    row["rights_open"] = r.initial[idx].into();
                    row["rights_close"] = r.closing[idx].into();
                    row["eligible_ticks"] = json!(r.eligible_ticks[idx]);
                }
                for (s, &qty) in a.shares.iter().enumerate() {
                    if qty > 0 {
                        holders[s] += 1;
                        if r.closing[idx] & (1 << s) != 0 {
                            eligible_holders[s] += 1;
                            eligible_shares[s] += qty;
                        }
                    }
                }
            }
            if let Some(flow) = statement(&a) {
                let adjusted =
                    marked + flow.withdrawn - flow.deposited - ledger.map_or(0, |l| l.issue_cost);
                if let Some(l) = ledger {
                    if detailed {
                        row["outside"] = json!(l);
                        row["outside"]["issue_gain"] =
                            (value(&l.issued, &marks) - l.issue_cost).into();
                    }
                    admissions += flow.deposited - l.additions;
                    stock_entries += l.issues.len();
                    issue_cost += l.issue_cost;
                    additions += l.additions;
                    payouts += l.payouts;
                    for (total, n) in issued.iter_mut().zip(l.issued) {
                        *total += n;
                    }
                }
                if detailed {
                    row["statement"] = json!(flow);
                }
                if let Some(m) = a
                    .private
                    .as_ref()
                    .and_then(|w| w.funding.as_ref())
                    .and_then(|f| f.mandate.as_ref())
                {
                    overdue += m.requested - m.returned;
                    late_accounts += usize::from(m.requested > m.returned);
                    if detailed {
                        row["client_funds"] = json!(m);
                        if let Some(rank) = w
                            .five
                            .as_ref()
                            .and_then(|p| p.reinvestment.as_ref())
                            .and_then(|plan| plan.rank(idx))
                        {
                            row["client_funds"]["rank"] = rank.into();
                        }
                    }
                }
                if detailed {
                    row["dividends_by_stock"] = json!(
                        a.private
                            .as_ref()
                            .unwrap()
                            .funding
                            .as_ref()
                            .unwrap()
                            .by_stock
                    );
                    row["adjusted"] = adjusted.into();
                    row["excess"] = (adjusted - passive).into();
                }
                *g.adjusted.get_or_insert(0) += adjusted;
                *g.withdrawn.get_or_insert(0) += flow.withdrawn;
                *g.deposited.get_or_insert(0) += flow.deposited;
                *g.rebates.get_or_insert(0) += flow.rebates;
            }
            if w.five.is_some() {
                let pairs = &a.private.as_ref().unwrap().pairs;
                ensure!(
                    pairs.iter().map(|p| p.paid).sum::<Money>() == st.combo_dividends,
                    "pair ledger mismatch"
                );
                if detailed {
                    row["opening_shares"] = json!(a.initial_shares);
                    row["closing_shares"] = json!(a.shares);
                    row["eligible"] = (w.roles[idx] == Role::Earner).into();
                    row["stock_dividends"] = st.dividends.into();
                    row["passive_stock_dividends"] = hold[idx].into();
                    row["pairs"] = json!(pairs);
                    row["passive_pairs"] = json!(passive_pairs);
                    row["combo_dividends"] = st.combo_dividends.into();
                    row["passive_combo_dividends"] = baseline_pairs.into();
                }
                *g.combo_paid.get_or_insert(0) += st.combo_dividends;
                *g.passive_combo_paid.get_or_insert(0) += baseline_pairs;
            }
            if let Some(p) = policy {
                ensure!(
                    p.trading_only == (w.roles[idx] == Role::Public),
                    "policy does not match settlement role"
                );
                if detailed {
                    row["policy"] = serde_json::to_value(p)?;
                    row["slot"] = w.flow_slot.as_ref().and_then(|slots| slots[idx]).into();
                }
            }
            if detailed && (policy.is_some() || matches!(w.roles[idx], Role::Fund(_))) {
                row["notional"] = st.volume_notional.into();
            }
            if w.roles[idx] != Role::Earner {
                ensure!(
                    paid == 0 && baseline == 0 && st.combo_dividends == 0,
                    "unexpected dividend for trading-only account"
                );
            }
            if let Some(file) = &mut file {
                writeln!(file, "{row}")?;
            }
            if matches!(w.roles[idx], Role::Oracle | Role::Chart) {
                seats.push(row);
            } else if matches!(w.roles[idx], Role::Fund(_)) {
                funds.push(row);
            }
            g.count += 1;
            g.start += start;
            g.marked += marked;
            g.hold_marked += passive;
            g.paid += paid;
            g.passive_paid += baseline;
            g.fees += st.trade_fees;
            g.active += u64::from(st.trades > 0);
            g.decisions += st.decisions;
            let tenure = policy.and_then(|p| p.tenure);
            let vacant = tenure.map_or(0, |r| r.vacant);
            g.rested += u64::from(a.private.as_ref().unwrap().rested - vacant);
            if w.five.is_some() {
                *g.vacant.get_or_insert(0) += u64::from(vacant);
                *g.vacant_decisions.get_or_insert(0) +=
                    u64::from(tenure.map_or(0, |r| r.vacant_decisions));
            }
            g.skipped += st.skipped;
            g.over_budget += st.over_budget_decisions;
            g.orders += st.orders;
            g.rejects += st.rejects;
            g.liquidations += st.liquidations;
            g.bad_debt += st.bad_debt;
            idx += 1;
        }
    }
    if let Some(file) = file {
        Reports::close(file)?;
    }
    let mut cash_plan = None;
    if let Some(path) = &w.five {
        if let Some(plan) = &path.reinvestment {
            let records = plan.records(cfg.ticks);
            let subscribed: Money = records.iter().map(|r| r.subscribed).sum();
            let redeemed: Money = records.iter().map(|r| r.returned).sum();
            let harvested: Money = groups
                .values()
                .map(|r| r.withdrawn.unwrap_or(0))
                .sum::<Money>()
                - redeemed;
            let external: Money = groups
                .values()
                .map(|r| r.deposited.unwrap_or(0))
                .sum::<Money>()
                - subscribed;
            cash_plan = Some(
                json!({"harvested":harvested,"subscribed":subscribed,"returned":redeemed,
                "outstanding":subscribed-redeemed,"admissions":external,"overdue":overdue,"late_accounts":late_accounts}),
            );
            if let Some(dir) = dir {
                dir.json("reinvestment.json", &records)?;
            }
        }
        if let Some(r) = &path.rights {
            // Closing prints can differ from the 20-tick account marks. Skip
            // empty bars and leave the close absent if a stock never traded.
            for (s, stock) in metrics.iter_mut().enumerate() {
                let mut high = 0;
                let mut drawdown = 0.0_f64;
                let mut close = None;
                for price in bars[s].iter().filter_map(|bar| bar.close) {
                    close = Some(price);
                    high = high.max(price);
                    drawdown = drawdown.min(price as f64 / high as f64 - 1.0);
                }
                stock["close"] = json!(close);
                stock["max_drawdown"] = json!(close.map(|_| drawdown));
                stock["closing_center"] = json!(bars[s].last().map(|bar| bar.mean_center));
                stock["holders"] = holders[s].into();
                stock["eligible_holders"] = eligible_holders[s].into();
                stock["eligible_shares"] = eligible_shares[s].into();
            }
            if let Some(dir) = dir {
                dir.json("rights.json", r)?;
            }
        }
        if let Some(dir) = dir {
            let mut regimes = json!({
                "segments":path.segments, "pairs":path.pairs, "scale":w.scale, "opening":opening,
            });
            if let Some(factors) = &path.factors {
                regimes["factors"] = json!(factors);
            }
            dir.json("regimes.json", &regimes)?;
        }
    }
    let sessions = calendar
        .map(|(period, closed)| session_bars::save(dir, &bars, &names, cfg.ticks, period, closed))
        .transpose()?;

    let mut result = json!({"seed":seed,"ticks":cfg.ticks,"threads":run.threads,"engine_seconds":run.wall_seconds,
        "max_tick_skew":cfg.schedule.max_tick_skew,"accounts":n,"earners":w.earners,"trades":trades,
        "trading_only":w.roles.iter().filter(|&&r|r==Role::Public).count(),
        "audits":shared.audits.load(Ordering::Relaxed),"audited_account_ticks":audit_rows,
        "treasury": shared.treasury.load(Ordering::Relaxed),"scale":w.scale,"settings":w.settings,
        "sample_capacity_bytes":w.frames.len()*w.width*n*std::mem::size_of::<DividendSample>(),
        "archived_trades":archived,
        "tape_used_bytes":retained*std::mem::size_of::<TapeEntry>(),
        "tape_capacity_bytes":tape_capacity_bytes,
        "groups":groups,"stocks":metrics,"seats":seats});
    if !funds.is_empty() {
        result["funds"] = json!({"flow_order": FUND_NAMES, "accounts": funds});
    }
    if w.settings
        .five
        .as_ref()
        .is_some_and(|f| f.open_capital.is_some())
    {
        for (s, n) in issued.iter().copied().enumerate() {
            result["stocks"][s]["issued"] = n.into();
            result["stocks"][s]["closing_shares"] = (shared.initial_shares[s] + n).into();
        }
        result["outside"] = json!({"admissions":admissions,"stock_entries":stock_entries,"issued":issued,
            "issue_cost":issue_cost,"additions":additions,"payouts":payouts,"net_cash":admissions+additions-payouts});
    }
    if let Some(s) = sessions {
        result["sessions"] = s;
    }
    if let Some(f) = cash_plan {
        result["client_funds"] = f;
    }
    Ok((result, bars))
}
