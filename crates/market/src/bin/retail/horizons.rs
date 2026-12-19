//! Opt-in multi-horizon background. The usual retail clock has no background hooks.
use super::*;
use serde_json::Value;
#[path = "horizons/network.rs"]
mod network;
#[path = "horizons/orders.rs"]
mod orders;
#[path = "horizons/plans.rs"]
mod plans;
#[path = "horizons/player.rs"]
pub(crate) mod player;
#[cfg(test)]
#[path = "horizons/tests.rs"]
mod tests;
#[path = "horizons/trader.rs"]
mod trader;
use network::{History, Inside, Law};
use orders::{Intent, EXTRA};
use trader::{Pilot, Strategy};

#[derive(Clone, Copy, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Job {
    seed: u64,
    retail: usize,
    makers: usize,
    private: bool,
    background_bps: u32,
    short: bool,
    direction: i64,
    dose: i64,
    capital: i64,
    warm: usize,
    #[serde(default)]
    audit: bool,
    #[serde(default)]
    idle_only: bool,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    frontload: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    policy: Option<plans::Policy>,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    plan_detail: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    execution: Option<plans::ladder::Rule>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    timed_pct: Option<u8>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    deadline_ticks: Option<u8>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    clock_weights: Option<[u16; 4]>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    volume_clock: Option<plans::ladder::VolumeClock>,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    rephase: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    burst_pct: Option<u16>,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    excess_only: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    supply_pct: Option<u8>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    display_pct: Option<u8>,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    paired: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    live_quotes: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    quote_floor: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    history: Option<plans::ladder::HistoryMode>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    coupling: Option<plans::ladder::Coupling>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    shock: Option<i64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    participation: Option<plans::ladder::Participation>,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    retail_activity: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    activity_response: Option<u32>,
}
impl Job {
    fn old_pair(self) -> bool {
        self.paired && !self.execution.is_some_and(plans::ladder::Rule::tasks)
    }
    fn config(self) -> Result<Job5> {
        ensure!(
            self.volume_clock.is_none()
                || (self.participation == Some(plans::ladder::Participation::Relative)
                    && self.coupling != Some(plans::ladder::Coupling::Volume)),
            "new activity tape requires local relative scale"
        );
        ensure!(
            !self.rephase || self.volume_clock.is_some(),
            "rephasing needs a volume clock"
        );
        ensure!(
            self.burst_pct
                .is_none_or(|p| (1..=200).contains(&p) && self.volume_clock.is_some()),
            "extra demand needs a volume clock and a percentage from 1 to 200"
        );
        ensure!(
            !self.excess_only || self.burst_pct.is_some(),
            "excess-only needs an active burst scale"
        );
        ensure!(
            self.display_pct
                .is_none_or(|v| v <= 100 && self.volume_clock.is_some()),
            "display response requires a market clock and a percentage in 0..100"
        );
        ensure!(
            self.supply_pct
                .is_none_or(|v| v <= 100 && self.volume_clock.is_some()),
            "supply response requires a volume clock and 0..=100"
        );
        ensure!(
            self.clock_weights.is_none_or(
                |v| v.iter().all(|&n| n > 0) && self.policy == Some(plans::Policy::Retrieval)
            ),
            "positive clock weights require retrieval"
        );
        ensure!(
            self.deadline_ticks
                .is_none_or(|v| (1..=32).contains(&v)
                    && self.execution.is_some_and(plans::ladder::Rule::tasks)),
            "deadline ticks need task execution and must be in 1..=32"
        );
        ensure!(
            self.timed_pct
                .is_none_or(|v| v <= 100 && self.execution.is_some_and(plans::ladder::Rule::tasks)),
            "timed share needs task execution and must be in 0..=100"
        );
        ensure!(
            self.quote_floor
                .is_none_or(|low| self.live_quotes.is_some_and(|high| low <= high)),
            "the minimum live cohort needs --live-quotes and cannot exceed it"
        );
        ensure!(
            self.activity_response.is_none_or(|n| (1..=4).contains(&n)),
            "activity response must be between 1 and 4"
        );
        ensure!(
            (!self.retail_activity && self.activity_response.is_none())
                || (self.policy == Some(plans::Policy::Retrieval)
                    && self.retail >= N
                    && self.background_bps < 10_000),
            "retail activity requires mixed retrieval with ordinary participants"
        );
        ensure!(
            self.coupling.is_none()
                || matches!(
                    self.history,
                    Some(plans::ladder::HistoryMode::Curve | plans::ladder::HistoryMode::Follow)
                ),
            "coupled retrieval needs a MACD history"
        );
        ensure!(
            self.coupling != Some(plans::ladder::Coupling::Volume)
                || self.participation == Some(plans::ladder::Participation::Relative),
            "a shared activity profile needs relative participation"
        );
        ensure!(
            self.participation.is_none() || self.policy == Some(plans::Policy::Retrieval),
            "participation is a retrieval experiment"
        );
        ensure!(
            self.participation != Some(plans::ladder::Participation::Relative)
                || self.history.is_some(),
            "relative participation requires a history mode"
        );
        ensure!(
            self.shock.is_none_or(|lots| (1..=100_000).contains(&lots)
                && self.policy == Some(plans::Policy::Retrieval)
                && !self.paired),
            "shock requires unpaired retrieval and 1..100000 lots"
        );
        ensure!(
            (self.execution.is_none() && self.history.is_none())
                || self.policy == Some(plans::Policy::Retrieval),
            "history and execution experiments require the retrieval policy"
        );
        ensure!(
            !self.paired || self.execution != Some(plans::ladder::Rule::Eager),
            "use --paired with tasks for an eager control"
        );
        ensure!(
            !self.paired || (self.idle_only && self.execution.is_some()),
            "paired execution needs an idle-only treatment"
        );
        ensure!(
            self.live_quotes.is_none_or(|n| n <= 100
                && (self.makers > 0 || self.private)
                && self.policy == Some(plans::Policy::Retrieval)),
            "live_quotes requires mixed retrieval and 0..100"
        );
        ensure!(
            !self.plan_detail || self.policy.is_some_and(plans::Policy::ladder),
            "plan_detail requires a ladder policy"
        );
        ensure!(
            (self.retail == 0 && self.makers == 0 && !self.private
                || (N..=100000).contains(&self.retail) && self.retail.is_multiple_of(10))
                && self.makers <= 8
                && (self.makers * self.retail).is_multiple_of(N)
                && (1..=10000).contains(&self.background_bps)
                && matches!(self.direction, -1 | 1)
                && (1..=100000).contains(&self.dose)
                && (1..=10_000_000_000).contains(&self.capital)
                && (30..=10000).contains(&self.warm),
            "invalid horizon job"
        );
        let mut p = json!({"seed":self.seed,"population":self.retail.max(N),"minutes":480,
           "mixed":false,"market_pct":25,"life_seconds":16,"fixed":true,
           "line_prefix":1+self.seed%4,"line_quotes":"chart_protected"});
        if self.makers > 0 || self.private {
            p["acceptance"] = json!({"resilience":{"doses":[self.dose.max(3000),self.dose.max(3000)],
              "flow":{"makers_per_4000":self.makers,"stagger":self.makers>0,
              "budget_pct":if self.private {100}else{0},
              "exit":if self.private {"behavioral"}else{"off"}}}});
        }
        if let Some(pct) = self.live_quotes.filter(|_| !self.old_pair()) {
            p["acceptance"]["resilience"]["live_pct"] = json!(pct);
        }
        let cfg: Job5 = serde_json::from_value(p)?;
        cfg.validate()?;
        Ok(cfg)
    }
}
struct Market<'a, B> {
    s: Simulation<'a>,
    bg: B,
    job: Job,
    top: Inside,
}
#[derive(Clone)]
struct Joint<'a> {
    history: History,
    rng: ChaCha8Rng,
    law: &'a Law,
    job: Job,
    depth: i64,
    block: [[i32; 5]; 20],
    actor: usize,
}
#[derive(Default, Serialize)]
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
// Keep both the original order and the inputs to the quoting rule. Freezing
// just the price would otherwise mechanically re-anchor the book every 500 ms.
#[derive(Clone, Copy)]
struct Recorded {
    absolute: Intent,
    raw: [i32; 5],
    actor: usize,
    noise: [f32; 2],
}
enum Stream<'a, R> {
    Live,
    Save(&'a mut Vec<R>),
    Frozen(&'a [R]),
    Relative(&'a [R]),
}
// Activity was fitted per 4,000 ordinary accounts in the original market.
// Here the observed tape includes the four cohorts as well. Convert only the
// activity model's *input* to whole-market units, preserving everyone else's
// history, the four native decisions and the half-second order calendar.
fn retail_rate(sim: &mut Simulation<'_>, job: Job) -> usize {
    if !job.retail_activity {
        return RATE * job.retail / N;
    }
    let history = &sim.w.history;
    let mut recent = history[history.len().saturating_sub(21)..].to_vec();
    let share = i64::from(10_000 - job.background_bps);
    for bar in &mut recent {
        bar.v = (bar.v * share + 5_000) / 10_000;
    }
    let shock = sim.noise.gen::<u8>() as usize;
    sim.activity.rate(&recent, Mode::Calibrated, shock) * job.retail / N
}

// Optional activity experiment. Each *completed* ten seconds can change the
// number of ordinary customers arriving in the following ten seconds.
// The four historical cohorts still keep their own schedules.
fn reaction_rate(
    base: usize,
    population: usize,
    power: u32,
    typical: f64,
    half: usize,
    range: i64,
) -> usize {
    let response = if half == 0 {
        1.
    } else {
        // Compare like amounts of elapsed time, with a one-tick floor.
        let normal = typical * (half as f64 / 120.).sqrt();
        ((range as f64 + 1.) / (normal + 1.)).powi(power as i32)
    };
    // A multiple of six gives exact 10s boundaries. The upper bound is
    // the reserved per-minute RNG block, the lower one permits staggered
    // maker decisions even in quiet periods.
    let min = 5 * population / N;
    let max = 4 * RATE * population / (6 * N);
    ((base as f64 * response / 6.).round() as usize).clamp(min, max) * 6
}

// Re-evaluate the reference of ordinary *limit* orders from public trades.
// One fixed account bucket per trader, no extra lottery or order. The switch
// never clamps trade prices or changes any of the four historical plans.
fn live_fraction(lo: u32, hi: u32, unit: i64, open: i64, older: i64, last: i64) -> u32 {
    let drift = (2 * (last - open).abs()).max((last - older).abs());
    // In units of one-minute move, dividing the four-minute move by two.
    // Keep all live accounts to two units, then taper to lo by four units.
    let band = 4 * unit.max(1);
    let weight = (drift - band).clamp(0, band);
    hi - ((i64::from(hi - lo) * weight + band / 2) / band) as u32
}

// The order at j * 60_000 / rate belongs to [half * 500, (half + 1) * 500).
// Rounding down here can expire orders before an earlier decision is made.
fn boundary(half: usize, rate: usize) -> usize {
    (half * rate).div_ceil(120)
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
impl Background for Joint<'_> {
    type Record = Recorded;
    const PER_MIN: usize = 120;
    fn setup(&self, w: &mut World) -> Inside {
        w.a.resize(w.population + EXTRA + 1, Account::default());
        Intent::seed(w, self.depth);
        self.history.inside
    }
    fn submit(
        &mut self,
        w: &mut World,
        row: &mut Row,
        step: usize,
        at: usize,
        source: &mut Stream<Recorded>,
    ) {
        let sub = step % 20;
        let wish = if let Stream::Frozen(tape) = source {
            tape[at].absolute
        } else {
            let (raw, actor, noise) = if let Stream::Relative(tape) = source {
                let r = tape[at];
                (r.raw, r.actor, r.noise)
            } else {
                if sub == 0 {
                    let q = self
                        .law
                        .sample(&self.history, self.job.short, self.rng.gen());
                    self.actor = q.actor;
                    self.block = *q.ticks;
                }
                (self.block[sub], self.actor, self.rng.gen())
            };
            let absolute = Intent::new(
                self.history.inside,
                raw,
                actor,
                self.job.background_bps as f32 / 10000.,
                self.law.improve(&self.history, noise[0]),
                noise[1],
            );
            if let Stream::Save(tape) = source {
                tape.push(Recorded {
                    absolute,
                    raw,
                    actor,
                    noise,
                });
            }
            absolute
        };
        row.requested += wish.active.abs();
        wish.apply(w, self.depth);
    }
    fn observe(
        &mut self,
        _: &mut World,
        _: &mut Row,
        step: usize,
        end: Inside,
        (volume, last): (i64, i64),
    ) -> Result<()> {
        self.history.observe(end, volume, last);
        if step % 20 == 19 {
            self.history.finish();
        }
        Ok(())
    }
}
impl<'a> Market<'a, Joint<'a>> {
    fn new(m: &'a Model, act: &'a Activity, law: &'a Law, j: Job) -> Result<Self> {
        ensure!(
            !j.frontload && j.policy.is_none(),
            "plan options require independent plans"
        );
        let depth = (law.depth * j.background_bps as i64 / 10000).max(1);
        Self::build(
            m,
            act,
            j,
            Joint {
                history: History::new(Inside {
                    bid: START,
                    ask: START + 1,
                    last: START,
                    bq: depth,
                    aq: depth,
                }),
                rng: ChaCha8Rng::seed_from_u64(j.seed ^ 0xb772c61e6fc3854d),
                law,
                job: j,
                depth,
                block: [[0; 5]; 20],
                actor: 0,
            },
        )
    }
}
// Both lab runs and the interactive desk advance the same market clock.
// A pause retains the rate, maker cursor and unfinished row. In particular it
// must not consume another random packet or regenerate any of the four plans.
struct Minute {
    minute: usize,
    offset: usize,
    half: usize,
    base_rate: usize,
    rate: usize,
    response: Option<(u32, f64)>,
    previous_clock: usize,
    reference: Option<(u32, u32, i64, i64)>,
    group: usize,
    groups: usize,
    row: Row,
}

trait Participant {
    fn submit(&mut self, _w: &mut World, _minute: usize, _half: usize) {}
    fn observe(&mut self, _w: &World, _step: usize) {}
    fn finish(&mut self, _w: &World) {}
}

impl Participant for Pilot {
    fn submit(&mut self, w: &mut World, minute: usize, half: usize) {
        if half.is_multiple_of(4) {
            self.act(w, minute, half / 4);
        }
    }
    fn finish(&mut self, w: &World) {
        Pilot::finish(self, w);
    }
}

impl<'a, B: Background> Market<'a, B> {
    fn build(m: &'a Model, act: &'a Activity, j: Job, bg: B) -> Result<Self> {
        Self::warm(m, act, j, bg, &mut Pilot::new(Strategy::Idle, j))
    }
    fn warm(
        m: &'a Model,
        act: &'a Activity,
        j: Job,
        bg: B,
        participant: &mut impl Participant,
    ) -> Result<Self> {
        let mut s = Simulation::new(m, act, j.config()?, &[]);
        let top = bg.setup(&mut s.w);
        let mut sim = Self { s, bg, job: j, top };
        sim.play(0, j.warm, participant, Stream::Live)?;
        Ok(sim)
    }
    fn fork(&self) -> Self {
        let s = &self.s;
        Self {
            s: Simulation {
                w: s.w.branch(),
                model: s.model,
                activity: s.activity,
                config: s.config,
                prices: s.prices.clone(),
                flow: s.flow.clone(),
                signals: s.signals.clone(),
                noise: s.noise.clone(),
                queue: s.queue.clone(),
                stats: Stats::default(),
                samples: vec![],
                elapsed: s.elapsed,
            },
            bg: self.bg.clone(),
            job: self.job,
            top: self.top,
        }
    }
    fn play(
        &mut self,
        start: usize,
        minutes: usize,
        pilot: &mut impl Participant,
        mut source: Stream<B::Record>,
    ) -> Result<Vec<Row>> {
        if let Stream::Frozen(tape) | Stream::Relative(tape) = &source {
            ensure!(
                tape.len() == minutes * B::PER_MIN,
                "incomplete reference stream"
            );
        }
        let mut rows = Vec::with_capacity(minutes);
        for minute in start..start + minutes {
            let mut state = self.begin_minute(minute, (minute - start) * 120);
            self.advance(&mut state, 120, pilot, &mut source)?;
            rows.push(self.close_minute(state)?);
        }
        pilot.finish(&self.s.w);
        Ok(rows)
    }

    fn begin_minute(&mut self, minute: usize, offset: usize) -> Minute {
        let s = &mut self.s;
        let t = s.elapsed;
        let base_rate = retail_rate(s, self.job);
        let rate = base_rate;
        let response = self.job.activity_response.map(|power| {
            let n = s.w.history.len().min(20);
            let typical = if n == 0 {
                f64::from(s.model.unit)
            } else {
                s.w.history
                    .iter()
                    .rev()
                    .take(n)
                    .map(|b| b.h - b.l)
                    .sum::<i64>() as f64
                    / n as f64
            };
            (power, typical.max(1.))
        });
        let previous_clock = s.w.clock;
        if rate > 0 {
            s.w.rng
                .set_word_pos((t * RATE * 4 * 6 * self.job.retail / N) as u128);
            s.signals.update(s.model, &s.w.history, s.config);
        }
        s.w.bar = Bar::new(s.w.book.last);
        let row = Row {
            retail_decisions: if response.is_some() {
                Some(0)
            } else {
                self.job.retail_activity.then_some(rate)
            },
            ..Default::default()
        };
        let reference = self
            .job
            .quote_floor
            .zip(self.job.live_quotes)
            .filter(|_| !self.job.old_pair())
            .map(|(lo, hi)| {
                let older = s.w.history.iter().rev().nth(3).map_or(s.w.bar.o, |b| b.c);
                (lo, hi, s.model.unit.round() as i64, older)
            });
        let groups = s.flow.as_ref().map_or(0, |f| f.groups());
        Minute {
            minute,
            offset,
            half: 0,
            base_rate,
            rate,
            response,
            previous_clock,
            reference,
            group: 0,
            groups,
            row,
        }
    }

    fn advance(
        &mut self,
        state: &mut Minute,
        end_half: usize,
        pilot: &mut impl Participant,
        source: &mut Stream<B::Record>,
    ) -> Result<()> {
        debug_assert!(state.half < end_half && end_half <= 120);
        let s = &mut self.s;
        let t = s.elapsed;
        let (mut group, groups, mut rate) = (state.group, state.groups, state.rate);
        let row = &mut state.row;
        for half in state.half..end_half {
            let step = t * 120 + half;
            let at = state.offset + half;
            let vol = s.w.bar.v;
            if let Some((power, typical)) = state.response {
                if half % 20 == 0 {
                    rate = reaction_rate(
                        state.base_rate,
                        self.job.retail,
                        power,
                        typical,
                        half,
                        s.w.bar.h - s.w.bar.l,
                    );
                    *row.retail_decisions.as_mut().unwrap() += rate / 6;
                }
            }
            if rate > 0 {
                s.expire(t * 60000 + half * 500);
            } else {
                s.w.clock += 1;
            }
            self.bg.submit(&mut s.w, row, step, at, source);
            if half % 4 == 0 {
                group = 0;
            }
            pilot.submit(&mut s.w, state.minute, half);
            if let Some((lo, hi, unit, older)) = state.reference {
                let Some(PulseStudy::Resilience { resilience }) = &mut s.config.acceptance else {
                    unreachable!("validated retail mix")
                };
                resilience.live_pct = live_fraction(lo, hi, unit, s.w.bar.o, older, s.w.book.last);
            }
            // Same count and staggered opportunity offsets as two-lines.
            let base = boundary(half / 4 * 4, rate);
            let span = boundary(half / 4 * 4 + 4, rate) - base;
            for j in boundary(half, rate)..boundary(half + 1, rate) {
                let now = t * 60000 + j * 60000 / rate;
                s.expire(now);
                s.decide(now);
                // Several maker groups can share a slot on a quiet tape.
                while group < groups && j == base + (2 * group + 1) * span / (2 * groups) {
                    s.flow.as_mut().unwrap().quote(&mut s.w, s.model, group);
                    group += 1;
                }
            }
            if self.job.audit && half % 4 == 3 {
                ensure!(group == groups, "skipped liquidity group");
            }
            let w = &mut s.w;
            let mut last = 0;
            for e in &w.book.tape {
                let id = e.taker as usize;
                let maker = e.maker as usize;
                let other = if maker <= self.job.retail {
                    0
                } else if maker <= w.population {
                    1
                } else {
                    2
                };
                let idx = if id == 0 {
                    6
                } else if id <= self.job.retail {
                    4
                } else if id <= w.population {
                    5
                } else {
                    id - w.population - 1
                };
                row.flow[idx] += e.qty;
                if id == 0 {
                    row.counterpart[other] += e.qty;
                }
                row.scalper_sides += e.qty * (i64::from(idx == 5) + i64::from(other == 1));
                last = if e.aggressor == Buy { 1 } else { -1 };
            }
            let end = Inside::read(w, self.top);
            self.top = end;
            if end.aq > 0 && end.bq > 0 {
                row.quotes += 1;
                row.depth += end.bq + end.aq;
                row.spread += end.ask - end.bid;
                if half == 119 {
                    row.mid2 = Some(end.mid2());
                }
            }
            self.bg.observe(w, row, step, end, (w.bar.v - vol, last))?;
            pilot.observe(w, state.minute * 120 + half);
            w.book.tape.clear();
        }
        state.half = end_half;
        state.group = group;
        state.rate = rate;
        Ok(())
    }

    fn close_minute(&mut self, state: Minute) -> Result<Row> {
        debug_assert_eq!(state.half, 120);
        let Minute {
            mut row,
            rate,
            previous_clock,
            ..
        } = state;
        let s = &mut self.s;
        let w = &mut s.w;
        let mut b = std::mem::take(&mut w.bar);
        row.bar = [b.o, b.h, b.l, b.c, b.v];
        row.whale = b.whale;
        row.forced = b.forced;
        for a in &w.a[s.config.population + 1..=w.population] {
            row.scalper_pos += a.pos;
            row.scalper_gross += a.pos.abs();
            row.scalper_mark += a.pos * b.c - a.ledger;
        }
        for (idx, a) in w.a[w.population + 1..].iter().enumerate() {
            row.background_pos[usize::from(idx >= 4)] += a.pos;
        }
        if self.job.audit {
            w.audit();
            let ordinary: i64 = w.a[1..=s.config.population].iter().map(|a| a.pos).sum();
            ensure!(
                ordinary + row.scalper_pos + row.background_pos.iter().sum::<i64>() + w.a[0].pos
                    == 0
                    && row.counterpart.iter().sum::<i64>() == row.flow[6],
                "bad participant accounting"
            );
            ensure!(
                b.v == row.flow.iter().sum::<i64>() && b.l > 0 && b.h >= b.c && b.l <= b.c,
                "bad bar or volume accounting"
            );
            ensure!(
                w.clock - previous_clock
                    == row
                        .retail_decisions
                        .unwrap_or(if rate == 0 { 120 } else { rate }),
                "unexpected decision count"
            );
        }
        b.v = (b.v * N as i64 + s.config.population as i64 / 2) / s.config.population as i64;
        w.history.push(b);
        s.elapsed += 1;
        Ok(row)
    }
}
fn study<B: Background>(base: &Market<B>) -> Result<Value> {
    let j = base.job;
    let mut stream = Vec::with_capacity(310 * B::PER_MIN);
    let mut idle = base.fork();
    let mut quiet = Pilot::new(Strategy::Idle, j);
    // Compare a later pulse with a first-ever pulse at the same clock phase.
    // Both get their own untreated path, including unfinished native plans.
    let mut isolated = Vec::new();
    let mut natural = if j.policy.is_some() && !j.idle_only {
        let mut rows = idle.play(0, 110, &mut quiet, Stream::Save(&mut stream))?;
        for start in [110, 160, 210, 260] {
            let single =
                idle.fork()
                    .play(start, 50, &mut Pilot::new(Strategy::Pulse, j), Stream::Live)?;
            isolated.push(
                single
                    .into_iter()
                    .map(|r| (r.bar, r.whale))
                    .collect::<Vec<_>>(),
            );
            rows.extend(idle.play(start, 50, &mut quiet, Stream::Save(&mut stream))?);
        }
        rows
    } else {
        idle.play(0, 310, &mut quiet, Stream::Save(&mut stream))?
    };
    natural.extend(idle.play(310, 170, &mut quiet, Stream::Live)?);
    let mut out = json!({"job":j,"idle":natural});
    if let Some(lots) = j.shock {
        // Observe two hours on the same initial book, changing only the
        // player's order flow in the first ten seconds of the second hour.
        let mut shock = Pilot::new(Strategy::Shock(lots), j);
        out["shock"] = json!(base.fork().play(0, 120, &mut shock, Stream::Live)?);
    }
    if j.idle_only {
        return Ok(out);
    }
    if !isolated.is_empty() {
        out["isolated"] = json!(isolated);
    }
    let mut fixed = Pilot::new(Strategy::Pulse, j);
    let frozen = base
        .fork()
        .play(0, 310, &mut fixed, Stream::Frozen(&stream))?;
    let relative = base.fork().play(
        0,
        310,
        &mut Pilot::new(Strategy::Pulse, j),
        Stream::Relative(&stream),
    )?;
    let mut live = base.fork();
    let mut buyer = Pilot::new(Strategy::Pulse, j);
    let mut active = if B::PAIR_EACH_WAVE {
        let mut rows = live.play(0, 110, &mut buyer, Stream::Live)?;
        let mut controls = Vec::new();
        // First wave already has idle. For each later wave retain the entire
        // prior inventory, queues and any unfinished native-clock instructions.
        for start in [110, 160, 210] {
            let skipped = live.fork().play(start, 50, &mut quiet, Stream::Live)?;
            controls.push(skipped.into_iter().map(|row| row.bar).collect::<Vec<_>>());
            rows.extend(live.play(start, 50, &mut buyer, Stream::Live)?);
        }
        out["without_middle"] = json!(controls);
        rows
    } else {
        live.play(0, 260, &mut buyer, Stream::Live)?
    };
    let without = live.fork().play(260, 50, &mut quiet, Stream::Live)?;
    active.extend(live.play(260, 50, &mut buyer, Stream::Live)?);
    out["frozen"] = json!(frozen);
    out["relative"] = json!(relative);
    out["live"] = json!(active);
    out["without_fifth"] = json!(without);
    for (key, style) in [("even", Strategy::Even), ("adaptive", Strategy::Adaptive)] {
        let mut trader = Pilot::new(style, j);
        let bars = base.fork().play(0, 480, &mut trader, Stream::Live)?;
        out[key] = json!({"bars":bars,"desk":trader.desk});
    }
    Ok(out)
}

fn load_models(root: &Path, code: &str) -> Result<(Model, Activity)> {
    ensure!(
        matches!(code, "v" | "l" | "pp" | "p" | "bu"),
        "unsupported product"
    );
    let mut m = Model::load(&root.join("retail-v5"), code)?;
    m.lines = Some(lines::Network::load(&root.join("retail-lines"), code)?);
    m.flow = Some(flow::Weights::load(
        &root.join("retail-flow"),
        code,
        m.unit,
    )?);
    let activity = Activity::load(&root.join("retail-v3"), code)?;
    Ok((m, activity))
}

pub(crate) fn run(
    root: &Path,
    code: &str,
    independent: bool,
    case_dir: Option<&Path>,
) -> Result<()> {
    let (m, activity) = load_models(root, code)?;
    if independent {
        let mut legacy = None;
        let mut learned = None;
        let mut ladder = None;
        let mut cases = None;
        for line in io::stdin().lock().lines() {
            let line = line?;
            // Optional array request. The Python comparison runner groups
            // only trials that have exactly the same warm-up conditions.
            if line.trim_start().starts_with('[') {
                let batch: Vec<Job> = serde_json::from_str(&line)?;
                if cases.is_none() {
                    let path =
                        case_dir.ok_or_else(|| anyhow::anyhow!("matrix needs a case directory"))?;
                    cases = Some(plans::ladder::Cases::load(path, code)?);
                }
                plans::ladder::matrix(&m, &activity, cases.as_ref().unwrap(), &batch)?;
                continue;
            }
            let job: Job = serde_json::from_str(&line)?;
            if job.policy.is_some_and(plans::Policy::ladder) {
                let bg = if job.policy.is_some_and(plans::Policy::retrieval) {
                    if cases.is_none() {
                        let path = case_dir.ok_or_else(|| {
                            anyhow::anyhow!("plans retrieval requires a case directory")
                        })?;
                        cases = Some(plans::ladder::Cases::load(path, code)?);
                    }
                    plans::ladder::Agents::historical(cases.as_ref().unwrap(), job)?
                } else {
                    if ladder.is_none() {
                        ladder = Some(plans::ladder::Models::load(
                            &root.join("retail-ladder"),
                            code,
                        )?);
                    }
                    plans::ladder::Agents::new(ladder.as_ref().unwrap(), job)?
                };
                let base = Market::build(&m, &activity, job, bg)?;
                let out = if job.paired {
                    plans::ladder::compare(&base)?
                } else {
                    study(&base)?
                };
                println!("{out}");
                continue;
            }
            let bg = if let Some(policy) = job.policy {
                if learned.is_none() {
                    learned = Some(plans::Learned::load(&root.join("retail-memory"), code)?);
                }
                let models = learned.as_mut().unwrap();
                models.prepare_policy(root, policy)?;
                plans::Agents::learned(models, job)?
            } else {
                if legacy.is_none() {
                    legacy = Some(plans::Models::load(&root.join("retail-plans"), code)?);
                }
                plans::Agents::new(legacy.as_ref().unwrap(), job)?
            };
            let base = Market::build(&m, &activity, job, bg)?;
            println!("{}", study(&base)?);
        }
        return Ok(());
    }
    let law = Law::load(&root.join("retail-horizons"), code)?;
    for line in io::stdin().lock().lines() {
        let job: Job = serde_json::from_str(&line?)?;
        let base = Market::new(&m, &activity, &law, job)?;
        println!("{}", study(&base)?);
    }
    Ok(())
}
