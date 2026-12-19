//! One finite, two-sided cohort on each clock. A Draw plus its anchor and
//! immutable model library determines the whole plan on all paired branches.
use super::*;
mod calendar;
mod curve;
pub(in super::super) use calendar::VolumeClock;
mod diagnostics;
mod execution;
#[cfg(test)]
pub(in super::super) use execution::MAKER_SEATS;
mod tasks;
pub(super) use tasks::Outcomes;
mod matrix;
pub(in super::super) use matrix::matrix;
mod ladder_model;
mod retrieval;
mod schedule;
use execution::Execution;
pub(in super::super) use ladder_model::Models;
use ladder_model::Window;
pub(in super::super) use retrieval::{Cases, Coupling, HistoryMode};
use schedule::Schedule;
#[cfg(test)]
mod tests;

/// One rule for all four clocks, fixed before the first order.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub(in super::super) enum Rule {
    #[default]
    Original,
    Capped,
    Recover,
    Eager,
    Tasks,
    Curve,
}
impl Rule {
    pub(in super::super) fn tasks(self) -> bool {
        matches!(self, Self::Tasks | Self::Eager | Self::Curve)
    }
}

/// A participation change recruits more or fewer members on both sides
/// together. Only a native decision can set this scale, never a child order.
#[derive(Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub(in super::super) enum Participation {
    Pulse,
    Relative,
}

#[derive(Clone, Copy)]
struct Search {
    random: bool,
    history: Option<HistoryMode>,
    coupling: Option<Coupling>,
    participation: Option<Participation>,
}

#[derive(Default, Clone, Copy)]
struct Draw {
    participation_bps: Option<i64>,
    seed: u64,
    index: usize,
    flip: usize,
    group: usize,
    distance2: i32,
    atr20: i64,
    amount: [i64; 4],
    signal: [f32; 4],
    search: Option<retrieval::Decision>,
    session: Option<calendar::Target>,
}

#[derive(Default, Clone, Copy)]
pub(in super::super) struct Batch {
    anchor: i64,
    draws: [Draw; 4],
}

#[derive(Clone, Serialize, Default)]
pub(super) struct Detail {
    // Same order as Progress::starts. All fields on a schedule are fixed
    // before the first order. Only by_slot is populated after decisions.
    schedules: Vec<Schedule>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    cases: Vec<retrieval::Origin>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    closed: Vec<Vec<([i64; 5], [f32; 3])>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    audit: Option<diagnostics::Audit>,
    // Audit fills [half-second, clock, objective, side, lots, price].
    // Negative lots identify a passive fill. Only the audit populates this.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    task_fills: Vec<[i64; 6]>,
    // Indices within task_fills that came from the second near queue.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    reserve_fills: Vec<usize>,
    // Ten-second slot x clock x [deadline buy, deadline sell, six optional legs].
    by_slot: [[[i64; 8]; 4]; 6],
}

#[derive(Clone, Copy)]
enum Library<'a> {
    Neural(&'a Models),
    Historical(&'a Cases, Search),
}

#[derive(Clone)]
pub(in super::super) struct Agents<'a> {
    models: Library<'a>,
    // A packed historical label only needs to live through schedule creation.
    scratch: ladder_model::Example,
    windows: [Window; 4],
    cursors: [retrieval::Cursor; 4],
    calendar: Option<calendar::Calendar>,
    rephase: bool,
    display_pct: Option<u8>,
    candles: [Candle; 4],
    plan: [Execution; 4],
    rng: [ChaCha8Rng; 4],
    bps: [i64; 4],
    warm_bps: [i64; 4],
    near: bool,
    rule: Rule,
    #[cfg(test)]
    curve_control: curve::Control,
    timed_pct: u8,
    deadline_ticks: u8,
    retail: usize,
    audit: bool,
    detail_from: usize,
}

