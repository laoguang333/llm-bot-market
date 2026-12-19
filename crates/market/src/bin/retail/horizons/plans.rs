//! Four independent finite plans. All policy sampling ends at each native close.
use super::*;
use rand::seq::SliceRandom;
#[path = "ladder.rs"]
pub(super) mod ladder;
#[path = "plan_model.rs"]
mod plan_model;
use plan_model::Candle;
#[path = "memory.rs"]
mod memory;
use memory::Context;
pub(super) use memory::{Learned, Policy};
#[cfg(test)]
#[path = "plan_tests.rs"]
mod tests;
pub(super) use plan_model::Models;

const LENGTH: [usize; 4] = [20, 120, 600, 3600];
const WEIGHTS: [i64; 4] = [20, 25, 20, 15];
const SIGNS: [i64; 2] = [1, -1];
fn shares(job: Job) -> Result<[i64; 4]> {
    ensure!(
        !job.short && job.warm.is_multiple_of(30),
        "plans requires four clocks and a whole number of warmup half hours"
    );
    let weights = job.clock_weights.map_or(WEIGHTS, |v| v.map(i64::from));
    ensure!(weights.iter().all(|&x| x > 0), "need all four clocks");
    let sum = weights.iter().sum::<i64>();
    let mut used = 0;
    let bps = std::array::from_fn(|i| {
        let n = if i < 3 {
            (i64::from(job.background_bps) * weights[i] + sum / 2) / sum
        } else {
            i64::from(job.background_bps) - used
        };
        used += n;
        n
    });
    ensure!(bps.iter().all(|&n| n > 0), "too small a background share");
    Ok(bps)
}
// Four IOC seats, followed by one passive bid and ask seat per clock.
// All three seats are one logical actor with explicit self-cross prevention.
fn quote_id(first: usize, i: usize, side: usize) -> usize {
    first + 4 + i * 2 + side
}

#[derive(Clone, Copy, Default)]
struct Choice {
    raw: [i64; 24],
    // Reference-path signals travel with the plan on frozen branches.
    signal: [f32; 4],
    trend: Option<[u16; 12]>,
}
#[derive(Clone, Copy, Default)]
pub(super) struct Selection {
    anchor: i64,
    choices: [Choice; 4],
}
#[derive(Serialize, Default)]
pub(super) struct Progress {
    // Clock index, ten-second slot within this minute, anchor, four budgets,
    // four absolute prices. Roles are aggressive buy/sell then passive buy/sell.
    starts: Vec<[i64; 11]>,
    // In the same order as starts: DIF, DEA, signed divergence run, class.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    signals: Vec<[f32; 4]>,
    // Predicted probabilities (basis points) from the plan's original decision.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    trend: Vec<[u16; 12]>,
    #[serde(skip_serializing_if = "Option::is_none")]
    ladder: Option<Box<ladder::Detail>>,
    // Closed-plan utility, by clock and objective. Separate from tape quality.
    #[serde(skip_serializing_if = "Option::is_none")]
    outcomes: Option<Box<ladder::Outcomes>>,
    // The first two roles can also rest under timed execution.
    #[serde(skip_serializing_if = "Option::is_none")]
    timed_maker: Option<[[i64; 2]; 4]>,
    fills: [[i64; 4]; 4],
    expired: [[i64; 4]; 4],
    // Half seconds spent fully filled before the next close, by clock.
    waiting: [usize; 4],
}

#[derive(Clone, Copy, Default)]
struct Quote {
    price: i64,
    until: i64,
}
#[derive(Clone, Default)]
struct Plan {
    frontload: bool,
    total: [i64; 4],
    filled: [i64; 4],
    limit: [i64; 4],
    display: [i64; 2],
    open_pos: [i64; 2],
    quote: [Quote; 2],
    cumulative: [[i64; 4]; 4],
    slots: Vec<u8>,
    counts: [[i64; 2]; 4],
    visits: [[i64; 2]; 4],
}

