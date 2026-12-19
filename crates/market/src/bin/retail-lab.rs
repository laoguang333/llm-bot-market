//! Local futures simulator. The Tier 0 manual desk and batch experiments
//! use trading_world. Historical CLI modes share the same accounts and clearing.
#[path = "retail/clearing.rs"]
mod clearing;
#[path = "retail/legacy.rs"]
mod legacy;
#[path = "retail/world/mod.rs"]
mod trading_world;
use legacy::{demand, simulate};
#[path = "retail/lab.rs"]
mod lab;
#[path = "retail/net.rs"]
mod net;
#[path = "retail/panel.rs"]
mod panel;
#[path = "retail/roundtrip.rs"]
mod roundtrip;
#[path = "retail/strategies.rs"]
mod strategies;
#[path = "retail/study.rs"]
mod study;
#[path = "retail/traders.rs"]
mod traders;
use anyhow::{ensure, Result};
use bot_api::Side::*;
use market::book::{MakerFill, Resting, StockMarket};
use net::Brain;
use rand::{Rng, SeedableRng};
use rand_chacha::ChaCha8Rng;
use serde::{Deserialize, Serialize};
use std::{
    io::{self, BufRead},
    path::Path,
};

const N: usize = 4000;
const RATE: usize = 180;
const LIFE: usize = 48;
const BURN: usize = 640;
const START: i64 = 10000;

#[derive(Clone, Copy, Deserialize, Serialize, Debug)]
#[serde(rename_all = "lowercase")]
enum Variant {
    Tick,
    Bars,
    Boll,
    Full,
}

#[derive(Clone, Copy, Deserialize, Serialize, Debug)]
#[serde(deny_unknown_fields)]
struct Job {
    seed: u64,
    variant: Variant,
    #[serde(default)]
    guards: bool,
    #[serde(default)]
    protection: u8,
    #[serde(default)]
    loss_only: bool,
}

#[derive(Clone, Default, Serialize)]
struct Bar {
    o: i64,
    h: i64,
    l: i64,
    c: i64,
    v: i64,
    whale: i64,
    // Aggressive retail volume only. Indices 0 = buys, 1 = sells.
    open: [i64; 2],
    close: [i64; 2],
    loss: [i64; 2],
    stop: [i64; 2],
    forced: [i64; 2],
    first: [i64; 2],
    depth: [i64; 2],
    spread: i64,
    quotes: i64,
    oi: i64,
    #[serde(skip_serializing_if = "Option::is_none")]
    trace: Option<study::Trace>,
}
impl Bar {
    fn new(p: i64) -> Self {
        Self {
            o: p,
            h: p,
            l: p,
            c: p,
            ..Self::default()
        }
    }
}

#[derive(Clone, Default)]
struct Account {
    pos: i64,
    avg: f32,
    ledger: i64,
    peak: f32,
    entered: usize,
    last_loss: Option<usize>,
    order: u64,
    post_opened: [bool; 2],
    learning: study::Memory,
}
impl Account {
    fn pnl(&self, p: i64) -> f32 {
        (p as f32 - self.avg) * self.pos.signum() as f32
    }
    fn fill(&mut self, n: i64, price: i64, t: usize) {
        let new = self.pos + n;
        if self.pos * n < 0 && self.pnl(price) < 0. {
            self.last_loss = Some(t);
        }
        if self.pos * new <= 0 {
            self.avg = price as f32;
            self.entered = t;
            self.peak = 0.;
        } else if self.pos * n > 0 {
            self.avg = (self.avg * self.pos.abs() as f32 + price as f32 * n.abs() as f32)
                / new.abs() as f32;
        }
        self.pos = new;
        self.ledger += n * price;
    }
    fn private(&mut self, last: i64, t: usize, unit: f32, scale: f32) -> [f32; 10] {
        let pos = (self.pos as f32 / 12.).clamp(-1., 1.);
        let profit = self.pnl(last) / (unit * 4.);
        self.peak = self.peak.max(profit);
        let cooldown = self
            .last_loss
            .map_or(0., |s| 1. - ((t - s) as f32 / (20. * scale)).min(1.));
        [
            1.,
            pos,
            pos * (-profit).clamp(0., 2.),
            pos * profit.clamp(0., 2.),
            pos * (self.peak - profit).clamp(0., 2.),
            pos * ((t - self.entered) as f32 / (30. * scale)).min(1.),
            cooldown,
            0.,
            0.,
            pos.abs(),
        ]
    }
}

