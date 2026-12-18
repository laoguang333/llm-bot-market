//! One finite, two-sided cohort on each clock. A Draw plus its anchor and
//! immutable model library determines the whole plan on all paired branches.
use super::*;
#[path = "ladder_execution.rs"]
mod execution;
#[path = "ladder_model.rs"]
mod ladder_model;
#[path = "ladder_schedule.rs"]
mod schedule;
use execution::Execution;
pub(in super::super) use ladder_model::Models;
use ladder_model::Window;
use schedule::Schedule;
#[cfg(test)]
#[path = "ladder_tests.rs"]
mod tests;

#[derive(Default, Clone, Copy)]
struct Draw {
    seed: u64,
    index: usize,
    flip: usize,
    group: usize,
    atr20: i64,
    amount: [i64; 4],
    signal: [f32; 4],
}

#[derive(Default, Clone, Copy)]
pub(in super::super) struct Batch {
    anchor: i64,
    draws: [Draw; 4],
}

#[derive(Serialize, Default)]
pub(super) struct Detail {
    // Same order as Progress::starts. All fields on a schedule are fixed
    // before the first order. Only by_slot is populated after decisions.
    schedules: Vec<Schedule>,
    // Ten-second slot x clock x [IOC buy, IOC sell, six passive legs].
    by_slot: [[[i64; 8]; 4]; 6],
}

#[derive(Clone)]
pub(in super::super) struct Agents<'a> {
    models: &'a Models,
    windows: [Window; 4],
    candles: [Candle; 4],
    plan: [Execution; 4],
    rng: [ChaCha8Rng; 4],
    bps: [i64; 4],
    near: bool,
    audit: bool,
    detail_from: usize,
}

impl<'a> Agents<'a> {
    pub(in super::super) fn new(models: &'a Models, job: Job) -> Result<Self> {
        let bps = shares(job)?;
        ensure!(
            job.warm >= 30 * ladder_model::WARM
                && !job.frontload
                && job.policy.is_some_and(Policy::ladder),
            "ladder requires 156 completed half hours and its own calendar"
        );
        Ok(Self {
            models,
            bps,
            windows: Default::default(),
            candles: std::array::from_fn(|_| Candle::new(START)),
            plan: Default::default(),
            rng: std::array::from_fn(|i| {
                ChaCha8Rng::seed_from_u64(job.seed ^ 0x7584be31b41797d1 ^ ((i as u64) << 32))
            }),
            near: job.policy == Some(Policy::LadderNear),
            audit: job.audit,
            detail_from: if job.plan_detail {
                job.warm * 120
            } else {
                usize::MAX
            },
        })
    }
    fn decide(
        &mut self,
        w: &World,
        step: usize,
        at: usize,
        source: &mut Stream<Batch>,
        trace: &mut Progress,
    ) -> i64 {
        let mut batch = Batch {
            anchor: w.book.last,
            ..Default::default()
        };
        if let Stream::Frozen(tape) = source {
            batch.anchor = tape[at / 20].anchor;
        }
        let mut requested = 0;
        for (i, length) in LENGTH.into_iter().enumerate() {
            if !step.is_multiple_of(length) {
                continue;
            }
            match source {
                Stream::Frozen(tape) | Stream::Relative(tape) => {
                    let _: (u32, u64) = self.rng[i].gen();
                    batch.draws[i] = tape[at / 20].draws[i];
                }
                _ => batch.draws[i] = self.models.sample(i, &self.windows[i], &mut self.rng[i]),
            }
            let draw = &batch.draws[i];
            let p = Schedule::new(
                draw,
                self.models.example(i, draw),
                batch.anchor,
                length,
                self.bps[i],
                self.near,
            );
            let mut start = [0; 11];
            start[..3].copy_from_slice(&[i as i64, (step % 120 / 20) as i64, batch.anchor]);
            start[3..7].copy_from_slice(&p.total);
            start[7..9].copy_from_slice(&p.limit);
            start[9..].copy_from_slice(&p.prices[..2]);
            trace.starts.push(start);
            trace.signals.push(draw.signal);
            if step >= self.detail_from {
                trace
                    .ladder
                    .get_or_insert_with(Default::default)
                    .schedules
                    .push(p.clone());
            }
            requested += p.total[0] + p.total[1];
            self.plan[i] = Execution::start(w, i, p);
        }
        if let Stream::Save(tape) = source {
            tape.push(batch);
        }
        requested
    }
}

impl Background for Agents<'_> {
    type Record = Batch;
    const PER_MIN: usize = 6;
    const PAIR_EACH_WAVE: bool = true;

    fn setup(&self, w: &mut World) -> Inside {
        // Four IOC seats, then three independent bid/ask pairs per cohort.
        w.a.resize(w.population + 1 + 4 + 4 * 6, Account::default());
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
        source: &mut Stream<Batch>,
    ) {
        if step.is_multiple_of(20) {
            let trace = row.plans.get_or_insert_with(Default::default);
            row.requested += self.decide(w, step, at, source, trace);
        }
        for n in 0..4 {
            let i = (step + n) % 4;
            self.plan[i].act(w, i, step % LENGTH[i], self.near);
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
        let trace = row.plans.as_mut().unwrap();
        let first = w.population + 1;
        let slot = step % 120 / 20;
        for trade in &w.book.tape {
            let side = usize::from(trade.aggressor == Sell);
            let taker = trade.taker as usize;
            let maker = trade.maker as usize;
            if taker >= first {
                let i = taker - first;
                if self.audit {
                    ensure!(
                        i < 4
                            && SIGNS[side] * (trade.price - self.plan[i].schedule.limit[side]) <= 0,
                        "unexpected aggressor or price outside frozen limit"
                    );
                }
                self.plan[i].filled[side] += trade.qty;
                trace.fills[i][side] += trade.qty;
                if let Some(d) = &mut trace.ladder {
                    d.by_slot[slot][i][side] += trade.qty;
                }
            }
            if maker >= first {
                if self.audit {
                    ensure!(maker >= first + 4, "resting IOC");
                }
                let seat = maker - first - 4;
                let i = seat / 6;
                let leg = seat % 6;
                let role = 2 + leg % 2;
                if self.audit {
                    ensure!(
                        taker != first + i && leg % 2 != side,
                        "self trade or wrong passive side"
                    );
                    ensure!(
                        SIGNS[leg % 2] * (trade.price - self.plan[i].schedule.prices[leg]) <= 0,
                        "passive price outside frozen limit"
                    );
                }
                self.plan[i].filled[role] += trade.qty;
                trace.fills[i][role] += trade.qty;
                if let Some(d) = &mut trace.ladder {
                    d.by_slot[slot][i][2 + leg] += trade.qty;
                }
            }
            for bar in &mut self.candles {
                bar.update(trade.price, trade.qty);
            }
        }
        for (i, length) in LENGTH.into_iter().enumerate() {
            let p = &mut self.plan[i];
            if self.audit {
                p.audit(w, i, step % length)?;
            }
            if (step + 1).is_multiple_of(length) {
                for j in 0..6 {
                    p.cancel(w, i, j);
                }
                for r in 0..4 {
                    trace.expired[i][r] += p.schedule.total[r] - p.filled[r];
                }
                self.windows[i].push(&self.candles[i], w.book.last);
                self.candles[i] = Candle::new(w.book.last);
            } else if p.filled == p.schedule.total {
                trace.waiting[i] += 1;
            }
        }
        Ok(())
    }
}
