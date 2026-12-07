//! One L1 event per step. A generated flow packet represents several market
//! participants. Raw price units and signed lots, no spot principal exchange.
#[path = "neural/model.rs"]
mod model;
use anyhow::{ensure, Result};
use bot_api::{Side, Side::*};
use market::book::{Resting, StockMarket};
use model::{Model, State};
use rand::{Rng, SeedableRng};
use rand_chacha::ChaCha8Rng;
use serde::{Deserialize, Serialize};
use std::{
    io::{self, BufRead},
    path::Path,
};

const ACCOUNTS: usize = 4000;
const WARM: u32 = 256;
const WINDOW: u32 = 600;
const POST: u32 = 240;
const MARK: i64 = 10000;

#[derive(Deserialize, Serialize, Debug, Clone, Copy)]
#[serde(deny_unknown_fields)]
struct Job {
    seed: u64,
    // Signed target. Negative values start with that many long lots to sell.
    target: i64,
    active: bool,
    #[serde(default)]
    blind: bool,
    #[serde(default)]
    public_only: bool,
    #[serde(default)]
    visible_only: bool,
    #[serde(default = "unit")]
    temperature: f32,
    #[serde(default = "one_step")]
    cadence: u32,
    #[serde(default)]
    trace: bool,
}

fn unit() -> f32 {
    1.
}

fn one_step() -> u32 {
    1
}

struct Venue {
    book: StockMarket,
    id: u64,
    t: u32,
    pos: Vec<i64>,
    basis: Vec<i64>,
    live: Vec<usize>,
    qty: i64,
    clipped: i64,
    refill: i64,
}

