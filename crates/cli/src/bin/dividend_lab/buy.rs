//! Fixed cash interventions. Only compiled in the isolated branch audit.
//! Reuse the V4 inventory study's reference reader and exchange clock.
use super::{later, open_clock, Reference, CASH, CLIP, ORIGINAL};
use anyhow::{ensure, Result};
use bot_api::{Action, Level, Money, Price, Rules, Side, Tick};
use bots::dividend_lab::{five::Roster, styles::Charts};
use market::{
    book::TapeEntry,
    engine::{
        branch::{Fork, Replay, Trial, View},
        Shared,
    },
};
use serde::{Deserialize, Serialize};
use serde_json::json;
use std::{
    fs::File,
    io::{BufWriter, Write},
    path::{Path, PathBuf},
    time::Instant,
};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Spec {
    reference: PathBuf,
    seed: u64,
    window: Tick,
    horizon: Tick,
    cases: Vec<Anchor>,
    /// Post-run observations only. The desk always trades just the specified stock.
    #[serde(default)]
    peer_audit: bool,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Anchor {
    stock: usize,
    at: Tick,
    price: Price,
    budgets: Vec<Money>,
    #[serde(default)]
    repeat_control: bool,
}

struct Desk {
    budget: Money,
    /// Cash before the order and only the two visible ask levels.
    orders: Vec<[i64; 7]>,
}

fn quote(levels: &[Level]) -> [i64; 4] {
    let at = |i: usize| levels.get(i).map_or((0, 0), |v| (v.price, v.qty));
    let ((p, q), (r, s)) = (at(0), at(1));
    [p, q, r, s]
}

// A cumulative schedule carries unspent cash forward only within the window.
// No borrowing, bid support, resale, private signals or terminal make-up fill.
fn clip(budget: Money, age: Tick, window: Tick, spent: Money, reserve: Money) -> i64 {
    if age == 0 || age > window || reserve <= 0 {
        return 0;
    }
    let allowed = budget * i64::from(age) / i64::from(window);
    ((allowed - spent).max(0) / reserve).min(CLIP)
}

impl Desk {
    fn arm(budget: Money) -> Fork<Self> {
        Fork {
            shares: 0,
            desks: vec![Self {
                budget,
                orders: Vec::new(),
            }],
            pause: None,
            mute: None,
        }
    }

    fn action(
        &mut self,
        stock: usize,
        age: Tick,
        window: Tick,
        rules: &Rules,
        view: &View,
    ) -> Option<Action> {
        if self.budget == 0 || age > window || view.session_end {
            return None;
        }
        let price = view.asks.last()?.price;
        let spent = CASH - view.cash;
        let qty = clip(
            self.budget,
            age,
            window,
            spent,
            rules.buy_reserve_per_share(price),
        );
        if qty == 0 {
            return None;
        }
        let [p, q, r, s] = quote(&view.asks);
        self.orders.push([i64::from(age), spent, p, q, r, s, qty]);
        Some(Action::ioc(stock, Side::Buy, price, qty))
    }
}

/// Five-open-tick closes, volume, signed aggressive volume and net desk purchases
/// on one untouched order book. Reject any trade involving the trial seat.
fn peer_bars(tape: &[TapeEntry], at: Tick, horizon: Tick) -> Result<Vec<[i64; 4]>> {
    let mut bars = vec![[0; 4]; (horizon / 5) as usize];
    for e in &tape[tape.partition_point(|e| e.tick <= at)..] {
        let age = open_clock(e.tick) - open_clock(at);
        ensure!(
            (1..=horizon).contains(&age)
                && e.tick % 1200 < 960
                && (e.taker.max(e.maker) as usize) < ORIGINAL
        );
        let b = &mut bars[((age - 1) / 5) as usize];
        let signed = if e.aggressor == Side::Buy {
            e.qty
        } else {
            -e.qty
        };
        b[0] = e.price;
        b[1] += e.qty;
        b[2] += signed;
        b[3] += signed * (i64::from(e.taker >= 804) - i64::from(e.maker >= 804));
    }
    Ok(bars)
}

fn report(
    m: &Shared<'_>,
    c: &Anchor,
    desk: &Desk,
    window: Tick,
    horizon: Tick,
    peer_audit: bool,
) -> Result<serde_json::Value> {
    ensure!(m.n_accounts() == ORIGINAL + 1);
    let book = m.markets[c.stock].read();
    let acct = m.accounts[ORIGINAL].lock();
    let mut bars = vec![[0i64; 13]; (horizon / 5) as usize];
    let mut fills = Vec::new();
    let mut receipts = acct.inbox.fills.iter();
    let (mut spent, mut shares, mut fees) = (0, 0, 0);
    let begin = book.tape.partition_point(|e| e.tick <= c.at);
    for e in &book.tape[begin..] {
        let age = open_clock(e.tick) - open_clock(c.at);
        ensure!(
            (1..=horizon).contains(&age) && e.tick % 1200 < 960 && (e.maker as usize) < ORIGINAL
        );
        let b = &mut bars[((age - 1) / 5) as usize];
        let (price, qty) = (e.price, e.qty);
        if b[4] == 0 {
            b[0] = price;
            b[2] = price;
        }
        b[1] = b[1].max(price);
        b[2] = b[2].min(price);
        b[3] = price;
        b[4] += qty;
        let (buyer, seller) = if e.aggressor == Side::Buy {
            (e.taker, e.maker)
        } else {
            (e.maker, e.taker)
        };
        for (id, delta) in [(buyer, qty), (seller, -qty)] {
            if (804..807).contains(&id) {
                b[(id - 804) as usize + 5] += delta;
            }
        }
        if e.taker as usize == ORIGINAL {
            ensure!(age <= window && e.aggressor == Side::Buy);
            let Some(f) = receipts.next() else {
                anyhow::bail!("missing execution")
            };
            ensure!(
                !f.maker
                    && f.side == Side::Buy
                    && f.price == price
                    && f.qty == qty
                    && f.tick == e.tick
                    && f.fee == m.rules.fill_fee(price, qty)
            );
            b[8] += qty;
            spent += qty * price + f.fee;
            shares += qty;
            fees += f.fee;
            ensure!(spent <= desk.budget * i64::from(age) / i64::from(window));
            fills.push([i64::from(age), price, qty, f.fee, i64::from(seller)]);
        } else {
            b[9] += if e.aggressor == Side::Buy { qty } else { -qty };
            b[10] += qty * price;
            b[11] = price;
            b[12] += qty;
        }
    }
    ensure!(receipts.next().is_none() && acct.stats.orders == desk.orders.len() as u64);
    ensure!(
        shares == acct.shares[c.stock]
            && CASH - acct.cash == spent
            && acct.stats.trade_fees == fees
    );
    ensure!(
        spent <= desk.budget && acct.stats.rejects == 0 && acct.stats.trades == fills.len() as u64
    );
    let mut result = json!({"budget":desk.budget,"paid":spent,"fees":fees,"shares":shares,
        "bars":bars,"fills":fills,"orders":desk.orders});
    if peer_audit {
        let mut peers = vec![None; m.markets.len()];
        for (s, market) in m.markets.iter().enumerate() {
            if s != c.stock {
                peers[s] = Some(peer_bars(&market.read().tape, c.at, horizon)?);
            }
        }
        result["peers"] = serde_json::to_value(peers)?;
    }
    Ok(result)
}

pub fn run(
    shared: &mut Shared<'_>,
    roster: &Roster,
    charts: &Charts,
    path: &Path,
    dir: &Path,
    seed: u64,
) -> Result<()> {
    let spec: Spec = serde_json::from_reader(File::open(path)?)?;
    ensure!(spec.seed == seed && shared.cfg.ticks == 600_000 && shared.n_accounts() == ORIGINAL);
    let rules = shared.rules.clone();
    ensure!(rules.book_depth == 2 && rules.trade_fee_bps == 2 && rules.min_fee_per_share == 1);
    for (i, name) in ["fund_tide", "fund_north", "fund_south"].iter().enumerate() {
        ensure!(shared.accounts[i + 804].lock().strategy == *name);
    }
    let (window, horizon) = (spec.window, spec.horizon);
    ensure!(matches!(window, 40 | 80) && matches!(horizon, 320 | 960 | 1600));
    ensure!(
        !spec.cases.is_empty()
            && spec
                .cases
                .windows(2)
                .all(|w| (w[0].at, w[0].stock) < (w[1].at, w[1].stock))
    );
    for c in &spec.cases {
        ensure!(
            c.stock < 5
                && c.price > 0
                && c.at % 5 == 4
                && c.at % 1200 < 960
                && c.at < 495 * 1200
                && later(c.at, horizon) < 495 * 1200
        );
        ensure!(!c.budgets.is_empty() && c.budgets.iter().all(|v| (1..=CASH).contains(v)));
    }
    let mut reference = Reference::open(&spec.reference)?;
    std::fs::copy(path, dir.join("plan.json"))?;
    let t = Instant::now();
    let mut replay = Replay::new(shared)?;
    let mut out = BufWriter::new(File::create(dir.join("results.jsonl"))?);
    let (mut controls, mut trials) = (0, 0);
    for (k, c) in spec.cases.iter().enumerate() {
        replay.through(c.at)?;
        reference.check(replay.market(), c.at, true)?;
        let (bid, ask) = {
            let b = replay.market().markets[c.stock].read();
            ensure!(b.last == c.price, "wrong anchor T{}", c.at);
            (
                quote(&b.depth(Side::Buy, 2)),
                quote(&b.depth(Side::Sell, 2)),
            )
        };
        let shifts = roster.checkpoint();
        let charts_at = charts.checkpoint();
        let mut forks = Vec::new();
        if c.repeat_control {
            forks.push(Desk::arm(0));
        }
        forks.extend(c.budgets.iter().map(|b| Desk::arm(*b)));
        // Every anchor has a trailing null arm verified on all five trade tapes.
        forks.push(Desk::arm(0));
        let spec_trial = Trial {
            stock: c.stock,
            cash: CASH,
            length: horizon,
            clip: CLIP,
            seller_ticks: 0,
            trace_book: false,
        };
        let mut results = Vec::new();
        replay.trials(
            &spec_trial,
            &mut forks,
            || {
                shifts();
                charts_at();
            },
            |desk, age, view| desk.action(c.stock, age, window, &rules, view),
            |f, m, _| {
                let desk = &f.desks[0];
                if desk.budget == 0 {
                    reference.check(m, later(c.at, horizon), false)?;
                    controls += 1;
                }
                results.push(report(m, c, desk, window, horizon, spec.peer_audit)?);
                trials += 1;
                Ok(())
            },
        )?;
        if c.repeat_control {
            ensure!(results.first() == results.last(), "restore");
        }
        serde_json::to_writer(
            &mut out,
            &json!({"case":c,"bid":bid,"ask":ask,"paths":results}),
        )?;
        writeln!(out)?;
        if k % 10 == 0 || k + 1 == spec.cases.len() {
            out.flush()?;
            eprintln!(
                "{}/{} at T{}, {} paths, {:.1}s",
                k + 1,
                spec.cases.len(),
                c.at,
                trials,
                t.elapsed().as_secs_f64()
            );
        }
    }
    let end = later(spec.cases.last().unwrap().at, horizon);
    replay.through(end)?;
    reference.check(replay.market(), end, true)?;
    let result = json!({"seed":seed,"accounts":ORIGINAL,"clip":CLIP,"reserve":CASH,
        "trials":trials,"controls":controls,"reference_matches":reference.next,"through":end,
        "audits":replay.market().audits.load(std::sync::atomic::Ordering::Relaxed),
        "seconds":t.elapsed().as_secs_f64()});
    serde_json::to_writer_pretty(File::create(dir.join("verified.json"))?, &result)?;
    println!("{result}");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bystander_bars_exclude_the_anchor_and_break_and_count_both_sides() {
        let trade = |tick, price, taker, maker, aggressor| TapeEntry {
            tick,
            price,
            taker,
            maker,
            aggressor,
            qty: 3,
        };
        let tape = [
            trade(954, 90, 0, 1, Side::Buy),
            trade(955, 98, 804, 2, Side::Buy),
            trade(959, 99, 3, 806, Side::Sell),
            trade(1200, 97, 805, 804, Side::Sell),
            trade(1204, 96, 1, 805, Side::Buy),
        ];
        assert_eq!(
            peer_bars(&tape, 954, 15).unwrap(),
            [[99, 6, 0, 6], [96, 6, 0, -3], [0; 4]]
        );
        for bad in [
            trade(955, 99, 807, 2, Side::Buy),
            trade(987, 98, 3, 5, Side::Sell),
        ] {
            assert!(peer_bars(&[bad], 954, 15).is_err());
        }
    }

    #[test]
    fn budget_tracks_exact_cost_and_never_extends_the_window() {
        assert_eq!(clip(1_000_000, 1, 80, 0, 2501), 4);
        assert_eq!(clip(1_000_000, 2, 80, 10_000, 2501), 5);
        assert_eq!(clip(1_000_000, 80, 80, 997_499, 2501), 1);
        assert_eq!(clip(1_000_000, 80, 80, 997_500, 2501), 0);
        assert_eq!(clip(1_000_000, 81, 80, 0, 2501), 0);
        assert_eq!(clip(1_000_000, 79, 80, 0, 1), CLIP);
        assert_eq!(clip(1_000_000, 1, 80, 20_000, 1), 0);
    }
}
