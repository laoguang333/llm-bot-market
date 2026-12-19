//! Standalone v2 experiment and original retail clock.
use super::*;

/// Older lab and research commands retain their original positional arguments.
pub(crate) fn run(args: &[String]) -> Result<()> {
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

impl World {
    fn retail(&mut self, brain: &Brain, job: Job, forecast: [f32; 4]) {
        if self.grid_expiry == self.clock {
            strategies::cancel_grid(self);
        }
        let slot = self.clock % LIFE;
        let old = std::mem::take(&mut self.expiry[slot]);
        if old != 0 {
            self.book.cancel(old);
        }
        // Consume a fixed random packet even on an inactive decision.
        let r: [u32; 6] = self.rng.gen();
        let u = |k: usize| (r[k] >> 8) as f32 / 16777216.;
        let i = 1 + r[0] as usize
            % if r[1].is_multiple_of(2) {
                self.population / 10
            } else {
                self.population
            };
        let group = self.periods.group(i);
        if !self.periods.awake(group, r[1]) {
            return;
        }
        let (forecast, unit, scale, stop) = self.periods.inputs(group, forecast, brain.unit);
        let a = &mut self.a[i];
        if a.order != 0 {
            self.book.cancel(std::mem::take(&mut a.order));
        }
        let last = self.book.last;
        let t = self.history.len();
        let private = a.private(last, t, unit, scale);
        let pos = a.pos;
        let equity = 40_000 + pos * last - a.ledger;
        let cap = (equity / (last / 10).max(1)).clamp(0, 36);
        let forced = pos.abs() > cap;
        let protected = job.guards || ((i * 37) % 100) < job.protection as usize;
        let guard = protected && pos != 0 && a.pnl(last) <= -stop * (2. + (i % 4) as f32);
        if forced || guard {
            let (qty, limit) = self.periods.exit(pos, last, brain.unit as i64, forced);
            self.submit(
                i,
                qty,
                limit,
                false,
                if forced {
                    Reason::Margin
                } else {
                    Reason::Guard
                },
            );
            return;
        }
        let (b, bq, _) = self
            .book
            .price_levels(Buy)
            .next_back()
            .unwrap_or((last - 1, 0, 0));
        let (s, sq, _) = self
            .book
            .price_levels(Sell)
            .next()
            .unwrap_or((last + 1, 0, 0));
        let micro = [
            (bq - sq) as f32 / (bq + sq).max(1) as f32,
            (s - b - 1).clamp(0, 5) as f32,
            (2 * last - b - s).clamp(-1, 1) as f32,
        ];
        let timer = self.probe.start();
        let (mut p, active) =
            brain.policy((i - 1) % N + 1, private, forecast, micro, job.loss_only);
        lab::Probe::add(timer, &mut self.probe.policy);
        if let Some(trace) = &mut self.bar.trace {
            if pos == 0 {
                trace.flat += 1;
                if let Some(ctx) = self.context.filter(|c| c.memory) {
                    ctx.adjust(&a.learning, t, &mut p, trace);
                }
            }
        }
        let sign = if u(2) < p[0] {
            -1
        } else if u(2) < p[0] + p[1] {
            return;
        } else {
            1
        };
        let qty = (1 + r[3] as i64 % 5).min(cap - sign * pos);
        if qty <= 0 {
            return;
        }
        // The placement kernel is common to all variants. No inventory or
        // directional signal here. More active prints favor immediate orders.
        let cross = u(4) < 0.12 + 0.38 * active;
        // Sensitivity only. Normal agents need a nearby quote before they
        // will cross or use a two-sided midpoint. No synthetic replacement.
        let near = self.periods.take_near();
        let radius = brain.unit as i64;
        if near && cross && (if sign > 0 { s - last } else { last - b }) > radius {
            return;
        }
        let price = if cross {
            if sign > 0 {
                s
            } else {
                b
            }
        } else {
            let away = (u(5) * brain.unit * 0.75) as i64;
            let twice_mid = if bq > 0
                && sq > 0
                && (!self.periods.mid_near() || (s - last <= radius && last - b <= radius))
            {
                b + s
            } else {
                2 * last
            };
            if sign > 0 {
                (twice_mid / 2).min(s - 1) - away
            } else {
                ((twice_mid + 1) / 2).max(b + 1) + away
            }
        };
        self.submit(i, sign * qty, price.max(1), !cross, Reason::Normal);
    }
    pub(super) fn minute(&mut self, brain: &Brain, job: Job, external: i64) {
        self.advance(brain, job, RATE, study::Order::sweep(external));
    }
    pub(super) fn advance(&mut self, brain: &Brain, job: Job, rate: usize, order: study::Order) {
        let timer = self.probe.start();
        let mut forecast = brain.forecast(job.variant, &self.history);
        if let Some(ctx) = self.context {
            for (v, m) in forecast[..3].iter_mut().zip(ctx.direction) {
                *v *= m;
            }
        }
        self.periods.update(brain, &self.history, self.context);
        lab::Probe::add(timer, &mut self.probe.public);
        self.bar = Bar::new(self.book.last);
        if self.context.is_some() {
            self.bar.trace = Some(study::Trace {
                rate,
                ..Default::default()
            });
        }
        let start = self.a[0].pos;
        for slice in 0..30 {
            for k in slice * rate / 30..(slice + 1) * rate / 30 {
                self.clock += 1;
                if k == slice * rate / 30 {
                    order.execute(self, start, slice);
                }
                self.retail(brain, job, forecast);
            }
            if let (Some((b, q, _)), Some((s, r, _))) = (
                self.book.price_levels(Buy).next_back(),
                self.book.price_levels(Sell).next(),
            ) {
                assert!(b < s);
                self.bar.quotes += 1;
                self.bar.depth[0] += q;
                self.bar.depth[1] += r;
                self.bar.spread += s - b;
            }
        }
        self.bar.oi = self.a.iter().map(|a| a.pos.max(0)).sum();
        self.history.push(std::mem::take(&mut self.bar));
        self.book.tape.clear();
    }
}

pub(super) fn demand(case: &str, t: usize, size: i64) -> i64 {
    match case {
        "up" if t == 9 => size,
        "down" if t == 9 => -size,
        "rise" | "concentrated" => size / 3,
        "fall" => -size / 3,
        "breakout" if t >= 8 => size / 2,
        "retry" if !(3..7).contains(&t) => size / 2,
        _ => 0,
    }
}
const CASES: [&str; 9] = [
    "idle",
    "up",
    "down",
    "rise",
    "fall",
    "breakout",
    "retry",
    "concentrated",
    "concentrated_idle",
];
#[derive(Serialize)]
pub(super) struct Run {
    job: Job,
    size: i64,
    pre: Vec<Bar>,
    runs: Vec<(&'static str, Vec<Bar>)>,
}
pub(super) fn simulate(m: &Brain, job: Job) -> Run {
    let mut base = World::new(job.seed);
    for _ in 0..BURN + 30 {
        base.minute(m, job, 0);
    }
    base.audit();
    let pre = base.history[base.history.len() - 30..].to_vec();
    let size = 90;
    let mut runs = vec![];
    for case in CASES {
        let mut w = base.branch();
        if case.starts_with("concentrated") {
            // Reset reference costs only. Preserve positions and economic equity.
            for a in &mut w.a[1..] {
                a.avg = w.book.last as f32;
                a.peak = 0.;
            }
        }
        for t in 0..10 {
            w.minute(m, job, demand(case, t, size));
        }
        for a in &mut w.a {
            a.post_opened = [false, false];
        }
        for _ in 0..60 {
            w.minute(m, job, 0);
        }
        w.audit();
        runs.push((case, w.history.split_off(base.history.len())));
    }
    Run {
        job,
        size,
        pre,
        runs,
    }
}