impl Venue {
    fn new(q: i64, target: i64) -> Self {
        let mut w = Self {
            book: StockMarket::new(MARK, 1),
            id: 0,
            t: 0,
            pos: vec![0; ACCOUNTS + 1],
            basis: vec![0; ACCOUNTS + 1],
            live: vec![0; ACCOUNTS + 1],
            qty: 0,
            clipped: 0,
            refill: 0,
        };
        if target < 0 {
            w.pos[0] = -target;
            for i in 1..=ACCOUNTS {
                w.pos[i] =
                    target / ACCOUNTS as i64 - i64::from(i as i64 <= -target % ACCOUNTS as i64);
            }
        }
        for i in 0..=ACCOUNTS {
            w.basis[i] = MARK * w.pos[i];
        }
        w.add(1, Buy, MARK, q);
        w.add(2, Sell, MARK + 1, q);
        w
    }
    fn add(&mut self, owner: usize, side: Side, price: i64, qty: i64) {
        if qty == 0 {
            return;
        }
        assert!(owner != 0 && qty > 0 && price > 0);
        self.id += 1;
        self.live[owner] += 1;
        self.book.add(Resting {
            id: self.id,
            account: owner as u32,
            side,
            price,
            qty,
            reserve_per_share: 0,
        });
    }
    fn quote(&self, s: Side) -> (i64, i64) {
        let mut it = self.book.price_levels(s);
        let (p, q, _) = if s == Buy { it.next_back() } else { it.next() }.unwrap();
        (p, q)
    }
    fn take(&mut self, owner: usize, signed: i64) -> i64 {
        if signed == 0 {
            return 0;
        }
        assert_eq!(self.live[owner], 0);
        let side = if signed > 0 { Buy } else { Sell };
        let limit = self.book.best(side.opposite());
        let mut executed = 0;
        for f in self.book.take(
            side,
            limit,
            signed.abs(),
            owner as u32,
            self.t,
            &mut |_, q| q,
        ) {
            let other = f.account as usize;
            assert_ne!(owner, other);
            let n = signed.signum() * f.qty;
            self.pos[owner] += n;
            self.pos[other] -= n;
            self.basis[owner] += f.price * n;
            self.basis[other] -= f.price * n;
            executed += f.qty;
            self.qty += f.qty;
        }
        executed
    }
    fn refresh_owners(&mut self) {
        self.live.fill(0);
        for o in self.book.resting_orders() {
            self.live[o.account as usize] += 1;
        }
    }
    fn free_owner(&self, start: usize) -> usize {
        (0..ACCOUNTS)
            .map(|i| (start - 1 + i) % ACCOUNTS + 1)
            .find(|&i| self.live[i] == 0)
            .expect("no free actor")
    }
    fn cancel_at(&mut self, side: Side, price: i64, mut n: i64) {
        // The feed reports net queue changes, not individual cancels. Attribute
        // removals from the back; an amended residual is still last in line.
        let orders: Vec<_> = self
            .book
            .resting_orders()
            .filter(|o| o.side == side && o.price == price)
            .map(|o| (o.id, o.account))
            .collect();
        for (id, who) in orders.into_iter().rev() {
            if n <= 0 {
                break;
            }
            let q = self.book.cancel(id);
            self.live[who as usize] -= 1;
            if q > n {
                self.add(who as usize, side, price, q - n);
            }
            n -= q;
        }
    }
    fn provide(
        &mut self,
        side: Side,
        old: i64,
        delta: i64,
        shift: i64,
        owner: usize,
        default: i64,
    ) {
        let dir = if side == Buy { 1 } else { -1 };
        let opp = self.book.best(side.opposite());
        if shift < 0 {
            self.cancel_at(side, old, i64::MAX);
            if self.book.best(side).is_none_or(|p| dir * (p - old) < -1) {
                self.add(owner, side, old - dir, delta);
            }
        } else if shift > 0 {
            let price = if opp.is_some_and(|p| dir * (p - old) > 1) {
                old + dir
            } else {
                old
            };
            self.add(owner, side, price, delta);
        } else if delta < 0 {
            self.cancel_at(side, old, -delta);
        } else if delta > 0 {
            self.add(owner, side, old, delta);
        }
        self.reveal(side, old, default, owner);
    }
    fn reveal(&mut self, side: Side, old: i64, q: i64, owner: usize) {
        // Only L1 is observable. Expose a synthetic next level if unobserved.
        let next = if side == Buy { old - 1 } else { old + 1 };
        if self
            .book
            .best(side)
            .is_none_or(|p| if side == Buy { p < next } else { p > next })
        {
            self.add(owner, side, next, q);
            self.refill += 1;
        }
    }
    fn audit(&self) {
        assert_eq!(self.pos.iter().sum::<i64>(), 0);
        assert_eq!(self.basis.iter().sum::<i64>(), 0);
        assert!(self.quote(Buy).0 < self.quote(Sell).0);
    }
    fn update_quotes(
        &mut self,
        old: [i64; 2],
        packet: model::Action,
        owners: [usize; 2],
        default: i64,
    ) {
        let [bid, ask] = old;
        let [_, db, sb, da, sa] = packet;
        // Restore unchanged queues before improvements. The next deeper level
        // is not free spread if the same packet replenishes the old best.
        if sa < sb {
            self.provide(Sell, ask, da, sa, owners[1], default);
            self.provide(Buy, bid, db, sb, owners[0], default);
        } else {
            let bid_shift = if sa > 0 && sb > 0 && ask - bid == 1 {
                0
            } else {
                sb
            };
            self.provide(Buy, bid, db, bid_shift, owners[0], default);
            self.provide(Sell, ask, da, sa, owners[1], default);
        }
    }
}

#[derive(Serialize)]
struct Row {
    #[serde(flatten)]
    job: Job,
    arrival: f64,
    close: f64,
    after: f64,
    range: i64,
    snap_range: i64,
    volume: i64,
    depth: f64,
    spread: f64,
    mid_moves: f64,
    rv: f64,
    net: i64,
    slip: Option<f64>,
    clipped: i64,
    refills: i64,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    series: Vec<[i64; 3]>,
}

fn feature(b: i64, a: i64, bq: i64, aq: i64, last: i64, flow: i64, dm: i64) -> [f32; 7] {
    [
        (bq as f32).ln_1p(),
        (aq as f32).ln_1p(),
        (bq - aq) as f32 / (bq + aq) as f32,
        (a - b).clamp(1, 10) as f32,
        (2 * last - b - a).clamp(-4, 4) as f32,
        flow.signum() as f32 * (flow.abs() as f32).ln_1p(),
        dm.clamp(-8, 8) as f32,
    ]
}

