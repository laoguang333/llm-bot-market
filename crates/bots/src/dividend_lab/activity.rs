//! Exogenous availability only. No dividend contracts, future prices, action
//! limits or wall-clock time enter these calendars. All intervals are [start,end).
use bot_api::{Action, Fill, Observation, OpenOrder, Price, Qty, Start, Tick};
use rand::{Rng, SeedableRng};
use rand_chacha::ChaCha8Rng;
use serde::Serialize;
use std::sync::atomic::{AtomicU32, AtomicU64, Ordering::Relaxed};
use std::sync::{Arc, Mutex};

#[cfg(test)]
#[path = "activity_tests.rs"]
mod tests;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Mode {
    Fixed,
    Independent,
    Clustered,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Execution {
    Rotate,
    Follow,
}

#[derive(Clone, Copy, Debug, Serialize)]
pub struct Settings {
    pub mode: Mode,
    pub execution: Execution,
    pub min_active: Tick,
    pub max_active: Tick,
    pub clusters: u32,
    pub continuous_seats: bool,
    pub seed: u64,
}

impl Settings {
    pub fn validate(self, ticks: Tick, accounts: usize) -> Result<(), &'static str> {
        if self.min_active < 2 || self.max_active < self.min_active || self.max_active > 100_000 {
            return Err("require 2 <= window-min <= window-max <= 100000");
        }
        if self.clusters == 0 || self.clusters > 100_000 {
            return Err("require 1..=100000 clusters");
        }
        if self.mode == Mode::Fixed && self.execution != Execution::Rotate {
            return Err("fixed activity requires rotate execution");
        }
        // every=1 needs a single span. Otherwise the budget is at most
        // ceil(ticks/2). Both rounded active/mean and ceil(active/max)
        // are bounded by ceil(active/mean), plus space for a wrapped span.
        let mean = (self.min_active + self.max_active) / 2;
        let bound = u64::from(ticks.div_ceil(2).div_ceil(mean)) + 2;
        if self.mode != Mode::Fixed && bound * accounts as u64 > 32_000_000 {
            return Err("too many private intervals, reduce ticks/accounts or increase window-min");
        }
        Ok(())
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Span {
    start: Tick,
    end: Tick,
}

#[derive(Clone, Copy, Debug)]
pub(super) struct Budget {
    pub start: Tick,
    /// Includes this decision. No unused time survives the end of a window.
    pub left: Tick,
}

fn quota(total: Tick, every: Tick, phase: Tick) -> Tick {
    let first = (every - phase % every) % every;
    total.saturating_sub(first).div_ceil(every)
}

/// Divide the old decision count into random lengths. Random gaps are
/// apportioned separately from a second, positive integer weight per gap.
/// Rotating the resulting circle avoids synchronized opens at tick zero.
fn intervals(s: Settings, account: usize, ticks: Tick, every: Tick) -> Vec<Span> {
    let active = quota(ticks, every, account as Tick);
    if active == 0 {
        return Vec::new();
    }
    if active == ticks {
        return vec![Span {
            start: 0,
            end: ticks,
        }];
    }
    let idle = ticks - active;
    let mut personal = ChaCha8Rng::seed_from_u64(
        s.seed ^ (account as u64).wrapping_mul(0xd134_2543_de82_ef95) ^ 0x7774_b310_eb59_cd81,
    );
    // Only the shape of the clock is correlated. Never group by contract,
    // strategy signal, order direction or inventory.
    let group = if s.mode == Mode::Clustered {
        u64::from(personal.gen_range(0..s.clusters))
    } else {
        account as u64
    };
    let mut common = ChaCha8Rng::seed_from_u64(
        s.seed ^ (group << 32) ^ u64::from(every) ^ 0xd08c_af39_2439_18ec,
    );
    let mean = (s.min_active + s.max_active) / 2;
    let n = ((active + mean / 2) / mean).min((active / s.min_active).max(1));
    // Sub-minimum residual budgets (e.g. very short runs) may need a
    // shorter fragment. The budget and a nonempty gap take precedence.
    let n = n.max(active.div_ceil(s.max_active)).min(idle);
    let mut left = active;
    let mut lengths = Vec::with_capacity(n as usize);
    let mut weights = Vec::with_capacity(n as usize);
    let min_len = s.min_active.min(active / n);
    for remaining in (0..n).rev() {
        let lo = min_len.max(left.saturating_sub(remaining.saturating_mul(s.max_active)));
        let hi = s.max_active.min(left - remaining * min_len);
        let len = common.gen_range(lo..=hi);
        lengths.push(len);
        weights.push(common.gen_range(1u64..=12));
        left -= len;
    }
    let weight: u64 = weights.iter().sum();
    let mut used = 0;
    for w in &mut weights {
        let before = used * u64::from(idle - n) / weight;
        used += *w;
        *w = 1 + used * u64::from(idle - n) / weight - before;
    }
    let mut offset = common.gen_range(0..ticks);
    let mut spans = Vec::with_capacity(n as usize + 1);
    for (i, &len) in lengths.iter().enumerate() {
        // Personal jitter leaves a gap even if adjacent windows move inward.
        let previous = weights[(i + n as usize - 1) % n as usize] as Tick;
        let next = weights[i] as Tick;
        let early = (previous / 3).min(len / 2);
        let late = (next / 3).min(len / 2);
        let start = (offset + ticks - early + personal.gen_range(0..=early + late)) % ticks;
        spans.push(Span {
            start,
            end: (start + len).min(ticks),
        });
        if start + len > ticks {
            spans.push(Span {
                start: 0,
                end: start + len - ticks,
            });
        }
        offset = (offset + len + next) % ticks;
    }
    spans.sort_unstable_by_key(|w| w.start);
    spans
}

// Write-only while the simulation is running. No strategy can observe these
// totals. Sharding avoids a global per-tick statistics lock across workers.
#[derive(Default)]
struct Counters {
    active: AtomicU32,
    entered: AtomicU32,
    rechecks: AtomicU32,
    progressed: AtomicU32,
    unfilled: AtomicU32,
    delayed_fills: AtomicU32,
    repriced: AtomicU32,
    actions: AtomicU32,
}

#[derive(Serialize, Default, Clone, Copy, Debug, PartialEq, Eq)]
pub struct Counts {
    pub active: u32,
    pub entered: u32,
    pub rechecks: u32,
    pub progressed: u32,
    pub unfilled: u32,
    pub delayed_fills: u32,
    pub repriced: u32,
    pub actions: u32,
}

pub struct Recorder {
    calendar: Option<Tick>,
    planned: AtomicU64,
    trace: Option<(usize, Mutex<Vec<Decision>>)>,
    ticks: usize,
    shards: usize,
    bins: Vec<Counters>,
}

/// Only built for one account in a dedicated audit. Values are those
/// actually visible to the account, before submitting the listed actions.
#[derive(Serialize)]
pub struct Decision {
    pub tick: Tick,
    pub window_start: Tick,
    pub ticks_left: Tick,
    pub stock: usize,
    pub position: Qty,
    pub bid: Option<Price>,
    pub ask: Option<Price>,
    pub live: Option<OpenOrder>,
    pub continuing: bool,
    pub target: Option<Qty>,
    pub actions: Vec<Action>,
    pub received: Vec<Fill>,
}

impl Recorder {
    pub fn new(ticks: Tick) -> Arc<Self> {
        Self::with_audit(ticks, None)
    }