impl Plan {
    fn make(
        raw: &[i64; 24],
        anchor: i64,
        length: usize,
        bps: i64,
        noise: &mut ChaCha8Rng,
        open_pos: [i64; 2],
    ) -> Self {
        let mut p = Self {
            open_pos,
            slots: vec![2; length],
            ..Self::default()
        };
        let scaled = |x: i64| (x * bps + 5000) / 10000;
        let mut sum = [0; 4];
        let q = length / 4;
        for part in 0..4 {
            for (j, x) in sum.iter_mut().enumerate() {
                *x += raw[part * 4 + j];
                p.cumulative[part][j] = scaled(*x);
            }
            // Fix a shuffled calendar now, including idle slots. One side
            // per aggressive opportunity. No draws or inference during execution.
            let window = &mut p.slots[part * q..(part + 1) * q];
            let mut next = 0;
            for side in 0..2 {
                let active = raw[part * 4 + side] > 0;
                let count = if active {
                    ((raw[22 + side] as usize + 2) / 4).clamp(1, q - 1)
                } else {
                    0
                };
                let end = (next + count).min(q);
                p.counts[part][side] = (end - next) as i64;
                window[next..end].fill(side as u8);
                next = end;
            }
            window.shuffle(noise);
        }
        p.total = p.cumulative[3];
        p.limit = std::array::from_fn(|j| (anchor + SIGNS[j % 2] * raw[16 + j]).max(1));
        p.display = std::array::from_fn(|j| scaled(raw[20 + j]).max(1));
        p
    }
    // Exploratory calendar: reach the same ceiling sooner, with the exact
    // same slots, clip size, prices and expiry. No intrabar model calls.
    fn released(&self, role: usize, due: i64) -> i64 {
        if self.frontload {
            (due * 2).min(self.total[role])
        } else {
            due
        }
    }
    fn cancel(&mut self, w: &mut World, i: usize, side: usize) {
        let id = quote_id(w.population + 1, i, side);
        let key = std::mem::take(&mut w.a[id].order);
        if key != 0 {
            w.book.cancel(key);
        }
        self.quote[side] = Quote::default();
    }
    fn passive_used(&self, w: &World, i: usize, side: usize) -> i64 {
        let id = quote_id(w.population + 1, i, side);
        (w.a[id].pos - self.open_pos[side]) * SIGNS[side]
    }
    fn act(&mut self, w: &mut World, i: usize, time: usize) {
        if self.filled == self.total {
            return;
        }
        let q = self.slots.len() / 4;
        let part = time / q;
        let side = self.slots[time] as usize;
        let before = if part == 0 {
            [0; 4]
        } else {
            self.cumulative[part - 1]
        };
        if side < 2 {
            self.visits[part][side] += 1;
            let size = self.cumulative[part][side] - before[side];
            let count = self.counts[part][side];
            let due = before[side] + size * self.visits[part][side] / count;
            let clip = (size * 2 / count).max(1);
            let want = (self.released(side, due) - self.filled[side]).min(clip);
            if want > 0 {
                let sign = SIGNS[side];
                let limit = self.limit[side];
                let other = 1 - side;
                let own = self.quote[other];
                if own.until > self.passive_used(w, i, other) && sign * (limit - own.price) >= 0 {
                    self.cancel(w, i, other);
                }
                w.submit(
                    w.population + 1 + i,
                    sign * want,
                    limit,
                    false,
                    Reason::Normal,
                );
            }
        }
        // Each resting leg remains at its original price until it fills, is
        // pulled to prevent an own trade, or expires. Only actual fills spend it.
        for (j, sign) in SIGNS.into_iter().enumerate() {
            let used = self.passive_used(w, i, j);
            if used < self.quote[j].until {
                continue;
            }
            let role = j + 2;
            let lots =
                (self.released(role, self.cumulative[part][role]) - used).min(self.display[j]);
            if lots <= 0 {
                continue;
            }
            let other = if j == 0 { Sell } else { Buy };
            let bound = w.book.best(other).map_or(w.book.last, |x| x - sign);
            let px = if j == 0 {
                self.limit[role].min(bound).min(w.book.last + 1)
            } else {
                self.limit[role].max(bound).max(w.book.last - 1)
            };
            if px <= 0 {
                continue;
            }
            let id = quote_id(w.population + 1, i, j);
            w.submit(id, sign * lots, px, true, Reason::Normal);
            self.quote[j] = Quote {
                price: px,
                until: used + lots,
            };
        }
    }
}