fn run(m: &Model, job: Job) -> Row {
    let mut w = Venue::new(m.init_depth, job.target);
    let mut rng = ChaCha8Rng::seed_from_u64(job.seed);
    let mut h = State::default();
    let (mut last_mid, mut last_qty) = (2 * MARK + 1, 0);
    let (mut high, mut low, mut arrival, mut close) = (0, i64::MAX, 0., 0.);
    let (mut depth, mut spread, mut moves, mut rv) = (0, 0, 0, 0.);
    let start = w.pos[0];
    let mut series = Vec::new();
    let mut totals = (0, 0, 0);
    let (mut snap_low, mut snap_high) = (0, 0);
    for t in 0..WARM + WINDOW + POST {
        w.t = t;
        let (b, bq) = w.quote(Buy);
        let (a, aq) = w.quote(Sell);
        let mid = b + a;
        if t == WARM {
            w.audit();
            arrival = mid as f64 / 2.;
            low = w.book.last;
            high = low;
            snap_low = low;
            snap_high = high;
            last_qty -= w.qty;
            w.qty = 0;
            w.clipped = 0;
            w.refill = 0;
        }
        if t == WARM + WINDOW {
            close = mid as f64 / 2.;
            totals = (w.qty, w.clipped, w.refill);
            w.audit();
        }
        let rnd: [u64; 6] = rng.gen();
        let account = |n: usize| 1 + (rnd[n] as usize) % ACCOUNTS;
        let during = (WARM..WARM + WINDOW).contains(&t);
        if during && job.active {
            let until = ((t - WARM) / job.cadence + 1) * job.cadence;
            let due =
                job.target * i64::from(until.min(WINDOW)) / i64::from(WINDOW) - (w.pos[0] - start);
            w.take(0, due);
            if due != 0 {
                let (side, old) = if due > 0 { (Sell, a) } else { (Buy, b) };
                w.reveal(side, old, m.init_depth, account(5));
            }
        }
        let (bid, bsize) = w.quote(Buy);
        let (ask, asize) = w.quote(Sell);
        let pressure = (w.qty - last_qty) * if 2 * w.book.last >= last_mid { 1 } else { -1 };
        last_qty = w.qty;
        let x = if job.blind {
            feature(MARK, MARK + 1, m.init_depth, m.init_depth, MARK, 0, 0)
        } else {
            feature(
                bid,
                ask,
                bsize,
                asize,
                w.book.last,
                pressure,
                bid + ask - last_mid,
            )
        };
        m.observe(&mut h, x);
        last_mid = bid + ask;
        w.refresh_owners();
        let taker = w.free_owner(account(0));
        let [q, db, sb, da, sa] = m.decide(
            &h,
            taker,
            (!job.public_only).then(|| {
                [
                    1.,
                    (w.pos[taker] as f32 / m.scale as f32).clamp(-1., 1.),
                    x[2],
                    if job.blind {
                        0.
                    } else {
                        pressure.signum() as f32
                    },
                ]
            }),
            (rnd[1] >> 40) as f32 / 16777216.,
            rnd[2] as usize,
            job.temperature,
        );
        // A snapshot aggregates multiple fills and intra-snapshot replenishment.
        // Only the sampled background packet can contain these matched pairs.
        // The experimental account never receives synthetic counterparties.
        let excess = (q.abs() - if q > 0 { asize } else { bsize }).max(0);
        w.clipped += excess;
        if !job.visible_only && excess > 0 {
            let owner = if account(5) == taker {
                taker % ACCOUNTS + 1
            } else {
                account(5)
            };
            let (side, px) = if q > 0 { (Sell, ask) } else { (Buy, bid) };
            w.add(owner, side, px, excess);
        }
        w.take(taker, q);
        w.update_quotes(
            [bid, ask],
            [q, db, sb, da, sa],
            [account(3), account(4)],
            m.init_depth,
        );
        let new_mid = w.quote(Buy).0 + w.quote(Sell).0;
        assert!(
            w.quote(Buy).0 < w.quote(Sell).0,
            "crossed at {t}, seed {}, old {bid} {ask}, packet {q} {db} {sb} {da} {sa}",
            job.seed
        );
        let dm = new_mid - mid;
        if during {
            snap_low = snap_low.min(w.book.last);
            snap_high = snap_high.max(w.book.last);
            for e in &w.book.tape {
                high = high.max(e.price);
                low = low.min(e.price);
            }
            depth += bq + aq;
            spread += a - b;
            moves += i64::from(dm != 0);
            rv += (dm as f64 / 2.).powi(2);
        }
        if job.trace && t >= WARM {
            series.push([new_mid, w.book.last, w.pos[0] - start]);
        }
        w.book.tape.clear();
    }
    w.audit();
    let net = w.pos[0] - start;
    let cost = w.basis[0] - start * MARK;
    let slip = (net != 0).then(|| (cost as f64 / net as f64 - arrival) * net.signum() as f64);
    Row {
        job,
        arrival,
        close,
        after: (w.quote(Buy).0 + w.quote(Sell).0) as f64 / 2.,
        range: high - low,
        snap_range: snap_high - snap_low,
        volume: totals.0,
        depth: depth as f64 / (2. * WINDOW as f64),
        spread: spread as f64 / WINDOW as f64,
        mid_moves: moves as f64 / WINDOW as f64,
        rv: rv.sqrt(),
        net,
        slip,
        clipped: totals.1,
        refills: totals.2,
        series,
    }
}

