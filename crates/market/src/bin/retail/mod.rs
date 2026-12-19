//! Shared order book, accounts and market observations for the futures simulator.
//! The four-clock market owns time and participant order in world/clock.rs.
mod clearing;
mod lab;
pub(crate) mod legacy;
mod measurement;
mod net;
mod panel;
mod roundtrip;
mod strategies;
mod study;
#[cfg(test)]
mod tests;
mod traders;
pub(crate) mod world;

use anyhow::{ensure, Result};
use bot_api::Side::*;
use legacy::demand;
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
