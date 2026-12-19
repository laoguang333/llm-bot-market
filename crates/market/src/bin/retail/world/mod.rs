//! Tier 0 futures world. The manual desk and research arms share a clock.
//! See docs/trading-world.md and docs/trading-world-engine.md.
use super::study::Activity;
use super::traders::{load_models, Job5, Model, Simulation};
use super::{Account, Bar, Reason, World, N, RATE, START};
use anyhow::{ensure, Result};
use bot_api::Side::{Buy, Sell};
use rand::{Rng, SeedableRng};
use rand_chacha::ChaCha8Rng;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    collections::VecDeque,
    fs,
    io::{self, BufRead},
    path::Path,
};

mod behavior;
mod clock;
mod config;
mod experiments;
mod joint;
mod network;
mod orders;
mod plans;
pub(crate) mod player;
#[cfg(test)]
mod tests;
mod trader;

use clock::Minute;
use config::Job;
pub(crate) use experiments::run;
use experiments::study;
use network::{History, Inside, Law};
use orders::{Intent, EXTRA};
use trader::{Pilot, Strategy};

struct Market<'a, B> {
    s: Simulation<'a>,
    bg: B,
    job: Job,
    top: Inside,
    crowd: Option<Box<behavior::Crowd>>,
}
#[derive(Clone, Default, Serialize)]
struct Row {
    bar: [i64; 5],
    #[serde(skip_serializing_if = "Option::is_none")]
    retail_decisions: Option<usize>,
    whale: i64,
    mid2: Option<i64>,
    quotes: i64,
    spread: i64,
    depth: i64,
    forced: [i64; 2],
    // Aggressive volume by horizon, ordinary trader, scalper, and test account.
    flow: [i64; 7],
    requested: i64,
    scalper_pos: i64,
    scalper_gross: i64,
    scalper_mark: i64,
    scalper_sides: i64,
    // Net inventory at minute close, split into aggressive and quoting seats.
    background_pos: [i64; 2],
    // Direct fills of the test account against retail, scalpers and the background.
    counterpart: [i64; 3],
    #[serde(skip_serializing_if = "Option::is_none")]
    plans: Option<Box<plans::Progress>>,
}
enum Stream<'a, R> {
    Live,
    Save(&'a mut Vec<R>),
    Frozen(&'a [R]),
    Relative(&'a [R]),
}
trait Participant {
    // Between slots, before expiry, background submission or a new fill.
    fn prepare(&mut self, _w: &mut World, _step: usize) -> Result<()> {
        Ok(())
    }
    fn submit(&mut self, _w: &mut World, _minute: usize, _half: usize) {}
    fn observe(&mut self, _w: &World, _step: usize) {}
    fn finish(&mut self, _w: &World) {}
}

trait Background: Clone {
    type Record;
    const PER_MIN: usize;
    const PAIR_EACH_WAVE: bool = false;
    fn setup(&self, w: &mut World) -> Inside;
    fn submit(
        &mut self,
        w: &mut World,
        row: &mut Row,
        step: usize,
        at: usize,
        stream: &mut Stream<Self::Record>,
    );
    fn observe(
        &mut self,
        w: &mut World,
        row: &mut Row,
        step: usize,
        end: Inside,
        flow: (i64, i64),
    ) -> Result<()>;
}
