//! Isolated inventory shocks to the sealed V4 match, only under --audit.
//! No participant can see the unperturbed future. The reference is read by
//! the auditor, never by the decision function.
use anyhow::{ensure, Context, Result};
use bot_api::{Action, Money, Price, Qty, Side, Tick};
use bots::dividend_lab::five::Roster;
use market::{
    book::TapeEntry,
    engine::{
        branch::{BuyPause, Fork, OrderPause, Replay, Trial, View},
        Shared,
    },
};
use serde::{Deserialize, Serialize};
use serde_json::json;
use std::{
    fs::File,
    io::{BufReader, BufWriter, Read, Seek, SeekFrom, Write},
    path::{Path, PathBuf},
    time::Instant,
};

#[path = "buy.rs"]
pub(super) mod buy;

const CLIP: Qty = 40;
const CASH: Money = 180_000 * 100;
const ORIGINAL: usize = 807;
fn open_clock(t: Tick) -> Tick {
    t / 1200 * 960 + (t % 1200).min(960)
}

fn later(at: Tick, length: Tick) -> Tick {
    let n = open_clock(at) + length;
    n / 960 * 1200 + n % 960
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Spec {
    reference: PathBuf,
    cases: Vec<Case>,
    grid: Vec<Qty>,
    delays: Vec<Tick>,
    styles: Vec<Style>,
    window: Tick,
    pair_hold: bool,
    horizon: Tick,
    #[serde(default)]
    two_desks: bool,
    #[serde(default)]
    continuous_cover: bool,
    /// Optional single-desk detail for tick-level price/volume charts.
    #[serde(default)]
    trace: bool,
    /// Single unhedged seller, with and without fund demand for this stock.
    #[serde(default)]
    pauses: Vec<BuyPause>,
    /// Finite, same-pace supply and cohort interventions with book attribution.
    #[serde(default)]
    probes: Vec<Probe>,
    /// Repeat only partially covered paths. Same entry and buy schedule
    /// through +240, then continue to use the live asks until +560.
    #[serde(default)]
    complete: Vec<(Tick, Style, Qty, Tick)>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Probe {
    // Zero only in a pure intervention study. The extra seat stays idle.
    sell_ticks: Tick,
    pause: Option<BuyPause>,
    mute: Option<OrderPause>,
}

#[derive(Clone, Copy, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Case {
    stock: usize, // zero-based
    at: Tick,
    price: Price,
    high: Price,
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
enum Style {
    Control,
    BuyOne,
    Even,
    Guarded,
    Early,
    Rebound,
    Ceiling,
}

#[derive(Clone, Copy, Serialize)]
struct Plan {
    style: Style,
    cap: Qty,
    lag: Tick,
    cover: bool,
    #[serde(skip)]
    deficit: Qty,
    #[serde(skip)]
    extend: bool,
}

impl Plan {
    fn control() -> Self {
        Self {
            style: Style::Control,
            cap: 0,
            lag: 0,
            cover: false,
            deficit: 0,
            extend: false,
        }
    }

    fn deadline(&self) -> Tick {
        if self.extend {
            560
        } else {
            240
        }
    }

    fn action(&mut self, c: Case, window: Tick, age: Tick, v: &View) -> Option<Action> {
        let s = c.stock;
        let elapsed = age.saturating_sub(self.lag);
        let sold = self.cap - v.shares;
        if self.style == Style::Control || elapsed == 0 {
            return None;
        }
        if self.style == Style::BuyOne {
            if elapsed == 1 && !v.session_end {
                return Some(Action::ioc(s, Side::Buy, v.asks.last()?.price, 1));
            }
            return None;
        }
        if age == 160 {
            self.deficit = sold;
        }
        if v.session_end {
            return v.resting.then_some(Action::CancelAll { stock: Some(s) });
        }
        if elapsed <= window {
            if v.resting {
                return (elapsed == window).then_some(Action::CancelAll { stock: Some(s) });
            }
            if v.shares == 0 {
                return None;
            }
            let qty = v.shares.min(CLIP);
            if self.style == Style::Ceiling {
                // Authentic standing supply, cancelled once at the cutoff.
                return (elapsed < window).then(|| Action::limit(s, Side::Sell, c.high, qty));
            }
            let mut price = v.bids.last()?.price;
            // The guarded alternative shares the pace and deadline with
            // Even. Never sell more than 3% below the confirmation close.
            if self.style == Style::Guarded {
                price = price.max((c.price * 97 + 99) / 100);
                if v.bids.first()?.price < price {
                    return None;
                }
            }
            let qty = match self.style {
                Style::Even | Style::Guarded => {
                    let target =
                        (self.cap * i64::from(elapsed) + i64::from(window) - 1) / i64::from(window);
                    (target - sold).min(qty)
                }
                Style::Early => qty,
                Style::Rebound if v.bids.first()?.price >= c.price => qty,
                _ => 0,
            };
            return (qty > 0).then(|| Action::ioc(s, Side::Sell, price, qty));
        }
        if !self.cover || !(161..=self.deadline()).contains(&age) || sold == 0 {
            return None;
        }
        // Same exit in every arm. Finish the equal pace target over 60
        // ticks, then allow 20 ticks for residuals. No invented last fill.
        let target = (self.deficit * i64::from((age - 160).min(60)) + 59) / 60;
        let bought = self.deficit - sold;
        let qty = (target - bought).min(CLIP).min(sold);
        let price = v.asks.last()?.price;
        (qty > 0).then(|| Action::ioc(s, Side::Buy, price, qty))
    }
}

impl Spec {
    fn plans(&self, at: Tick) -> Vec<Plan> {
        let mut plans = vec![Plan::control()];
        for &(time, style, cap, lag) in &self.complete {
            if time == at {
                plans.push(Plan {
                    style,
                    cap,
                    lag,
                    cover: true,
                    extend: true,
                    deficit: 0,
                });
            }
        }
        for &lag in &self.delays {
            plans.push(Plan {
                style: Style::BuyOne,
                lag,
                ..Plan::control()
            });
            for &style in &self.styles {
                for &cap in &self.grid {
                    let plan = Plan {
                        style,
                        cap,
                        lag,
                        cover: true,
                        deficit: 0,
                        extend: false,
                    };
                    plans.push(plan);
                    if self.pair_hold && lag == 0 {
                        plans.push(Plan {
                            cover: false,
                            ..plan
                        });
                    }
                }
            }
        }
        // A trailing zero-dose control catches state leaking out of earlier trials.
        plans.push(Plan::control());
        plans
    }
}

// Exact comparison including both identities and order of fills. Signed
// shares are positive for a resting bid, as in the prior liquidity audit.
struct Reference {
    files: Vec<BufReader<File>>,
    next: Vec<usize>,
}

impl Reference {
    fn open(path: &Path) -> Result<Self> {
        let mut files = Vec::new();
        for i in 1..=5 {
            files.push(BufReader::new(File::open(path.join(format!("S{i}.bin")))?));
        }
        Ok(Self {
            files,
            next: vec![0; 5],
        })
    }

    fn check(&mut self, m: &Shared<'_>, through: Tick, advance: bool) -> Result<()> {
        for (i, lock) in m.markets.iter().enumerate() {
            let b = lock.read();
            let f = &mut self.files[i];
            f.seek(SeekFrom::Start(self.next[i] as u64 * 20))?;
            for e in &b.tape[self.next[i]..] {
                let mut row = [0u8; 20];
                f.read_exact(&mut row)?;
                let fields = std::array::from_fn::<_, 5, _>(|k| {
                    u32::from_le_bytes(row[k * 4..k * 4 + 4].try_into().unwrap())
                });
                let signed = if e.aggressor == Side::Sell {
                    e.qty
                } else {
                    -e.qty
                };
                ensure!(
                    fields
                        == [
                            e.tick,
                            e.taker,
                            e.maker,
                            u32::try_from(e.price)?,
                            i32::try_from(signed)? as u32
                        ],
                    "S{} mismatch at {}, received {:?}, expected {:?}",
                    i + 1,
                    e.tick,
                    e,
                    fields
                );
            }
            let mut t = [0; 4];
            f.read_exact(&mut t)?;
            ensure!(
                u32::from_le_bytes(t) > through,
                "S{} missing a trade at/before {}",
                i + 1,
                through
            );
            if advance {
                self.next[i] = b.tape.len();
            }
        }
        Ok(())
    }
}

// Record only what was visible when the order was chosen. The independent
// tape, with counterparties, is read after the last tick of each trial.
fn bid_trace(age: Tick, v: &View, order: Option<&Action>) -> [i64; 9] {
    let (limit, qty) = match order {
        Some(Action::Limit {
            price,
            qty,
            side: Side::Sell,
            ..
        }) => (*price, *qty),
        _ => (0, 0),
    };
    [
        i64::from(age),
        v.shares,
        v.bids.first().map_or(0, |b| b.price),
        v.bids.first().map_or(0, |b| b.qty),
        v.bids.get(1).map_or(0, |b| b.price),
        v.bids.get(1).map_or(0, |b| b.qty),
        limit,
        qty,
        i64::from(v.session_end),
    ]
}

fn trial_prints(m: &Shared<'_>, c: Case) -> Vec<[i64; 5]> {
    let book = m.markets[c.stock].read();
    let start = book.tape.partition_point(|f| f.tick <= c.at);
    book.tape[start..]
        .iter()
        .map(|f| {
            [
                i64::from(open_clock(f.tick) - open_clock(c.at)),
                f.price,
                if f.aggressor == Side::Buy {
                    f.qty
                } else {
                    -f.qty
                },
                i64::from(f.taker),
                i64::from(f.maker),
            ]
        })
        .collect()
}

fn summarize(
    m: &Shared<'_>,
    c: Case,
    plans: &[Plan],
    window: Tick,
    horizon: Tick,
) -> Result<serde_json::Value> {
    let mut plan = plans[0];
    plan.cap = plans.iter().map(|p| p.cap).sum();
    plan.deficit = plans.iter().map(|p| p.deficit).sum();
    let book = m.markets[c.stock].read();
    let start = book.tape.partition_point(|f| f.tick <= c.at);
    let tape = &book.tape[start..];
    let mut bars = vec![[0i64; 12]; (horizon / 5) as usize];
    let mut direct = [0i64; 3];
    for &TapeEntry {
        tick,
        price,
        qty,
        aggressor,
        taker,
        maker,
    } in tape
    {
        ensure!(tick % 1200 < 960);
        let b = &mut bars[((open_clock(tick) - open_clock(c.at) - 1) / 5) as usize];
        if b[4] == 0 {
            b[0] = price;
            b[2] = price;
        }
        b[1] = b[1].max(price);
        b[2] = b[2].min(price);
        b[3] = price;
        b[4] += qty;
        let (buy, sell) = if aggressor == Side::Buy {
            (taker, maker)
        } else {
            (maker, taker)
        };
        ensure!(
            buy < ORIGINAL as u32 || sell < ORIGINAL as u32,
            "cross between trial accounts"
        );
        for (actor, change) in [(buy, qty), (sell, -qty)] {
            if actor >= 804 {
                b[(actor - 804).min(3) as usize + 5] += change;
            }
        }
        if sell >= ORIGINAL as u32 && (804..807).contains(&buy) {
            direct[(buy - 804) as usize] += qty;
        }
        if taker < ORIGINAL as u32 && maker < ORIGINAL as u32 {
            b[if aggressor == Side::Buy { 9 } else { 10 }] += qty;
        }
        b[11] += price * qty;
    }
    let (mut sold, mut bought, mut proceeds, mut spent, mut fees, mut passive) = (0, 0, 0, 0, 0, 0);
    let mut fills = Vec::new();
    let mut receipts = Vec::new();
    let mut cash_change = 0;
    let mut orders = 0;
    let mut positions = Vec::new();
    ensure!(m.n_accounts() == ORIGINAL + plans.len());
    for (i, desk) in plans.iter().enumerate() {
        let a = m.accounts[ORIGINAL + i].lock();
        let mut delta = 0;
        let mut charges = 0;
        let (mut sales, mut purchases) = (0, 0);
        for f in &a.inbox.fills {
            let q = if f.side == Side::Buy {
                purchases += f.qty;
                f.qty
            } else {
                sales += f.qty;
                -f.qty
            };
            delta -= q * f.price + f.fee;
            charges += f.fee;
        }
        ensure!(a.cash - CASH == delta && a.stats.trade_fees == charges);
        ensure!(a.shares[c.stock] == desk.cap - sales + purchases);
        ensure!(sales == desk.deficit && sales <= desk.cap);
        ensure!(a.stats.trades == a.inbox.fills.len() as u64);
        positions.push([sales, purchases, delta]);
        cash_change += delta;
        orders += a.stats.orders;
        receipts.extend_from_slice(&a.inbox.fills);
    }
    receipts.sort_by_key(|f| f.tick);
    for f in &receipts {
        let age = open_clock(f.tick) - open_clock(c.at);
        let signed = if f.side == Side::Sell {
            ensure!(age > plan.lag && age <= plan.lag + window && bought == 0);
            sold += f.qty;
            proceeds += f.price * f.qty;
            if f.maker {
                passive += f.qty;
            }
            -f.qty
        } else {
            ensure!(
                (plan.cover && (161..=plan.deadline()).contains(&age))
                    || (plan.style == Style::BuyOne && age == plan.lag + 1)
            );
            bought += f.qty;
            spent += f.price * f.qty;
            f.qty
        };
        fees += f.fee;
        fills.push([i64::from(age), f.price, signed, f.fee, i64::from(f.maker)]);
    }
    ensure!(
        sold == plan.deficit
            && sold <= plan.cap
            && (bought <= sold || (plan.style == Style::BuyOne && bought == 1))
    );
    ensure!(cash_change == proceeds - spent - fees);
    ensure!(bars.iter().map(|b| b[8]).sum::<i64>() == bought - sold);
    Ok(json!({
        "case":c,"plan":plan,"sold":sold,"bought":bought,"proceeds":proceeds,"spent":spent,
        "fees":fees,"cash_change":cash_change,"passive":passive,"direct":direct,
        "bars":bars,"fills":fills,"orders":orders,"positions":positions,
    }))
}

/// Run each order restriction between two independent unmodified paths.
/// No trial inventory or orders, even when the intervention starts mid-bar.
fn idle_probes(probes: &[Probe]) -> Vec<Fork<Plan>> {
    let control = || Fork {
        shares: 0,
        desks: vec![Plan::control()],
        pause: None,
        mute: None,
    };
    let mut paths = vec![control()];
    paths.extend(probes.iter().map(|x| Fork {
        pause: x.pause.clone(),
        mute: x.mute.clone(),
        ..control()
    }));
    paths.push(control());
    paths
}

pub fn run(
    shared: &mut Shared<'_>,
    roster: &Roster,
    charts: &bots::dividend_lab::styles::Charts,
    path: &Path,
    dir: &Path,
    seed: u64,
) -> Result<()> {
    let spec: Spec = serde_json::from_reader(File::open(path)?)?;
    ensure!(shared.n_accounts() == ORIGINAL && shared.cfg.ticks == 600_000 && seed == 569_999_045);
    for (i, name) in ["fund_tide", "fund_north", "fund_south"].iter().enumerate() {
        ensure!(shared.accounts[i + 804].lock().strategy == *name);
    }
    ensure!(matches!(spec.window, 40 | 80));
    let desks = if spec.two_desks { 2 } else { 1 };
    let continuous = spec.two_desks || spec.continuous_cover;
    ensure!(
        !spec.trace || desks == 1,
        "bid trace needs one trial seller"
    );
    ensure!(!continuous || (spec.horizon >= 560 && spec.complete.is_empty()));
    ensure!(!spec.cases.is_empty() && spec.cases.windows(2).all(|p| p[0].at < p[1].at));
    ensure!(spec.delays.iter().all(|&d| d <= 20));
    ensure!((320..=2000).contains(&spec.horizon) && spec.horizon.is_multiple_of(5));
    ensure!(spec
        .grid
        .iter()
        .all(|&q| q % desks == 0
            && (1..=3000.min(CLIP * i64::from(spec.window))).contains(&(q / desks))));
    ensure!(!spec.styles.contains(&Style::Control) && !spec.styles.contains(&Style::BuyOne));
    let inspect = !spec.probes.is_empty();
    let support = !spec.pauses.is_empty() || inspect;
    let idle = inspect && spec.probes.iter().all(|x| x.sell_ticks == 0);
    let mut trace_ticks = 160;
    if support {
        ensure!(
            spec.trace && !continuous && !spec.pair_hold && spec.complete.is_empty(),
            "order restrictions require a traced, unhedged trial"
        );
        if idle {
            ensure!(
                spec.pauses.is_empty()
                    && spec.grid.is_empty()
                    && spec.delays.is_empty()
                    && spec.styles.is_empty(),
                "idle probes cannot add supply"
            );
            for x in &spec.probes {
                ensure!(
                    x.pause.is_some() || x.mute.is_some(),
                    "unrestricted idle probe"
                );
                if let Some(p) = &x.mute {
                    ensure!(
                        !p.styles.is_empty()
                            && p.start > 0
                            && p.start <= p.end
                            && p.end <= spec.horizon
                    );
                    if let Some(follow) = &p.follow {
                        ensure!(
                            p.end < follow.start
                                && follow.start <= follow.end
                                && follow.end <= spec.horizon
                        );
                        // Include recovery after the second pause for inventory reconciliation.
                        trace_ticks = spec.horizon;
                    } else {
                        trace_ticks = trace_ticks.max(p.end);
                    }
                }
            }
        } else {
            ensure!(
                spec.grid.len() == 1 && spec.delays == [0] && spec.styles == [Style::Even],
                "fund demand study requires one immediate unhedged seller"
            );
        }
        if inspect && !idle {
            ensure!(spec.pauses.is_empty() && spec.grid[0] % i64::from(spec.window) == 0);
            let rate = spec.grid[0] / i64::from(spec.window);
            for x in &spec.probes {
                ensure!((1..160).contains(&x.sell_ticks) && rate * i64::from(x.sell_ticks) <= 3000);
                if let Some(p) = &x.mute {
                    ensure!(
                        p.follow.is_none()
                            && !p.styles.is_empty()
                            && p.start > 0
                            && p.start <= p.end
                            && p.end <= 160
                    );
                }
            }
        }
        for p in spec
            .pauses
            .iter()
            .chain(spec.probes.iter().filter_map(|x| x.pause.as_ref()))
        {
            ensure!(
                p.accounts.start >= 804 && !p.accounts.is_empty() && p.accounts.end <= ORIGINAL
            );
            ensure!(p.start > 0 && p.start <= p.end && p.end <= spec.horizon);
        }
    }
    if !spec.complete.is_empty() {
        ensure!(
            spec.grid.is_empty()
                && spec.delays.is_empty()
                && spec.styles.is_empty()
                && !spec.pair_hold
                && spec.horizon >= 560,
            "completion must be separate"
        );
        for &(time, style, cap, lag) in &spec.complete {
            ensure!(
                spec.cases.iter().any(|c| c.at == time)
                    && !matches!(style, Style::Control | Style::BuyOne)
                    && (1..=3000.min(CLIP * i64::from(spec.window))).contains(&cap)
                    && lag <= 20
            );
        }
    }
    for c in &spec.cases {
        ensure!(
            c.stock < 5
                && c.at % 5 == 4
                && c.price > 0
                && c.high >= c.price
                && c.at < 495 * 1200
                && c.at % 1200 < 960
                && later(c.at, spec.horizon) < 495 * 1200,
            "invalid case T{}",
            c.at
        );
    }
    let duration = |p: &Plan| {
        if inspect && !idle && p.cap > 0 {
            (p.cap * i64::from(spec.window) / spec.grid[0]) as Tick
        } else {
            spec.window
        }
    };
    let mut reference = Reference::open(&spec.reference)?;
    std::fs::copy(path, dir.join("plan.json"))?;
    let t = Instant::now();
    let mut run = Replay::new(shared)?;
    let mut out = BufWriter::new(File::create(dir.join("results.jsonl"))?);
    let mut count = 0;
    let mut controls = 0;
    for &c in &spec.cases {
        run.through(c.at)?;
        reference.check(run.market(), c.at, true)?;
        ensure!(
            run.market().markets[c.stock].read().last == c.price,
            "wrong start T{}",
            c.at
        );
        let reset_shifts = roster.checkpoint();
        let reset_charts = charts.checkpoint();
        let restore = || {
            reset_shifts();
            reset_charts();
        };
        let spec_trial = Trial {
            stock: c.stock,
            cash: CASH,
            length: spec.horizon,
            clip: CLIP,
            seller_ticks: if inspect {
                trace_ticks
            } else if support {
                spec.window + 40
            } else {
                0
            },
            trace_book: inspect,
        };
        let mut plans: Vec<_> = if idle {
            idle_probes(&spec.probes)
        } else if support {
            let fork = |plan: Plan, pause| Fork {
                shares: plan.cap,
                desks: vec![plan],
                pause,
                mute: None,
            };
            let seller = Plan {
                style: Style::Even,
                cap: spec.grid[0],
                ..Plan::control()
            };
            let mut paths = vec![fork(Plan::control(), None), fork(seller, None)];
            for p in &spec.pauses {
                if p.start == 1 {
                    paths.push(fork(Plan::control(), Some(p.clone())));
                }
                paths.push(fork(seller, Some(p.clone())));
            }
            for x in &spec.probes {
                let cap = spec.grid[0] / i64::from(spec.window) * i64::from(x.sell_ticks);
                let mut arm = fork(Plan { cap, ..seller }, x.pause.clone());
                arm.mute = x.mute.clone();
                paths.push(arm);
            }
            paths.push(fork(Plan::control(), None));
            paths
        } else {
            spec.plans(c.at)
                .into_iter()
                .map(|mut p| {
                    let count = if p.style == Style::BuyOne { 1 } else { desks };
                    p.cap /= count;
                    p.extend |= continuous;
                    Fork {
                        shares: p.cap,
                        desks: vec![p; count as usize],
                        pause: None,
                        mute: None,
                    }
                })
                .collect()
        };
        let mut prior = None;
        let bids = std::cell::RefCell::new(Vec::new());
        run.trials(
            &spec_trial,
            &mut plans,
            restore,
            |p, age, view| {
                let window = duration(p);
                let action = p.action(c, window, age, view);
                if spec.trace && p.cap > 0 && age > p.lag && age <= p.lag + window {
                    bids.borrow_mut()
                        .push(bid_trace(age, view, action.as_ref()));
                }
                action
            },
            |fork, market, log| {
                let desks = &fork.desks;
                let p = desks[0];
                if p.style == Style::Control && fork.pause.is_none() && fork.mute.is_none() {
                    reference.check(market, later(c.at, spec.horizon), false)?;
                    controls += 1;
                }
                let mut row = summarize(market, c, desks, duration(&p), spec.horizon)?;
                if spec.trace {
                    row["bids"] = serde_json::to_value(bids.take())?;
                    row["prints"] = serde_json::to_value(trial_prints(market, c))?;
                }
                if support {
                    if inspect {
                        row["mute"] = serde_json::to_value(&fork.mute)?;
                    }
                    row["pause"] = serde_json::to_value(&fork.pause)?;
                    row["support"] = serde_json::to_value(log)?;
                } else if p.cover && spec.pair_hold && p.lag == 0 {
                    prior = Some(row["bars"].as_array().unwrap()[..32].to_vec());
                } else if p.cap > 0 && !p.cover {
                    ensure!(
                        prior.take().context("missing matched exit")?
                            == row["bars"].as_array().unwrap()[..32]
                    );
                }
                serde_json::to_writer(&mut out, &row)?;
                writeln!(out)?;
                count += 1;
                Ok(())
            },
        )?;
        out.flush()?;
        eprintln!(
            "S{} T{}: {} trials complete, {:.1}s",
            c.stock + 1,
            c.at,
            count,
            t.elapsed().as_secs_f64()
        );
    }
    let end = later(spec.cases.last().unwrap().at, spec.horizon);
    run.through(end)?;
    reference.check(run.market(), end, true)?;
    let result = json!({"seed":seed,"accounts":ORIGINAL,"clip":CLIP,"reserve":CASH,
        "trials":count,"controls":controls,"reference_matches":reference.next,"through":end,
        "audits":run.market().audits.load(std::sync::atomic::Ordering::Relaxed),
        "seconds":t.elapsed().as_secs_f64()});
    serde_json::to_writer_pretty(File::create(dir.join("verified.json"))?, &result)?;
    println!("{result}");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use bot_api::{Level, Tif};

    const CASE: Case = Case {
        stock: 0,
        at: 124,
        price: 1000,
        high: 1012,
    };

    fn desk(shares: Qty) -> View {
        View {
            last: 1000,
            bids: vec![
                Level {
                    price: 998,
                    qty: 30,
                },
                Level {
                    price: 996,
                    qty: 100,
                },
            ],
            asks: vec![Level {
                price: 1003,
                qty: 100,
            }],
            cash: CASH,
            shares,
            resting: false,
            session_end: false,
        }
    }
    fn plan(style: Style) -> Plan {
        Plan {
            style,
            cap: 120,
            cover: true,
            extend: false,
            lag: 2,
            deficit: 0,
        }
    }

    #[test]
    fn idle_interventions_keep_the_tape_controls_and_submit_nothing() {
        let probe = Probe {
            sell_ticks: 0,
            pause: None,
            mute: Some(OrderPause {
                styles: vec!["rotation".to_string()],
                side: Side::Buy,
                start: 4,
                end: 12,
                follow: None,
            }),
        };
        let paths = idle_probes(&[probe]);
        assert_eq!(paths.len(), 3);
        assert!(paths[0].mute.is_none() && paths[2].mute.is_none());
        assert_eq!(paths[1].mute.as_ref().unwrap().start, 4);
        for path in paths {
            assert_eq!(path.shares, 0);
            let mut p = path.desks[0];
            assert_eq!(p.cap, 0);
            for t in 1..=320 {
                assert!(p.action(CASE, 80, t, &desk(0)).is_none());
            }
        }
    }

    #[test]
    fn no_short_or_lookahead_and_timing_uses_open_ticks() {
        assert_eq!(later(959, 1), 1200);
        for t in [9, 954, 959, 1200, 238529, 433974] {
            for length in [1, 5, 40, 160, 240, 320, 1600] {
                let end = later(t, length);
                assert_eq!(open_clock(end) - open_clock(t), length);
                assert!(end % 1200 < 960);
            }
        }
        for style in [
            Style::Even,
            Style::Early,
            Style::Rebound,
            Style::Ceiling,
            Style::Guarded,
        ] {
            let mut p = plan(style);
            assert!(p.action(CASE, 40, 2, &desk(120)).is_none());
            assert!(p.action(CASE, 40, 3, &desk(0)).is_none());
            assert!(p.action(CASE, 40, 43, &desk(120)).is_none());
            assert!(p.action(CASE, 40, 159, &desk(0)).is_none());
        }
        let mut p = plan(Style::Even);
        assert!(matches!(
            p.action(CASE, 40, 3, &desk(120)),
            Some(Action::Limit {
                side: Side::Sell,
                qty: 3,
                price: 996,
                tif: Tif::Ioc,
                ..
            })
        ));
        assert!(matches!(
            p.action(CASE, 40, 4, &desk(119)),
            Some(Action::Limit {
                side: Side::Sell,
                qty: 5,
                ..
            })
        ));
        assert!(matches!(
            p.action(CASE, 40, 42, &desk(110)),
            Some(Action::Limit {
                side: Side::Sell,
                qty: 40,
                ..
            })
        ));
        let mut p = plan(Style::Early);
        assert!(matches!(
            p.action(CASE, 40, 3, &desk(7)),
            Some(Action::Limit {
                side: Side::Sell,
                qty: 7,
                ..
            })
        ));
    }

    #[test]
    fn bid_trace_identifies_an_unplaced_order_without_inventing_a_trade() {
        let mut v = desk(151);
        v.bids[0] = Level {
            price: 970,
            qty: 17,
        };
        v.bids[1] = Level {
            price: 968,
            qty: 16,
        };
        let mut p = Plan {
            lag: 0,
            cap: 1600,
            ..plan(Style::Guarded)
        };
        let c = Case {
            price: 1001,
            ..CASE
        };
        let abstain = p.action(c, 80, 74, &v);
        assert_eq!(
            bid_trace(74, &v, abstain.as_ref()),
            [74, 151, 970, 17, 968, 16, 0, 0, 0]
        );
        v.bids[0].price = 972;
        let resume = p.action(c, 80, 75, &v);
        assert_eq!(
            bid_trace(75, &v, resume.as_ref()),
            [75, 151, 972, 17, 968, 16, 971, 40, 0]
        );
    }

    #[test]
    fn protected_inventory_waits_for_a_real_bid_and_rounds_up() {
        let mut p = plan(Style::Guarded);
        let mut v = desk(p.cap);
        let c = Case {
            price: 1001,
            ..CASE
        };
        v.bids[0].price = 970;
        v.bids[1].price = 960;
        assert!(p.action(c, 40, 3, &v).is_none());
        v.bids[0].price = 971;
        assert!(matches!(
            p.action(c, 40, 4, &v),
            Some(Action::Limit {
                price: 971,
                qty: 6,
                side: Side::Sell,
                tif: Tif::Ioc,
                ..
            })
        ));
        assert!(matches!(
            p.action(c, 40, 5, &desk(120)),
            Some(Action::Limit {
                price: 996,
                qty: 9,
                ..
            })
        ));
    }

    #[test]
    fn condition_and_passive_cutoff() {
        let mut v = desk(120);
        let mut p = plan(Style::Rebound);
        assert!(p.action(CASE, 40, 3, &v).is_none());
        v.bids[0].price = CASE.price;
        assert!(matches!(
            p.action(CASE, 40, 4, &v),
            Some(Action::Limit { qty: 40, .. })
        ));
        let mut p = plan(Style::Ceiling);
        assert!(matches!(
            p.action(CASE, 40, 3, &v),
            Some(Action::Limit {
                side: Side::Sell,
                price: 1012,
                tif: Tif::Gtc,
                ..
            })
        ));
        v.resting = true;
        assert!(p.action(CASE, 40, 4, &v).is_none());
        assert!(matches!(
            p.action(CASE, 40, 42, &v),
            Some(Action::CancelAll { .. })
        ));
        v.session_end = true;
        assert!(matches!(
            p.action(CASE, 40, 7, &v),
            Some(Action::CancelAll { .. })
        ));
        v.resting = false;
        assert!(p.action(CASE, 40, 7, &v).is_none());
    }

    #[test]
    fn cover_only_real_fills_and_stop_even_if_incomplete() {
        for cover in [true, false] {
            let mut p = Plan {
                cover,
                ..plan(Style::Early)
            };
            assert!(p.action(CASE, 40, 160, &desk(59)).is_none());
            assert_eq!(p.deficit, 61);
            let first = p.action(CASE, 40, 161, &desk(59));
            assert_eq!(first.is_some(), cover);
            if cover {
                assert!(matches!(
                    first,
                    Some(Action::Limit {
                        side: Side::Buy,
                        qty: 2,
                        price: 1003,
                        ..
                    })
                ));
                assert!(matches!(
                    p.action(CASE, 40, 240, &desk(119)),
                    Some(Action::Limit {
                        side: Side::Buy,
                        qty: 1,
                        ..
                    })
                ));
            }
            assert!(p.action(CASE, 40, 240, &desk(120)).is_none());
            assert!(p.action(CASE, 40, 241, &desk(113)).is_none());
            p.extend = true;
            assert_eq!(p.action(CASE, 40, 241, &desk(113)).is_some(), cover);
            assert!(p.action(CASE, 40, 561, &desk(113)).is_none());
        }
    }
}