impl<'a> Agents<'a> {
    pub(in super::super) fn new(models: &'a Models, job: Job) -> Result<Self> {
        ensure!(
            !job.policy.is_some_and(Policy::retrieval),
            "use the case library"
        );
        Self::create(Library::Neural(models), job)
    }
    pub(in super::super) fn historical(cases: &'a Cases, job: Job) -> Result<Self> {
        ensure!(
            job.history.is_some() == cases.extended(),
            "history mode requires a v2 or v3 book and vice versa"
        );
        ensure!(
            (job.coupling.is_none() && job.volume_clock.is_none()) || cases.linked(),
            "cross-clock searches require a linked v3 archive"
        );
        ensure!(
            job.volume_clock.is_none() || cases.sessions.is_some(),
            "prepare the session archive first"
        );
        ensure!(
            job.policy.is_some_and(Policy::retrieval),
            "expected retrieval policy"
        );
        if job.volume_clock == Some(VolumeClock::Quantile) {
            cases.prepare_quantiles();
        }
        Self::create(
            Library::Historical(
                cases,
                Search {
                    random: job.policy == Some(Policy::RetrievalRandom),
                    history: job.history,
                    coupling: job.coupling,
                    participation: job.participation,
                },
            ),
            job,
        )
    }
    fn create(models: Library<'a>, job: Job) -> Result<Self> {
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
            warm_bps: shares(Job {
                clock_weights: None,
                ..job
            })?,
            windows: Default::default(),
            scratch: Default::default(),
            cursors: Default::default(),
            calendar: job.volume_clock.map(|clock| {
                calendar::Calendar::new(
                    clock,
                    job.seed,
                    job.burst_pct.unwrap_or(0),
                    job.excess_only,
                    job.supply_pct.unwrap_or(100),
                )
            }),
            rephase: job.rephase,
            display_pct: job.display_pct,
            candles: std::array::from_fn(|_| Candle::new(START)),
            plan: Default::default(),
            rng: std::array::from_fn(|i| {
                ChaCha8Rng::seed_from_u64(job.seed ^ 0x7584be31b41797d1 ^ ((i as u64) << 32))
            }),
            near: job.policy == Some(Policy::LadderNear),
            rule: if job.paired && job.execution == Some(Rule::Curve) {
                Rule::Tasks
            } else if job.paired && job.execution.is_some_and(Rule::tasks) {
                Rule::Eager
            } else if job.paired {
                Rule::Original
            } else {
                job.execution.unwrap_or_default()
            },
            retail: job.retail,
            #[cfg(test)]
            curve_control: Default::default(),
            timed_pct: job.timed_pct.unwrap_or(25),
            deadline_ticks: job.deadline_ticks.unwrap_or(1),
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
        let warm = self.windows[3].count < ladder_model::WARM;
        let sessions = match self.models {
            Library::Historical(m, _) if self.calendar.is_some() && !warm => m.sessions.as_ref(),
            _ => None,
        };
        // Freeze parent pools before child searches. Independent clocks use
        // separate RNGs. Keep the execution and trace order unchanged.
        for (i, length) in LENGTH.into_iter().enumerate().rev() {
            if !step.is_multiple_of(length) {
                continue;
            }
            match source {
                Stream::Frozen(tape) | Stream::Relative(tape) => {
                    let _: (u32, u64) = self.rng[i].gen();
                    batch.draws[i] = tape[at / 20].draws[i];
                }
                _ => {
                    batch.draws[i] = match self.models {
                        Library::Neural(m) => m.sample(i, &self.windows[i], &mut self.rng[i]),
                        Library::Historical(m, search) => m.sample(
                            i,
                            &self.windows,
                            &mut self.rng[i],
                            search,
                            &mut self.cursors,
                            step,
                        ),
                    };
                    if let (Some(book), Library::Historical(cases, _)) = (sessions, self.models) {
                        let calendar = self.calendar.as_mut().unwrap();
                        if i == 3 {
                            let row = batch.draws[i].index;
                            calendar.begin(book, row, || cases.parent_minutes(row));
                        }
                        calendar.apply(book, i, step / 120 % 30, &mut batch.draws[i]);
                    }
                }
            }
        }
        let mut requested = 0;
        let bps = if warm { self.warm_bps } else { self.bps };
        for (i, length) in LENGTH.into_iter().enumerate() {
            if !step.is_multiple_of(length) {
                continue;
            }
            let draw = &batch.draws[i];
            let example = match self.models {
                Library::Neural(m) => m.example(i, draw),
                Library::Historical(m, _) => m.example(i, draw, &mut self.scratch),
            };
            let active = draw.participation_bps.unwrap_or(10000);
            let passive = draw.session.map_or(active, |s| s.passive_bps);
            // Additional patient demand may arrive in smaller displayed
            // slices. The total eligible amount and hard limits do not move.
            let display = match (draw.session, self.display_pct) {
                (Some(target), Some(pct)) => target.display_scale(active, pct),
                _ => passive,
            };
            let mut p = Schedule::new(
                draw,
                example,
                batch.anchor,
                length,
                [active, passive, display].map(|factor| (bps[i] * factor + 5000) / 10000),
                self.near,
            );
            if self.rephase {
                if let (Some(target), Library::Historical(cases, _)) = (draw.session, self.models) {
                    target.rephase(sessions.unwrap(), i, &mut p, |row| {
                        cases.parent_minutes(row)
                    });
                }
            }
            // All variants start the trial from the same warmed book.
            let rule = if self.rule.tasks() && warm {
                Rule::Recover
            } else {
                self.rule
            };
            p.execution(rule, example.atr20);
            if rule.tasks() {
                p.chase = Some([1, i64::from(self.deadline_ticks)]);
                p.objectives(i, batch.anchor, self.timed_pct);
                if rule == Rule::Curve {
                    p.curve = Some(curve::Curve::new(i, p.radius20));
                    #[cfg(test)]
                    self.curve_control.apply(p.curve.as_mut().unwrap());
                }
            }
            let mut start = [0; 11];
            start[..3].copy_from_slice(&[i as i64, (step % 120 / 20) as i64, batch.anchor]);
            start[3..7].copy_from_slice(&p.total);
            start[7..9].copy_from_slice(&p.limit);
            start[9..].copy_from_slice(&p.prices[..2]);
            trace.starts.push(start);
            trace.signals.push(draw.signal);
            if step >= self.detail_from {
                let detail = trace.ladder.get_or_insert_with(Default::default);
                detail.schedules.push(p.clone());
                if let Library::Historical(cases, search) = self.models {
                    detail.cases.push(cases.origin(i, draw));
                    // Even a frozen replay sees its own fills. In that arm
                    // the source decision is copied from idle, not recomputed.
                    if search.history.is_some() {
                        detail
                            .closed
                            .push(self.windows[i].trace(w.book.last, step == self.detail_from));
                    }
                }
            }
            requested += p.total[0] + p.total[1];
            self.plan[i] = Execution::start(w, i, p);
            self.plan[i].rule = rule;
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
        // One IOC account per clock, followed by the independent maker seats.
        w.a.resize(
            w.population + 1 + 4 + 4 * self.rule.seats(),
            Account::default(),
        );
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
            let time = step % LENGTH[i];
            if self.audit
                && step >= self.detail_from
                && time >= LENGTH[i] - 2
                && !self.plan[i].rule.tasks()
            {
                let detail = row.plans.as_mut().unwrap().ladder.as_mut().unwrap();
                detail.audit.get_or_insert_with(Default::default).deadline(
                    w,
                    i,
                    step,
                    time,
                    &self.plan[i],
                );
            }
            self.plan[i].act(w, i, time, self.near);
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
        if self.audit && step >= self.detail_from {
            let detail = trace.ladder.as_mut().unwrap();
            detail
                .audit
                .get_or_insert_with(Default::default)
                .trades(w, self.retail, step);
        }
        let first = w.population + 1;
        let slot = step % 120 / 20;
        for (idx, trade) in w.book.tape.iter().enumerate() {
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
                let p = &mut self.plan[i];
                if p.rule.tasks() {
                    let task = p.taker_task(idx, side, trade.qty);
                    p.score(task, side, trade.qty, trade.price);
                    if self.audit {
                        if task == 1 {
                            ensure!(
                                SIGNS[side] * (trade.price - p.schedule.prices[side]) <= 0,
                                "timed limit"
                            );
                        }
                        if let Some(d) = &mut trace.ladder {
                            d.task_fills.push([
                                (step % 120) as i64,
                                i as i64,
                                task as i64,
                                side as i64,
                                trade.qty,
                                trade.price,
                            ]);
                        }
                    }
                }
                p.filled[side] += trade.qty;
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
                let (i, physical) = execution::owner(seat);
                // Both near queues are funded and scored against the same mandate.
                let leg = execution::mandate(physical);
                let s = leg % 2;
                let timed = leg >= 6;
                if timed {
                    trace.timed_maker.get_or_insert_with(Default::default)[i][s] += trade.qty;
                }
                let role = if timed { s } else { 2 + s };
                if self.audit {
                    ensure!(
                        taker != first + i && leg % 2 != side,
                        "self trade or wrong passive side"
                    );
                    ensure!(
                        SIGNS[s]
                            * (trade.price
                                - self.plan[i].schedule.prices[if timed { s } else { leg }])
                            <= 0,
                        "passive price outside frozen limit"
                    );
                }
                let p = &mut self.plan[i];
                if p.rule.tasks() {
                    let task = if timed { 1 } else { 2 + leg / 2 };
                    p.score(task, s, -trade.qty, trade.price);
                    if self.audit {
                        if let Some(d) = &mut trace.ladder {
                            if physical >= 8 {
                                d.reserve_fills.push(d.task_fills.len());
                            }
                            d.task_fills.push([
                                (step % 120) as i64,
                                i as i64,
                                task as i64,
                                s as i64,
                                -trade.qty,
                                trade.price,
                            ]);
                        }
                    }
                }
                p.filled[role] += trade.qty;
                trace.fills[i][role] += trade.qty;
                if let Some(d) = &mut trace.ladder {
                    d.by_slot[slot][i][if timed { s } else { 2 + leg }] += trade.qty;
                }
            }
            for bar in &mut self.candles {
                bar.update(trade.price, trade.qty);
            }
        }
        if self.audit && self.plan[0].rule == Rule::Curve {
            diagnostics::curve_queues(w, &self.plan)?;
        }
        for (i, length) in LENGTH.into_iter().enumerate() {
            let p = &mut self.plan[i];
            if self.audit {
                p.audit(w, i, step % length)?;
            }
            if p.rule.tasks() {
                p.settle(w, i, step % length, trace);
            }
            if (step + 1).is_multiple_of(length) {
                for j in 0..p.rule.seats() {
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

/// Begin on the *same* warmed book. The matched arm reuses all source
/// choices, lot allocations, ATRs and calendar seeds. Only prices re-anchor.
pub(in super::super) fn compare(base: &Market<Agents<'_>>) -> Result<Value> {
    let job = base.job;
    let mut tape = Vec::new();
    let quiet = || Pilot::new(Strategy::Idle, job);
    let reference = base
        .fork()
        .play(0, 480, &mut quiet(), Stream::Save(&mut tape))?;
    let mut changed = base.fork();
    changed.bg.rule = job.execution.unwrap();
    changed.bg.setup(&mut changed.s.w);
    changed.job.paired = false;
    changed.s.config = changed.job.config()?;
    let matched = changed
        .fork()
        .play(0, 480, &mut quiet(), Stream::Relative(&tape))?;
    let idle = changed.play(0, 480, &mut quiet(), Stream::Live)?;
    Ok(json!({"job":job, "reference":reference, "matched":matched, "idle":idle}))
}