#[derive(Clone, Copy, PartialEq)]
enum Reason {
    Normal,
    Guard,
    Margin,
    Profit,
}

#[derive(Default)]
struct PulseEpisode {
    // One cohort established just before the first pulse in all paired branches.
    never_long: Vec<bool>,
    first_active: i64,
    first_passive: i64,
    passive_short: i64,
    whale_notional: i64,
    ask_samples: i64,
    ask_lots: i64,
}

impl PulseEpisode {
    fn observe(&mut self, buyer: usize, active: bool, position: i64, lots: i64) {
        if buyer > 0 && self.never_long[buyer] && position + lots > 0 {
            self.never_long[buyer] = false;
            if active {
                self.first_active += 1;
            } else {
                self.first_passive += 1;
            }
        }
    }
}

#[derive(Default)]
struct AcceptanceFlow {
    makers: Option<MakerFills>,
    spillover: Option<Spillover>,
    support: Option<PullbackBids>,
    release: Option<ReleaseFlow>,
    profitable_longs: i64,
    closed_longs: i64,
    entrants: std::collections::HashSet<usize>,
    quotes: Vec<[i64; 3]>,
    episode: Option<PulseEpisode>,
}

#[derive(Default)]
struct Spillover {
    covered_loss: i64,
    // Voluntary long exits at a loss, all voluntary sales and guard sales,
    // separately for directly treated and untouched accounts.
    lost: [i64; 2],
    sold: [i64; 2],
    guarded: [i64; 2],
}

#[derive(Default)]
struct MakerFills {
    retail: usize,
    // Passive buys and sells, active buys and sells, passive sales to whale.
    lots: [i64; 5],
    retail_loss: [i64; 2],
}

#[derive(Default)]
struct PullbackBids {
    stop: i64,
    last_order: u64,
    old_fills: i64,
    new_fills: i64,
    open_longs: i64,
    cover_shorts: i64,
}

#[derive(Default)]
struct ReleaseFlow {
    first_wave: usize,
    third_price: i64,
    solvent_at_stop: Vec<Option<(usize, f32)>>,
    defer: bool,
    pure_exit_only: bool,
    initial_losers: Option<Vec<Option<usize>>>,
    profit_orders: [i64; 2],
    high_loss: i64,
    new_loss: i64,
    high_new_loss: i64,
    new_sellers: std::collections::HashSet<usize>,
}