    pub fn with_audit(ticks: Tick, account: Option<usize>) -> Arc<Self> {
        Self::with_calendar(ticks, account, None)
    }

    /// A short order-book audit can sample a prefix of a longer personal
    /// calendar. Count only the observed part, without clipping the budget
    /// inside a window that continues beyond the recording.
    pub fn with_calendar(ticks: Tick, account: Option<usize>, calendar: Option<Tick>) -> Arc<Self> {
        assert!(calendar.is_none_or(|n| n >= ticks));
        let shards = (200_000 / ticks.max(1) as usize).clamp(1, 16);
        Arc::new(Self {
            calendar,
            planned: AtomicU64::new(0),
            trace: account.map(|id| (id, Mutex::new(Vec::new()))),
            shards,
            ticks: ticks as usize,
            bins: (0..ticks as usize * shards)
                .map(|_| Counters::default())
                .collect(),
        })
    }

    pub fn planned(&self) -> u64 {
        self.planned.load(Relaxed)
    }

    pub fn take_audit(&self) -> Option<(usize, Vec<Decision>)> {
        self.trace
            .as_ref()
            .map(|(id, rows)| (*id, std::mem::take(&mut *rows.lock().unwrap())))
    }

    pub fn finish(&self) -> Vec<Counts> {
        let mut out = vec![Counts::default(); self.ticks];
        for slice in self.bins.chunks(self.ticks) {
            for (o, b) in out.iter_mut().zip(slice) {
                o.active += b.active.load(Relaxed);
                o.entered += b.entered.load(Relaxed);
                o.rechecks += b.rechecks.load(Relaxed);
                o.progressed += b.progressed.load(Relaxed);
                o.unfilled += b.unfilled.load(Relaxed);
                o.delayed_fills += b.delayed_fills.load(Relaxed);
                o.repriced += b.repriced.load(Relaxed);
                o.actions += b.actions.load(Relaxed);
            }
        }
        out
    }
}

pub(super) struct Clock {
    spans: Vec<Span>,
    current: usize,
    fixed: bool,
    next_slot: Tick,
    pub follow: bool,
    pub trace: bool,
    recording: Arc<Recorder>,
    shard: usize,
}

impl Clock {
    pub fn new(start: &Start, settings: Settings, seat: bool, recording: Arc<Recorder>) -> Self {
        let fixed = settings.mode == Mode::Fixed || (seat && settings.continuous_seats);
        let every = if seat {
            if fixed {
                1
            } else {
                2
            }
        } else {
            start.param("every", 3.) as Tick
        };
        let ticks = start.rules.ticks_total;
        let phase = start.account_index as Tick;
        let spans = if fixed {
            Vec::new()
        } else {
            intervals(
                settings,
                start.account_index,
                recording.calendar.unwrap_or(ticks),
                every,
            )
        };
        let planned = if recording.calendar.is_some() && !fixed {
            spans
                .iter()
                .map(|s| s.end.min(ticks).saturating_sub(s.start))
                .sum()
        } else {
            quota(ticks, every, phase)
        };
        recording.planned.fetch_add(u64::from(planned), Relaxed);
        Self {
            spans,
            current: 0,
            fixed,
            next_slot: phase.div_ceil(every),
            follow: !fixed && settings.execution == Execution::Follow,
            trace: recording
                .trace
                .as_ref()
                .is_some_and(|(id, _)| *id == start.account_index),
            shard: start.account_index % recording.shards * recording.ticks,
            recording,
        }
    }