#[derive(Clone, Copy)]
enum Predictor<'a> {
    Legacy(&'a Models),
    Memory(&'a Learned, Policy),
}
#[derive(Clone)]
pub(super) struct Agents<'a> {
    predictor: Predictor<'a>,
    context: [Context; 4],
    history: [VecDeque<[f32; 4]>; 4],
    candles: [Candle; 4],
    plan: [Plan; 4],
    rng: [ChaCha8Rng; 4],
    bps: [i64; 4],
    audit: bool,
    frontload: bool,
}
impl<'a> Agents<'a> {
    pub(super) fn new(models: &'a Models, job: Job) -> Result<Self> {
        ensure!(
            job.policy.is_none(),
            "legacy models cannot use a history policy"
        );
        Self::init(Predictor::Legacy(models), job)
    }
    pub(super) fn learned(models: &'a Learned, job: Job) -> Result<Self> {
        ensure!(
            job.warm >= 4680,
            "history models require 156 completed half hours"
        );
        let Some(policy) = job.policy else {
            anyhow::bail!("missing history policy")
        };
        ensure!(models.supports(policy), "missing outlook weights");
        Self::init(Predictor::Memory(models, policy), job)
    }
    fn init(predictor: Predictor<'a>, job: Job) -> Result<Self> {
        let bps = shares(job)?;
        Ok(Self {
            predictor,
            context: Default::default(),
            history: Default::default(),
            candles: std::array::from_fn(|_| Candle::new(START)),
            plan: Default::default(),
            rng: std::array::from_fn(|i| {
                ChaCha8Rng::seed_from_u64(job.seed ^ 0x7584be31b41797d1 ^ ((i as u64) << 32))
            }),
            bps,
            audit: job.audit,
            frontload: job.frontload,
        })
    }
    fn decide(
        &mut self,
        w: &World,
        step: usize,
        at: usize,
        source: &mut Stream<Selection>,
        progress: &mut Progress,
    ) {
        let mut selected = Selection {
            anchor: w.book.last,
            ..Selection::default()
        };
        for (i, length) in LENGTH.into_iter().enumerate() {
            if !step.is_multiple_of(length) {
                continue;
            }
            // Always advance this clock's RNG once. Execution noise is separated
            // from all future draws even if order sizes/paths diverge.
            let (u, seed): ([f32; 2], u64) = self.rng[i].gen();
            match source {
                Stream::Frozen(tape) => {
                    selected = tape[at / 20];
                }
                Stream::Relative(tape) => {
                    selected.choices[i] = tape[at / 20].choices[i];
                }
                _ => {
                    selected.choices[i] = match self.predictor {
                        Predictor::Legacy(models) => {
                            let pick = models.sample(i, &self.history[i], u);
                            Choice {
                                raw: *models.get(i, pick),
                                ..Default::default()
                            }
                        }
                        Predictor::Memory(models, policy) => {
                            models.sample(i, &self.history[i], &self.context[i], policy, u)
                        }
                    }
                }
            }
            if matches!(self.predictor, Predictor::Memory(..)) {
                progress.signals.push(selected.choices[i].signal);
                if let Some(prediction) = selected.choices[i].trend {
                    progress.trend.push(prediction);
                }
            }
            let start = std::array::from_fn(|j| w.a[quote_id(w.population + 1, i, j)].pos);
            let mut p = Plan::make(
                &selected.choices[i].raw,
                selected.anchor,
                length,
                self.bps[i],
                &mut ChaCha8Rng::seed_from_u64(seed),
                start,
            );
            p.frontload = self.frontload && i >= 2;
            let mut trace = [0; 11];
            trace[..3].copy_from_slice(&[i as i64, (step % 120 / 20) as i64, selected.anchor]);
            trace[3..7].copy_from_slice(&p.total);
            trace[7..].copy_from_slice(&p.limit);
            progress.starts.push(trace);
            self.plan[i] = p;
        }
        if let Stream::Save(tape) = source {
            tape.push(selected);
        }
    }
}
impl Background for Agents<'_> {
    type Record = Selection;
    const PER_MIN: usize = 6;
    const PAIR_EACH_WAVE: bool = true;
    fn setup(&self, w: &mut World) -> Inside {
        w.a.resize(w.population + 1 + 12, Account::default());
        Inside {
            bid: START,
            ask: START + 1,
            last: START,
            bq: 0,
            aq: 0,
        }
    }
    fn submit(
        &mut self,
        w: &mut World,
        row: &mut Row,
        step: usize,
        at: usize,
        source: &mut Stream<Selection>,
    ) {
        if step.is_multiple_of(20) {
            let trace = row.plans.get_or_insert_with(Default::default);
            let start = trace.starts.len();
            self.decide(w, step, at, source, trace);
            // Requested counts an instruction once. IOC retries never increase it.
            row.requested += trace.starts[start..]
                .iter()
                .map(|x| x[3] + x[4])
                .sum::<i64>();
        }
        for n in 0..4 {
            let i = (step + n) % 4;
            self.plan[i].act(w, i, step % LENGTH[i]);
        }
    }
    fn observe(
        &mut self,
        w: &mut World,
        row: &mut Row,
        step: usize,
        _: Inside,
        _: (i64, i64),
    ) -> Result<()> {
        let progress = row.plans.as_mut().unwrap();
        let first = w.population + 1;
        for trade in &w.book.tape {
            let side = usize::from(trade.aggressor == Sell);
            let taker = trade.taker as usize;
            let maker = trade.maker as usize;
            let qty = trade.qty;
            if taker >= first {
                let i = taker - first;
                if self.audit {
                    ensure!(
                        SIGNS[side] * (trade.price - self.plan[i].limit[side]) <= 0,
                        "aggressive limit breached"
                    );
                }
                self.plan[i].filled[side] += qty;
                progress.fills[i][side] += qty;
            }
            if maker >= first {
                let seat = maker - first - 4;
                let i = seat / 2;
                let role = 2 + seat % 2;
                if self.audit {
                    ensure!(
                        SIGNS[seat % 2] * (trade.price - self.plan[i].limit[role]) <= 0,
                        "passive limit breached"
                    );
                    ensure!(
                        taker != first + i && seat % 2 != side,
                        "own trade or incorrect passive side"
                    );
                }
                self.plan[i].filled[role] += qty;
                progress.fills[i][role] += qty;
            }
            for candle in &mut self.candles {
                candle.update(trade.price, qty);
            }
        }
        for (i, length) in LENGTH.into_iter().enumerate() {
            let p = &mut self.plan[i];
            if self.audit {
                for k in 0..4 {
                    ensure!(
                        (0..=p.released(k, p.cumulative[step % length / (length / 4)][k]))
                            .contains(&p.filled[k]),
                        "exceeded plan {i}/{k}"
                    );
                }
                for side in 0..2 {
                    ensure!(
                        p.filled[side + 2] == p.passive_used(w, i, side)
                            && p.quote[side].until <= p.total[side + 2],
                        "passive accounting"
                    );
                }
            }
            if (step + 1).is_multiple_of(length) {
                for j in 0..2 {
                    p.cancel(w, i, j);
                }
                for k in 0..4 {
                    progress.expired[i][k] += p.total[k] - p.filled[k];
                }
                let bars = &mut self.history[i];
                if bars.len() == 6 {
                    bars.pop_front();
                }
                bars.push_back(self.candles[i].close(w.book.last));
                if matches!(self.predictor, Predictor::Memory(..)) {
                    self.context[i].push(w.book.last);
                }
            } else if p.total == p.filled {
                progress.waiting[i] += 1;
            }
        }
        Ok(())
    }
}