struct World {
    measured: Option<AcceptanceFlow>,
    book: StockMarket,
    fills: Vec<MakerFill>,
    a: Vec<Account>,
    history: Vec<Bar>,
    bar: Bar,
    seq: u64,
    expiry: [u64; LIFE],
    clock: usize,
    rng: ChaCha8Rng,
    context: Option<study::Context>,
    fixed_price: Option<i64>,
    periods: lab::Periods,
    population: usize,
    probe: lab::Probe,
    trader_volume: i64,
    trader_passive: i64,
    far_passive: i64,
    grid_expiry: usize,
}
fn main() -> Result<()> {
    let args: Vec<_> = std::env::args().collect();
    if args.len() == 5 && args[1] == "player" {
        return trading_world::player::run(Path::new(&args[2]), &args[3], Path::new(&args[4]));
    }
    if (args.len() == 4 && args[1] == "horizons")
        || (matches!(args.len(), 4 | 5) && args[1] == "plans")
    {
        return trading_world::run(
            Path::new(&args[2]),
            &args[3],
            args[1] == "plans",
            args.get(4).map(Path::new),
        );
    }
    if args.len() == 6 && args[1] == "panel-bench" {
        return panel::benchmark(
            Path::new(&args[2]),
            &args[3],
            args[4].parse()?,
            Path::new(&args[5]),
        );
    }
    if (matches!(args.len(), 5 | 6) && args[4] == "macd")
        || (args.len() == 6 && args[4] == "two-lines")
    {
        return traders::run(
            Path::new(&args[1]),
            &args[2],
            Path::new(&args[3]),
            args.get(5).filter(|_| args[4] == "macd").map(Path::new),
            args.get(5)
                .filter(|_| args[4] == "two-lines")
                .map(Path::new),
        );
    }
    if args.len() == 5 {
        return study::research(Path::new(&args[1]), &args[2], Path::new(&args[3]), &args[4]);
    }
    if args.len() == 4 {
        return study::run(Path::new(&args[1]), &args[2], Path::new(&args[3]));
    }
    ensure!(args.len() == 3, "usage: retail-lab MODEL_DIR PRODUCT");
    let brain = Brain::load(Path::new(&args[1]), &args[2])?;
    for line in io::stdin().lock().lines() {
        let job: Job = serde_json::from_str(&line?)?;
        ensure!(job.protection <= 100, "invalid stop coverage");
        println!("{}", serde_json::to_string(&simulate(&brain, job))?);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn branch_preserves_fifo_and_classifies_reversal() {
        let mut w = World::new(17);
        w.bar = Bar::new(START);
        w.submit(1, -3, START, true, Reason::Normal);
        w.submit(2, -3, START, true, Reason::Normal);
        let mut b = w.branch();
        b.submit(3, 4, START, false, Reason::Normal);
        assert_eq!((b.a[1].pos, b.a[2].pos, b.a[3].pos), (-3, -1, 4));
        assert_eq!(w.a[1].pos, 0);
        b.book.cancel(b.a[2].order);
        b.submit(4, -6, START + 3, true, Reason::Normal);
        b.submit(1, 5, START + 3, false, Reason::Normal);
        assert_eq!((b.a[1].pos, b.a[1].avg), (2, (START + 3) as f32));
        assert_eq!(
            (b.bar.close[0], b.bar.loss[0], b.bar.open[0], b.bar.stop[0]),
            (3, 3, 6, 0)
        );
        b.submit(2, 1, START + 3, false, Reason::Guard);
        assert_eq!(b.bar.stop[0], 1);
        b.audit();
    }

    #[test]
    fn windows_agree_with_numpy_reference() {
        let bars: Vec<_> = (0..700)
            .map(|i| {
                let c = START + i * 17 % 29;
                Bar {
                    o: c - 1,
                    h: c + 3,
                    l: c - 2,
                    c,
                    v: i % 19 + 10,
                    ..Bar::default()
                }
            })
            .collect();
        let x = net::features(&bars, 4.);
        let expected = [
            [
                0.25, 0.75, 0.5, -3., 4.25, 0.24748, 0.46188, 8.24379, 0.2625, -0.27252, 4.14286,
                0.03030, -0.75, -2.25, 6.,
            ],
            [
                1.22984, 0.33541, 2.68328, -0.22361, -0.22361, 0.17888, 0.36341, 4.16869, 0.10062,
                -0.06215, 3.15445, 0.01884, 0.59256, -1.00623, 2.68328,
            ],
            [
                0.04564, 0.41079, 1.09545, -0.54772, 0.77594, 0.01812, 0.41759, 1.50510, 0.04793,
                -0.04976, 1.50624, 0.03027, -0.13693, -0.41079, 1.09545,
            ],
        ];
        for (a, b) in x.iter().flatten().zip(expected.iter().flatten()) {
            assert!((a - b).abs() < 0.0005, "{a} vs {b}");
        }
    }

    #[test]
    fn shared_prefix_and_silent_post_window() {
        let mut job = Job {
            seed: 73,
            variant: Variant::Full,
            guards: false,
            loss_only: false,
            protection: 0,
        };
        let dir = Path::new(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../../models/retail-v2"
        ));
        for code in ["v", "l", "pp", "p", "bu"] {
            let brain = Brain::load(dir, code).unwrap();
            let mut w = World::new(job.seed);
            for _ in 0..5 {
                w.minute(&brain, job, 0);
            }
            let mut b = w.branch();
            w.minute(&brain, job, 0);
            b.minute(&brain, job, 0);
            assert_eq!(
                serde_json::to_string(&w.history).unwrap(),
                serde_json::to_string(&b.history).unwrap()
            );
            b.minute(&brain, job, 90);
            assert!(b.a[0].pos > 0);
            let pos = b.a[0].pos;
            b.minute(&brain, job, 0);
            assert_eq!(pos, b.a[0].pos);
            b.audit();
            job.protection += 5;
        }
    }
}
