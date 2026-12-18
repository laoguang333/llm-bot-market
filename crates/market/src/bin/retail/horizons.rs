//! Opt-in multi-horizon background. The usual retail clock has no background hooks.
use super::*;
use serde_json::Value;
#[path = "horizons/network.rs"]
mod network;
#[path = "horizons/orders.rs"]
mod orders;
#[path = "horizons/plans.rs"]
mod plans;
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
}
impl Job {
    fn config(self) -> Result<Job5> {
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
impl<'a, B: Background> Market<'a, B> {
    fn build(m: &'a Model, act: &'a Activity, j: Job, bg: B) -> Result<Self> {
        let mut s = Simulation::new(m, act, j.config()?, &[]);
        let top = bg.setup(&mut s.w);
        let mut sim = Self { s, bg, job: j, top };
        sim.play(0, j.warm, &mut Pilot::new(Strategy::Idle, j), Stream::Live)?;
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
        pilot: &mut Pilot,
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
            let s = &mut self.s;
            let t = s.elapsed;
            let rate = RATE * self.job.retail / N;
            if rate > 0 {
                s.w.rng
                    .set_word_pos((t * RATE * 4 * 6 * self.job.retail / N) as u128);
                s.signals.update(s.model, &s.w.history, s.config);
            }
            s.w.bar = Bar::new(s.w.book.last);
            let mut row = Row::default();
            let mut group = 0;
            let groups = s.flow.as_ref().map_or(0, |f| f.groups());
            for half in 0..120 {
                let step = t * 120 + half;
                let at = (minute - start) * 120 + half;
                let vol = s.w.bar.v;
                if rate > 0 {
                    s.expire(t * 60000 + half * 500);
                } else {
                    s.w.clock += 1;
                }
                self.bg.submit(&mut s.w, &mut row, step, at, &mut source);
                if half % 4 == 0 {
                    group = 0;
                    pilot.act(&mut s.w, minute, half / 4);
                }
                // Same count and staggered opportunity offsets as two-lines.
                let base = boundary(half / 4 * 4, rate);
                let span = boundary(half / 4 * 4 + 4, rate) - base;
                for j in boundary(half, rate)..boundary(half + 1, rate) {
                    let now = t * 60000 + j * 60000 / rate;
                    s.expire(now);
                    s.decide(now);
                    if group < groups && j == base + (2 * group + 1) * span / (2 * groups) {
                        s.flow.as_mut().unwrap().quote(&mut s.w, s.model, group);
                        group += 1;
                    }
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
                self.bg
                    .observe(w, &mut row, step, end, (w.bar.v - vol, last))?;
                w.book.tape.clear();
            }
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
                    ordinary
                        + row.scalper_pos
                        + row.background_pos.iter().sum::<i64>()
                        + w.a[0].pos
                        == 0
                        && row.counterpart.iter().sum::<i64>() == row.flow[6],
                    "bad participant accounting"
                );
                ensure!(
                    b.v == row.flow.iter().sum::<i64>() && b.l > 0 && b.h >= b.c && b.l <= b.c,
                    "bad bar or volume accounting"
                );
                ensure!(
                    w.clock == (t + 1) * if rate == 0 { 120 } else { rate },
                    "unexpected decision count"
                );
            }
            b.v = (b.v * N as i64 + s.config.population as i64 / 2) / s.config.population as i64;
            w.history.push(b);
            s.elapsed += 1;
            rows.push(row);
        }
        pilot.finish(&self.s.w);
        Ok(rows)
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

pub(crate) fn run(
    root: &Path,
    code: &str,
    independent: bool,
    case_dir: Option<&Path>,
) -> Result<()> {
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
    if independent {
        let mut legacy = None;
        let mut learned = None;
        let mut ladder = None;
        let mut cases = None;
        for line in io::stdin().lock().lines() {
            let job: Job = serde_json::from_str(&line?)?;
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
                println!("{}", study(&base)?);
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
