//! Older single-clock research runs. The four-clock market uses world/clock.rs.
use super::*;
use std::{hint::black_box, time::Instant};

impl Simulation<'_> {
    pub(super) fn step(&mut self, whale: i64) -> [i64; 13] {
        self.step_with(whale, None)
    }
    pub(super) fn step_with(
        &mut self,
        whale: i64,
        instruction: Option<strategies::Instruction>,
    ) -> [i64; 13] {
        let trader_before = self.w.trader_volume - self.w.trader_passive;
        let t = self.elapsed;
        let n = self.config.population;
        let rate = self.activity.adjusted_rate(
            &self.w.history,
            if self.config.fixed {
                Mode::Fixed
            } else {
                Mode::Calibrated
            },
            self.noise.gen::<u8>() as usize,
            0.5,
            self.config.shift,
        ) * n
            / N;
        self.w.rng.set_word_pos((t * RATE * 4 * 6 * n / N) as u128);
        self.prepare_signals();
        self.w.bar = Bar::new(self.w.book.last);
        let start = self.w.a[0].pos;
        let mut next_phase = 1;
        if matches!(
            self.config.line_quotes,
            Some(quotes::Style::LiquidityCommon | quotes::Style::LiquidityGroups)
        ) {
            quotes::refresh(&mut self.signals.quote_states, self.config.seed, t);
        }
        self.stats.last_mid_twice = None;
        let groups = self.flow.as_ref().map_or(0, |s| s.groups());
        for slice in 0..30 {
            let begin = slice * rate / 30;
            let span = (slice + 1) * rate / 30 - begin;
            let mut group = 0;
            let mut next = if groups > 1 {
                begin + span / (2 * groups)
            } else {
                usize::MAX
            };
            for j in slice * rate / 30..(slice + 1) * rate / 30 {
                if next_phase < self.config.line_phases
                    && j * self.config.line_phases >= next_phase * rate
                {
                    // Sample only prints from strictly earlier opportunities. Each cohort
                    // gets one new completed minute per minute; never an intra-bar signal.
                    if t > 0 {
                        self.signals.line_close(
                            next_phase,
                            self.w.book.last,
                            self.model.lines.as_ref().unwrap(),
                            self.config,
                        );
                    }
                    next_phase += 1;
                }
                let now = t * 60000 + j * 60000 / rate;
                self.expire::<true>(now);
                if j == 0 {
                    if let Some(action) = instruction {
                        action.execute(&mut self.w);
                    }
                }
                if self.w.grid_expiry != 0 && self.w.grid_expiry == self.w.clock {
                    strategies::cancel_grid(&mut self.w);
                }
                if whale != 0 && j == slice * rate / 30 {
                    if self.config.acceptance.is_some() {
                        let due = start + whale * (slice + 1) as i64 / 30 - self.w.a[0].pos;
                        if due != 0 {
                            self.w.submit(
                                0,
                                due,
                                if due > 0 { i64::MAX } else { 1 },
                                false,
                                Reason::Normal,
                            );
                        }
                    } else {
                        study::Order::sweep(whale).execute(&mut self.w, start, slice);
                    }
                }
                self.decide::<true>(now);
                if j == next {
                    self.flow
                        .as_mut()
                        .unwrap()
                        .quote(&mut self.w, self.model, group);
                    group += 1;
                    next = begin + (2 * group + 1) * span / (2 * groups);
                }
            }
            if groups == 1 {
                self.flow
                    .as_mut()
                    .unwrap()
                    .quote(&mut self.w, self.model, 0);
            }
            // Read-only telemetry after decisions. This data never enters a model.
            let best_ask = self.w.book.price_levels(Sell).next();
            if let Some(episode) = self.w.measured.as_mut().and_then(|f| f.episode.as_mut()) {
                if let Some((_, qty, _)) = best_ask {
                    episode.ask_samples += 1;
                    episode.ask_lots += qty;
                }
            }
            if let (Some((bid, bq, _)), Some((ask, aq, _))) =
                (self.w.book.price_levels(Buy).next_back(), best_ask)
            {
                assert!(ask > bid);
                if slice == 29 && self.config.line_quotes.is_some() {
                    self.stats.last_mid_twice = Some(ask + bid);
                }
                if let Some(flow) = &mut self.w.measured {
                    flow.quotes.push([bq, aq, ask - bid]);
                }
                self.w.bar.quotes += 1;
                self.w.bar.spread += ask - bid;
                self.w.bar.depth[0] += bq;
                self.w.bar.depth[1] += aq;
            }
        }
        let w = &mut self.w;
        let mut b = std::mem::take(&mut w.bar);
        let row = [
            b.o,
            b.h,
            b.l,
            b.c,
            b.v,
            b.quotes,
            b.spread,
            b.depth[0] + b.depth[1],
            rate as i64,
            b.whale,
            b.open[0],
            b.open[1],
            b.forced[0] + b.forced[1],
        ];
        assert_eq!(
            b.v,
            b.whale.abs()
                + b.open.iter().sum::<i64>()
                + b.close.iter().sum::<i64>()
                + (w.trader_volume - w.trader_passive - trader_before)
        );
        // Actual volume remains in the output. Normalize only model history.
        b.v = (b.v * N as i64 + n as i64 / 2) / n as i64;
        w.history.push(b);
        w.book.tape.clear();
        self.elapsed += 1;
        row
    }
}

