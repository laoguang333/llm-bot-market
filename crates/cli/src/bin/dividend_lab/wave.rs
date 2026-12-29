//! Matched experiments on the current five-stock calendar. Audit builds only.
use anyhow::{ensure, Result};
use bot_api::{Action, Rules, Side, Tick};
use bots::dividend_lab::{five::Roster, styles::Charts};
use market::{
    book::TapeEntry,
    engine::{
        branch::{Fork, Replay, Trial, View},
        Shared,
    },
};
use serde::Deserialize;
use serde_json::json;
use std::{
    fs::{self, File},
    io::{BufWriter, Write},
    path::{Path, PathBuf},
    time::Instant,
};

const CASH: i64 = 18_000_000;
const CLIP: i64 = 40;
const PUSH: Tick = 120;
const EXIT: Tick = 180;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Plan {
    seed: u64,
    through: Tick,
    #[serde(default)]
    experiment: Option<Experiment>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Experiment {
    reference: PathBuf,
    wait: Tick,
    // Zero slope means constant participation in time, otherwise pause ahead of schedule.
    arms: Vec<[i64; 2]>,
    cases: Vec<(Tick, usize, i64)>,
}

fn row(e: &TapeEntry) -> [i64; 5] {
    [
        e.tick.into(),
        e.price,
        if e.aggressor == Side::Buy {
            e.qty
        } else {
            -e.qty
        },
        e.taker.into(),
        e.maker.into(),
    ]
}

fn clock(t: Tick) -> Tick {
    t / 1200 * 1080 + (t % 1200).min(1080)
}

fn later(t: Tick, length: Tick) -> Tick {
    let x = clock(t) + length;
    x / 1080 * 1200 + x % 1080
}

struct Reference {
    bytes: Vec<u8>,
    checked: usize,
}
impl Reference {
    fn check(&mut self, tape: &[TapeEntry], end: Tick, advance: bool) -> Result<()> {
        let n = tape.len();
        ensure!(self.checked <= n && self.bytes.len() >= 40 * n);
        for (e, raw) in tape[self.checked..]
            .iter()
            .zip(self.bytes[self.checked * 40..].chunks_exact(40))
        {
            ensure!(
                e.tick <= end
                    && row(e)
                        .iter()
                        .zip(raw.chunks_exact(8))
                        .all(|(v, b)| v.to_le_bytes() == b),
                "reference mismatch at {}",
                e.tick
            );
        }
        if self.bytes.len() > n * 40 {
            ensure!(
                i64::from_le_bytes(self.bytes[n * 40..n * 40 + 8].try_into()?) > i64::from(end),
                "missing executions"
            );
        }
        if advance {
            self.checked = n;
        }
        Ok(())
    }
}
fn verify(refs: &mut [Reference], m: &Shared<'_>, end: Tick, advance: bool) -> Result<()> {
    for (r, b) in refs.iter_mut().zip(&m.markets) {
        r.check(&b.read().tape, end, advance)?;
    }
    Ok(())
}

struct Desk {
    clip: i64,
    qty: i64,
    slope: i64,
    entered: i64,
    orders: Vec<[i64; 5]>,
}

impl Desk {
    fn action(
        &mut self,
        stock: usize,
        p: i64,
        inventory: i64,
        wait: Tick,
        age: Tick,
        v: &View,
        rules: &Rules,
    ) -> Option<Action> {
        let net = v.shares - inventory;
        let d = self.qty.signum();
        if age == PUSH + 1 {
            self.entered = net;
        }
        if d == 0 || v.session_end {
            return None;
        }
        let (sign, need) = if age <= PUSH {
            // The schedule controls order eligibility only. It never sets a trade price.
            if self.slope > 0
                && d * (v.last - p) * 10000 * i64::from(PUSH) >= p * self.slope * i64::from(age)
            {
                return None;
            }
            (
                d,
                self.qty.abs() * i64::from(age) / i64::from(PUSH) - d * net,
            )
        } else if age > PUSH + wait {
            let allowed = self.entered.abs() * i64::from(age - PUSH - wait) / i64::from(EXIT);
            (-d, allowed - (self.entered - net) * d)
        } else {
            return None;
        };
        let (side, price, available) = if sign > 0 {
            let px = v.asks.last()?.price;
            (Side::Buy, px, v.cash / rules.buy_reserve_per_share(px))
        } else {
            (Side::Sell, v.bids.last()?.price, v.shares)
        };
        let q = need.min(available).min(self.clip);
        if q <= 0 {
            return None;
        }
        self.orders.push([age.into(), v.last, price, q * sign, net]);
        Some(Action::ioc(stock, side, price, q))
    }
}

fn experiment(
    replay: &mut Replay<'_, '_>,
    roster: &Roster,
    charts: &Charts,
    x: Experiment,
    dir: &Path,
    through: Tick,
    seed: u64,
) -> Result<usize> {
    let n = replay.market().n_accounts();
    // Scale only the supplemental seat. The two public levels and all original
    // exchange and participant limits are unchanged.
    let scale = match n {
        807 => 1,
        4007 => 5,
        _ => anyhow::bail!("wave trials use 800 or 4000 ordinary participants"),
    };
    let clip = CLIP * scale;
    let limit = clip * i64::from(PUSH);
    let initial_cash = CASH * scale;
    let rules = replay.market().rules.clone();
    ensure!(rules.book_depth == 2 && (1..=5400).contains(&x.wait));
    let length = PUSH + x.wait + EXIT;
    let info: serde_json::Value =
        serde_json::from_reader(File::open(x.reference.join("verified.json"))?)?;
    ensure!(
        info["seed"] == seed
            && info["through"] == through
            && info["accounts"] == n
            && info["cases"] == serde_json::Value::Null
    );
    let mut refs = Vec::new();
    for i in 0..5 {
        let bytes = fs::read(x.reference.join(format!("{i}.bin")))?;
        ensure!(bytes.len() % 40 == 0);
        refs.push(Reference { bytes, checked: 0 });
    }
    ensure!(
        !x.cases.is_empty()
            && x.cases
                .windows(2)
                .all(|w| (w[0].0, w[0].1) < (w[1].0, w[1].1))
    );
    ensure!(
        !x.arms.is_empty()
            && x.arms
                .iter()
                .all(|&[q, s]| (-limit..=limit).contains(&q) && q != 0 && (0..=5000).contains(&s))
    );
    let inventory = x.arms.iter().map(|a| a[0].abs()).max().unwrap();
    let mut out = BufWriter::new(File::create(dir.join("paths.jsonl"))?);
    let start = Instant::now();
    for (k, &(at, stock, p)) in x.cases.iter().enumerate() {
        ensure!(
            stock < 5
                && at < through
                && at % 1200 + PUSH < 1079
                && later(at, length) <= through
                && p > 0
        );
        replay.through(at)?;
        verify(&mut refs, replay.market(), at, true)?;
        ensure!(replay.market().markets[stock].read().last == p);
        let shifts = roster.checkpoint();
        let chart = charts.checkpoint();
        let mut forks: Vec<_> = x
            .arms
            .iter()
            .copied()
            .chain([[0, 0]])
            .map(|[qty, slope]| Fork {
                shares: inventory,
                desks: vec![Desk {
                    clip,
                    qty,
                    slope,
                    entered: 0,
                    orders: vec![],
                }],
                pause: None,
                mute: None,
            })
            .collect();
        let trial = Trial {
            stock,
            cash: initial_cash,
            length,
            clip,
            seller_ticks: 0,
            trace_book: false,
        };
        replay.trials(
            &trial,
            &mut forks,
            || {
                shifts();
                chart();
            },
            |desk, age, v| desk.action(stock, p, inventory, x.wait, age, v, &rules),
            |f, m, _| {
                let desk = &f.desks[0];
                if desk.qty == 0 {
                    verify(&mut refs, m, later(at, length), false)?;
                }
                let b = m.markets[stock].read();
                let a = m.accounts[n].lock();
                let mut receipts = a.inbox.fills.iter();
                let (mut cash, mut net, mut fees) = (0, 0, 0);
                let mut tape = vec![];
                for e in &b.tape[b.tape.partition_point(|e| e.tick <= at)..] {
                    let age = clock(e.tick) - clock(at);
                    ensure!(
                        (1..=length).contains(&age)
                            && e.tick % 1200 < 1080
                            && (e.maker as usize) < n
                    );
                    let mut r = row(e);
                    r[0] = age.into();
                    if e.taker as usize == n {
                        let fill = receipts
                            .next()
                            .ok_or_else(|| anyhow::anyhow!("missing receipt"))?;
                        ensure!(
                            !fill.maker
                                && fill.tick == e.tick
                                && fill.qty == e.qty
                                && fill.side == e.aggressor
                                && fill.price == e.price
                                && fill.fee == rules.fill_fee(e.price, e.qty)
                        );
                        ensure!(if age <= PUSH {
                            r[2].signum() == desk.qty.signum()
                        } else {
                            age > PUSH + x.wait && r[2].signum() == -desk.qty.signum()
                        });
                        cash -= r[2] * e.price + fill.fee;
                        net += r[2];
                        fees += fill.fee;
                        ensure!((0..=desk.qty.abs()).contains(&(net * desk.qty.signum())));
                    }
                    tape.push(r);
                }
                ensure!(
                    receipts.next().is_none()
                        && a.cash - initial_cash == cash
                        && a.shares[stock] - inventory == net
                        && a.stats.trade_fees == fees
                        && a.stats.orders == desk.orders.len() as u64
                );
                let record = json!({
                    "case": [at, stock, p], "arm": [desk.qty, desk.slope],
                    "inventory": inventory, "cash": cash, "net": net, "fees": fees,
                    "orders": desk.orders, "tape": tape
                });
                serde_json::to_writer(&mut out, &record)?;
                writeln!(out)?;
                Ok(())
            },
        )?;
        out.flush()?;
        eprintln!(
            "{}/{} {:.1}s",
            k + 1,
            x.cases.len(),
            start.elapsed().as_secs_f64()
        );
    }
    let end = later(x.cases.last().unwrap().0, length);
    replay.through(end)?;
    verify(&mut refs, replay.market(), end, true)?;
    Ok(x.cases.len())
}

pub fn run(
    shared: &mut Shared<'_>,
    roster: &Roster,
    charts: &Charts,
    path: &Path,
    dir: &Path,
    seed: u64,
) -> Result<()> {
    let plan: Plan = serde_json::from_reader(File::open(path)?)?;
    ensure!(plan.seed == seed && shared.cfg.ticks == 600_000 && plan.through < 495 * 1200);
    std::fs::copy(path, dir.join("plan.json"))?;
    let start = Instant::now();
    let mut replay = Replay::new(shared)?;
    let cases = if let Some(x) = plan.experiment {
        Some(experiment(
            &mut replay,
            roster,
            charts,
            x,
            dir,
            plan.through,
            seed,
        )?)
    } else {
        replay.through(plan.through)?;
        for (i, b) in replay.market().markets.iter().enumerate() {
            let mut out = BufWriter::new(File::create(dir.join(format!("{i}.bin")))?);
            for e in &b.read().tape {
                for v in row(e) {
                    out.write_all(&v.to_le_bytes())?;
                }
            }
            out.flush()?;
        }
        None
    };
    let info = json!({"cases":cases,"seed":seed,"accounts":replay.market().n_accounts(),"through":plan.through,"seconds":start.elapsed().as_secs_f64()});
    serde_json::to_writer(File::create(dir.join("verified.json"))?, &info)?;
    println!("{info}");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn session_boundaries_do_not_consume_trading_time() {
        assert_eq!(later(1079, 1), 1200);
        for t in [0, 239, 1079, 1200, 23359] {
            for length in [1, PUSH, 900, 1080, 2160] {
                assert_eq!(clock(later(t, length)) - clock(t), length);
            }
        }
    }

    #[test]
    fn idle_control_requires_exact_fills_and_matching_participants() {
        let mut e = TapeEntry {
            tick: 7,
            price: 1201,
            qty: 4,
            taker: 12,
            maker: 3,
            aggressor: Side::Sell,
        };
        let mut r = Reference {
            bytes: row(&e).into_iter().flat_map(i64::to_le_bytes).collect(),
            checked: 0,
        };
        r.check(&[], 6, true).unwrap();
        assert!(r.check(&[], 7, false).is_err());
        r.check(std::slice::from_ref(&e), 7, false).unwrap();
        assert_eq!(r.checked, 0);
        e.maker = 5;
        assert!(r.check(&[e], 7, false).is_err());
    }
}