fn main() -> Result<()> {
    let mut args = std::env::args().skip(1);
    let dir = args.next().expect("model directory");
    let code = args.next().expect("product");
    let m = Model::load(Path::new(&dir), &code)?;
    for line in io::stdin().lock().lines() {
        let job: Job = serde_json::from_str(&line?)?;
        ensure!(
            (-100000..=100000).contains(&job.target)
                && (0.5..=2.0).contains(&job.temperature)
                && (1..=WINDOW).contains(&job.cadence),
            "target or temperature outside lab bounds"
        );
        println!("{}", serde_json::to_string(&run(&m, job))?);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn refill_precedes_improvement_on_either_side() {
        for side in [Buy, Sell] {
            let mut w = Venue::new(5, 0);
            let buy = side == Buy;
            w.add(
                4,
                side.opposite(),
                if buy { MARK + 2 } else { MARK - 1 },
                20,
            );
            assert_eq!(w.take(3, if buy { 5 } else { -5 }), 5);
            let packet = if buy {
                [5, 7, 1, 10, 0]
            } else {
                [-5, 10, 0, 7, 1]
            };
            w.update_quotes([MARK, MARK + 1], packet, [5, 6], 10);
            w.audit();
            assert_eq!((w.quote(Buy).0, w.quote(Sell).0), (MARK, MARK + 1));
        }
    }

    #[test]
    fn signed_lots_and_marked_pnl_clear_after_partial_fills() {
        let mut w = Venue::new(5, -12);
        w.add(3, Buy, MARK, 10);
        assert_eq!(w.take(0, -9), 9);
        assert_eq!(w.pos[0], 3);
        assert_eq!(w.quote(Buy).1, 6);
        assert_eq!(w.pos[1], 4);
        w.cancel_at(Buy, MARK, 2);
        assert_eq!(w.quote(Buy).1, 4);
        w.audit();
        assert_eq!(
            w.pos
                .iter()
                .zip(&w.basis)
                .map(|(p, b)| p * (MARK + 27) - b)
                .sum::<i64>(),
            0
        );
    }

    #[test]
    fn exported_models_replay_and_match_torch() {
        for code in ["v", "l", "pp", "p", "bu"] {
            let m = Model::load(
                Path::new(concat!(
                    env!("CARGO_MANIFEST_DIR"),
                    "/../../models/neural-futures-v1"
                )),
                code,
            )
            .unwrap();
            let j: Job =
                serde_json::from_str(r#"{"seed":18,"target":200,"active":true,"trace":true}"#)
                    .unwrap();
            let r = run(&m, j);
            assert_eq!(r.series, run(&m, j).series);
            assert!(r.net > 0 && r.net <= 200 && r.range >= r.snap_range);
            let idle = run(&m, Job { active: false, ..j });
            assert_eq!(idle.net, 0);
            assert_eq!(r.arrival, idle.arrival);
        }
    }
}