fn simulate(m: &Model, activity: &Activity, job: Job5, prefix: &[Bar]) -> serde_json::Value {
    let mut sim = Simulation::new(m, activity, job, prefix);
    for _ in 0..WARM {
        sim.step(0);
    }
    sim.w.audit();
    if let Some(plan) = job.acceptance {
        let mut result = acceptance::suite(&sim, plan);
        if matches!(
            plan,
            PulseStudy::LineWaves { .. } | PulseStudy::Resilience { .. }
        ) {
            let warm = &sim.w.history[sim.w.history.len() - WARM..];
            result["warm"] = json!({
                "close": ([1,60,480,1440,WARM].map(|t| warm[t-1].c)),
                "min":warm.iter().map(|b| b.l).min(),
                "max":warm.iter().map(|b| b.h).max(),
                "floor_minutes":warm.iter().filter(|b| b.l==1).count()
            });
        }
        return result;
    }
    sim.stats = Stats::default();
    let initial = sim.w.clock;
    let mut rows = Vec::new();
    let mut volume = 0;
    let mut checkpoints = vec![];
    let timer = Instant::now();
    for t in 0..job.minutes {
        // Keep trying to flatten any residual inventory after minute 70.
        let whale = if (10..20).contains(&t) {
            job.whale * ((t - 9) as i64) / 10 - job.whale * ((t - 10) as i64) / 10
        } else if (60..).contains(&t) && job.whale != 0 {
            let p = sim.w.a[0].pos;
            -p.signum() * p.abs().min((job.whale.abs() + 9) / 10)
        } else {
            0
        };
        let b = sim.step(whale);
        volume += b[4];
        if !job.benchmark {
            rows.push(b);
        }
        if matches!(t + 1, 345 | 1035 | 6900 | 82800) {
            checkpoints.push(timer.elapsed().as_secs_f64());
        }
    }
    let elapsed = timer.elapsed().as_secs_f64();
    sim.w.audit();
    let mut timings = vec![];
    if job.capture {
        for _ in 0..3 {
            let timer = Instant::now();
            for _ in 0..128 {
                for e in &sim.samples {
                    black_box(m.policy(black_box(e.head), black_box(e.x)));
                }
            }
            timings.push(timer.elapsed().as_secs_f64());
        }
    }
    let a = &sim.w.a[0];
    json!({"job":job,"volume":volume,"seconds":elapsed,"checkpoints":checkpoints,"opportunities":sim.w.clock-initial,
        "summary":sim.stats,"last":sim.w.book.last,"whale_position":a.pos,"whale_pnl":sim.w.book.last*a.pos-a.ledger,
        "bars":rows,"trace":sim.samples,"policy_seconds_128":timings})
}
pub(in crate::retail) fn run(
    root: &Path,
    code: &str,
    activity: &Path,
    panel: Option<&Path>,
    two_lines: Option<&Path>,
) -> Result<()> {
    let mut m = Model::load(root, code)?;
    if let Some(path) = panel {
        m.panel = Some(Panel::load(path, code, m.unit)?);
    }
    if let Some(path) = two_lines {
        m.lines = Some(lines::Network::load(path, code)?);
    }
    let activity = Activity::load(activity, code)?;
    let mut history = vec![];
    for line in io::stdin().lock().lines() {
        let j: Job5 = serde_json::from_str(&line?)?;
        j.validate()?;
        if j.flow().is_some() && m.flow.is_none() {
            let path = two_lines.ok_or_else(|| anyhow::anyhow!("missing two-line directory"))?;
            m.flow = Some(flow::Weights::load(
                &path.with_file_name("retail-flow"),
                code,
                m.unit,
            )?);
        }
        if m.lines.is_some() {
            ensure!(
                j.fixed
                    && !j.mixed
                    && !(j.line_quotes.is_some() && j.quote_at_live_trade)
                    && (1..=30).contains(&j.line_phases)
                    && (j.line_phases == 1 || (j.line_quotes.is_some() && 30%j.line_phases==0))
                    && j.line_prefix <= 4
                    && j.allocation == Allocation::Legacy
                    && matches!(
                        j.execution,
                        intent::Mode::Original | intent::Mode::LineBudget
                    )
                    && !j.capture
                    && matches!(j.acceptance, None | Some(PulseStudy::LineWaves { .. } | PulseStudy::Resilience { .. })),
                "two-lines requires fixed opportunities, mixed=false, a valid training prefix and compatible execution"
            );
        } else {
            ensure!(
                j.line_prefix == 0
                    && !matches!(j.acceptance, Some(PulseStudy::Resilience { resilience }) if resilience.live_pct > 0)
                    && j.line_phases == 1
                    && j.line_quotes.is_none()
                    && !j.mirror_line_prefix
                    && !j.neutral_line_direction
                    && !j.quote_at_live_trade
                    && j.execution != intent::Mode::LineBudget,
                "line options require two-lines"
            );
        }
        ensure!(
            j.allocation == Allocation::Legacy || m.panel.is_some(),
            "missing v6 models"
        );
        if j.mixed && history.is_empty() {
            let config = Job5 {
                fixed: true,
                shift: 0.,
                gain: 0.25,
                population: N,
                seed: 90100,
                mixed: false,
                market_pct: 25,
                life_seconds: 16,
                minutes: 3600,
                capture: false,
                allocation: Allocation::Legacy,
                execution: intent::Mode::Original,
                mirror_line_prefix: false,
                neutral_line_direction: false,
                quote_at_live_trade: false,
                line_quotes: None,
                line_phases: 1,
                line_prefix: 0,
                acceptance: None,
                benchmark: false,
                whale: 0,
            };
            // Seed indicators with independent blocks. Carry price differences
            // across joins, never exhausted portfolios or stale resting orders.
            history.reserve(PREFIX + 1);
            history.push(Bar::new(START));
            for block in 0..PREFIX / config.minutes {
                let cfg = Job5 {
                    seed: config.seed + block as u64,
                    ..config
                };
                let mut base = Simulation::new(&m, &activity, cfg, &[]);
                for _ in 0..cfg.minutes {
                    base.step(0);
                }
                base.w.audit();
                let offset = history.last().unwrap().c - START;
                for mut b in base.w.history.into_iter().skip(1) {
                    ensure!(b.l > 1, "prehistory hit the floor");
                    b.o += offset;
                    b.h += offset;
                    b.l += offset;
                    b.c += offset;
                    history.push(b);
                }
            }
            let offset = START - history[PREFIX].c;
            eprintln!(
                "{} mixed prehistory relative to launch, min/max {}/{}",
                code,
                history.iter().map(|b| b.l).min().unwrap() + offset,
                history.iter().map(|b| b.h).max().unwrap() + offset
            );
        }
        println!(
            "{}",
            simulate(&m, &activity, j, if j.mixed { &history } else { &[] })
        );
    }
    Ok(())
}