    pub fn waiting(&mut self, t: Tick) -> bool {
        if self.fixed {
            return false;
        }
        // Jump past entire missed windows; never replay a missed decision.
        while self.current < self.spans.len() && t >= self.spans[self.current].end {
            self.current += 1;
        }
        self.spans.get(self.current).is_none_or(|w| t < w.start)
    }

    pub fn is_fixed(&self) -> bool {
        self.fixed
    }

    pub fn next_stock(&mut self, width: usize) -> usize {
        let s = self.next_slot as usize % width;
        self.next_slot += 1;
        s
    }

    fn bin(&self, t: Tick) -> &Counters {
        &self.recording.bins[self.shard + t as usize]
    }

    pub fn enter(&mut self, tick: Tick) -> Option<Budget> {
        let budget = if self.fixed {
            Budget {
                start: tick,
                left: 1,
            }
        } else {
            if self.waiting(tick) {
                return None;
            }
            let w = self.spans[self.current];
            Budget {
                start: w.start,
                left: w.end - tick,
            }
        };
        let bin = self.bin(tick);
        bin.active.fetch_add(1, Relaxed);
        if budget.start == tick {
            bin.entered.fetch_add(1, Relaxed);
        }
        Some(budget)
    }

    pub fn recheck(&self, tick: Tick, progress: bool, after_wait: bool) {
        let bin = self.bin(tick);
        bin.rechecks.fetch_add(1, Relaxed);
        if progress {
            bin.progressed.fetch_add(1, Relaxed);
            if after_wait {
                bin.delayed_fills.fetch_add(1, Relaxed);
            }
        } else {
            bin.unfilled.fetch_add(1, Relaxed);
        }
    }

    pub fn record(&self, tick: Tick, changed: bool, repriced: bool) {
        let bin = self.bin(tick);
        if changed {
            bin.actions.fetch_add(1, Relaxed);
        }
        if repriced {
            bin.repriced.fetch_add(1, Relaxed);
        }
    }

    pub fn inspect(
        &self,
        o: &Observation,
        b: Budget,
        stock: usize,
        continuing: bool,
        target: Option<Qty>,
        actions: &[Action],
    ) {
        let (_, rows) = self.recording.trace.as_ref().unwrap();
        rows.lock().unwrap().push(Decision {
            tick: o.tick,
            window_start: b.start,
            ticks_left: b.left,
            stock,
            position: o.account.shares[stock],
            bid: o.books[stock].best_bid(),
            ask: o.books[stock].best_ask(),
            live: o.open_orders.iter().find(|a| a.stock == stock).cloned(),
            continuing,
            target,
            actions: actions.to_vec(),
            received: o.fills.clone(),
        });
    }
}
