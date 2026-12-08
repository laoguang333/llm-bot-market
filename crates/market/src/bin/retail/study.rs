//! Optional v3 study. A separate innovation stream drives attention, never prices.
use super::*;
use std::fs;

#[derive(Clone, Copy, Default, Serialize)]
pub(super) struct Trace {
    pub rate: usize,
    pub flat: usize,
    pub fresh: [i64; 2],
    pub add: [i64; 2],
    pub reversal: [i64; 2],
    pub passive: i64,
    pub min_fill: i64,
    pub max_fill: i64,
    pub feedback: f32,
    pub changed: usize,
}
impl Trace {
    pub fn whale_fill(&mut self, price: i64) {
        if self.min_fill == 0 || price < self.min_fill {
            self.min_fill = price;
        }
        self.max_fill = self.max_fill.max(price);
    }
}

// Account-specific evidence for trend-following vs fading. A round trip
// earns credit only when it closes, even when the closing fill is passive.
#[derive(Clone, Copy, Default)]
pub(super) struct Memory {
    style: f32,
    score: f32,
    updated: usize,
}
impl Memory {
    fn value(&self, t: usize) -> f32 {
        self.score * (-((t - self.updated) as f32) / 90.).exp()
    }
}
#[derive(Clone, Copy)]
pub(super) struct Context {
    pub memory: bool,
    pub direction: [f32; 3],
    trend: f32,
    pub(super) unit: f32,
}
impl Context {
    pub fn observe(self, a: &mut Account, n: i64, price: i64, t: usize) {
        let old = a.pos;
        let style = self.trend * n.signum() as f32;
        let pnl = a.pnl(price);
        let m = &mut a.learning;
        if old * n < 0 {
            let fraction = n.abs().min(old.abs()) as f32 / old.abs() as f32;
            let payoff = (pnl / (2. * self.unit)).tanh();
            let prior = m.value(t);
            m.score = prior + 0.35 * fraction * (payoff * m.style - prior);
            m.updated = t;
        }
        if old * (old + n) <= 0 {
            m.style = if old + n == 0 { 0. } else { style };
        } else if old * n > 0 {
            m.style =
                (old.abs() as f32 * m.style + n.abs() as f32 * style) / (old + n).abs() as f32;
        }
    }
    pub fn adjust(self, memory: &Memory, t: usize, p: &mut [f32; 3], trace: &mut Trace) {
        let bias = 1.5 * memory.value(t) * self.trend;
        if bias == 0. {
            return;
        }
        let old = p[2];
        p[0] *= (-bias).exp();
        p[2] *= bias.exp();
        let z = p.iter().sum::<f32>();
        *p = p.map(|v| v / z);
        trace.feedback += (p[2] - old).abs();
        trace.changed += 1;
    }
}

#[derive(Deserialize)]
pub(super) struct Activity {
    code: String,
    volume: f32,
    scale: f32,
    network: net::Layer,
    shocks: Vec<f32>,
    iid: Vec<f32>,
    #[serde(default)]
    center: f32,
    #[serde(default)]
    iid_center: f32,
}
impl Activity {
    pub(super) fn load(path: &Path, code: &str) -> Result<Self> {
        let model: Self = serde_json::from_slice(&fs::read(path.join(format!("{code}.json")))?)?;
        ensure!(
            model.code == code
                && model.volume > 0.
                && model.scale > 0.
                && model.shocks.len() == 256
                && model.iid.len() == 256,
            "activity metadata"
        );
        model.network.verify(6, 12, 1)?;
        Ok(model)
    }
    fn features(&self, h: &[Bar]) -> [f32; 6] {
        let mut v = 0.;
        let mut a = 0.;
        let mut x = [0.; 6];
        for (k, b) in h.iter().rev().take(20).enumerate() {
            v += (b.v.max(1) as f32 / self.volume).ln();
            a += (((b.h - b.l) as f32 / self.scale + 0.5) / 1.5).ln();
            if let Some(j) = [1, 5, 20].iter().position(|&n| n == k + 1) {
                x[j] = v / (k + 1) as f32;
                x[j + 3] = a / (k + 1) as f32;
            }
        }
        x
    }
    pub(super) fn rate(&self, h: &[Bar], mode: Mode, shock: usize) -> usize {
        self.adjusted_rate(h, mode, shock, 1., 0.)
    }
    pub(super) fn adjusted_rate(
        &self,
        h: &[Bar],
        mode: Mode,
        shock: usize,
        response: f32,
        shift: f32,
    ) -> usize {
        if !mode.variable() || h.len() <= 20 {
            return RATE;
        }
        let log_rate = if mode == Mode::Iid {
            self.iid[shock] + self.iid_center
        } else if response == 1. && shift == 0. {
            self.network.forward(&self.features(h))[0] + self.shocks[shock] + self.center
        } else {
            (self.network.forward(&self.features(h))[0] + self.center) * response
                + self.shocks[shock]
                + shift
        };
        (RATE as f32 * log_rate.exp())
            .round()
            .clamp(30., (RATE * 4) as f32) as usize
    }
}

#[derive(Clone, Copy, PartialEq, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
pub(super) enum Mode {
    Fixed,
    Memory,
    Iid,
    Flow,
    Adaptive,
    Neutral,
    Calibrated,
}
impl Mode {
    fn variable(self) -> bool {
        !matches!(self, Self::Fixed | Self::Memory)
    }
    fn memory(self) -> bool {
        matches!(self, Self::Memory | Self::Adaptive)
    }
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Request {
    seed: u64,
    mode: Mode,
    #[serde(default)]
    grid: Vec<roundtrip::Task>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    calibrate: Option<f32>,
    #[serde(default, skip_serializing_if = "is_zero")]
    observe: usize,
}
fn is_zero(n: &usize) -> bool {
    *n == 0
}

#[derive(Clone, Copy)]
pub(super) enum Order {
    Sweep(i64),
    Trader(strategies::Instruction, i64),
    // Both sides of the interval are binding, including advantageous quotes.
    Band {
        origin: i64,
        amount: i64,
        elapsed: usize,
        minutes: usize,
        lo: i64,
        hi: i64,
        release: usize,
    },
    Peg {
        goal: i64,
        price: i64,
    },
}
impl Order {
    pub fn sweep(n: i64) -> Self {
        Self::Sweep(n)
    }
    pub fn execute(self, w: &mut World, start: i64, slice: usize) {
        let (goal, lo, hi, rest) = match self {
            Self::Trader(action, whale) => {
                if slice == 0 || matches!(action, strategies::Instruction::Clear) {
                    action.execute(w);
                }
                return Self::Sweep(whale).execute(w, start, slice);
            }
            Self::Sweep(0) => return,
            Self::Sweep(n) => (start + n * (slice + 1) as i64 / 30, 1, 2 * START, false),
            Self::Band {
                origin,
                amount,
                elapsed,
                minutes,
                lo,
                hi,
                release,
            } => (
                {
                    let steps = (minutes * 30 * release / 100).max(1);
                    origin + amount * (elapsed * 30 + slice + 1).min(steps) as i64 / steps as i64
                },
                lo,
                hi,
                false,
            ),
            Self::Peg { goal, price } => {
                if w.a[0].order != 0 {
                    return;
                }
                (goal, price, price, true)
            }
        };
        let due = goal - w.a[0].pos;
        if due == 0 {
            return;
        }
        let buy = due > 0;
        if buy && w.book.best(Sell).is_some_and(|p| p < lo)
            || !buy && w.book.best(Buy).is_some_and(|p| p > hi)
        {
            return;
        }
        w.submit(0, due, if buy { hi } else { lo }, rest, Reason::Normal);
    }
}

pub(super) struct Environment<'a> {
    pub(super) brain: &'a Brain,
    activity: &'a Activity,
    pub(super) job: Job,
    mode: Mode,
    innovations: Vec<usize>,
    direction: [f32; 3],
}
impl Environment<'_> {
    // Fixed random packets per minute: a busier branch must not consume
    // tomorrow's counterparties or alter tomorrow's common innovation.
    pub fn step(&self, w: &mut World, order: Order) {
        self.controlled_step(w, order, None);
    }
    pub(super) fn scaled_step(&self, w: &mut World, n: usize) {
        let t = w.history.len() - 1;
        let rate = self
            .activity
            .rate(&w.history, self.mode, self.innovations[t]);
        // Scale decision opportunities per capita. Keep the activity
        // network's volume input in the original per-4,000 units.
        let expanded = rate * n / N;
        w.rng.set_word_pos((t * RATE * 4 * 6 * n / N) as u128);
        w.context = Some(Context {
            memory: false,
            direction: self.direction,
            trend: 0.,
            unit: self.brain.unit,
        });
        w.advance(self.brain, self.job, expanded, Order::Sweep(0));
        let b = w.history.last_mut().unwrap();
        b.v = (b.v * N as i64 + n as i64 / 2) / n as i64;
    }
    fn controlled_step(&self, w: &mut World, order: Order, fixed: Option<usize>) {
        let t = w.history.len() - 1;
        let rate = fixed.unwrap_or_else(|| {
            self.activity
                .rate(&w.history, self.mode, self.innovations[t])
        });
        if self.mode.variable() {
            w.rng.set_word_pos((t * RATE * 4 * 6) as u128);
        }
        let trend = ((w.book.last - w.history[t.saturating_sub(5)].c) as f32
            / (self.brain.unit * 5f32.sqrt()))
        .tanh();
        w.context = Some(Context {
            memory: self.mode.memory(),
            direction: self.direction,
            trend,
            unit: self.brain.unit,
        });
        w.advance(self.brain, self.job, rate, order);
    }
}
pub(super) fn research(root: &Path, code: &str, dir: &Path, kind: &str) -> Result<()> {
    let brain = Brain::load(root, code)?;
    let activity = Activity::load(dir, code)?;
    let table: serde_json::Value =
        serde_json::from_slice(&fs::read(dir.with_file_name("retail-v3-reliability.json"))?)?;
    let direction: [f32; 3] = serde_json::from_value(table[code]["weights"].clone())?;
    ensure!(
        direction.iter().all(|v| (0.0..=1.0).contains(v)),
        "invalid calibration"
    );
    for line in io::stdin().lock().lines() {
        let seed: u64 = serde_json::from_str(&line?)?;
        let mut noise = ChaCha8Rng::seed_from_u64(seed ^ 0xa9f4_b8e1_3940_122c);
        let mut env = Environment {
            direction,
            brain: &brain,
            activity: &activity,
            mode: Mode::Calibrated,
            job: Job {
                seed,
                variant: Variant::Full,
                guards: false,
                loss_only: false,
                protection: 0,
            },
            innovations: (0..90000).map(|_| noise.gen::<u8>() as usize).collect(),
        };
        match kind {
            "bench" => lab::bench(&env, seed)?,
            "experiment" => lab::experiment(&mut env, seed)?,
            "diagnose" => lab::diagnose(&mut env, seed)?,
            "confirm" => {
                let mut base = World::new(seed);
                for _ in 0..670 {
                    env.step(&mut base, Order::Sweep(0));
                }
                base.audit();
                let mut trials = vec![];
                for label in ["calibrated", "neutral"] {
                    if label == "neutral" {
                        env.direction = [0.; 3];
                    }
                    let mut rows = vec![];
                    for rule in [strategies::Rule::Breakout, strategies::Rule::Cross] {
                        rows.push(strategies::play(
                            &env,
                            &base,
                            rule,
                            0,
                            &[1; strategies::LENGTH],
                            false,
                        ));
                    }
                    trials.push((label, rows));
                }
                println!("{}", serde_json::to_string(&(seed, trials))?);
            }
            _ => anyhow::bail!("expected bench, experiment, diagnose or confirm"),
        }
    }
    Ok(())
}

pub(super) fn run(root: &Path, code: &str, activity: &Path) -> Result<()> {
    let brain = Brain::load(root, code)?;
    let calibration = activity.with_file_name("retail-v3-reliability.json");
    let mut activity = Activity::load(activity, code)?;
    let center = activity.center;
    for line in io::stdin().lock().lines() {
        let req: Request = serde_json::from_str(&line?)?;
        let direction = match req.mode {
            Mode::Neutral => [0.; 3],
            Mode::Calibrated => {
                let table: serde_json::Value = serde_json::from_slice(&fs::read(&calibration)?)?;
                let weights: [f32; 3] = serde_json::from_value(table[code]["weights"].clone())?;
                ensure!(
                    weights.iter().all(|v| (0.0..=1.0).contains(v)),
                    "invalid calibration"
                );
                weights
            }
            _ => [1.; 3],
        };
        ensure!(
            req.observe <= 1440
                && (req.observe == 0 || (req.grid.is_empty() && req.calibrate.is_none())),
            "observation window"
        );
        activity.center = req.calibrate.unwrap_or(center);
        let mut noise = ChaCha8Rng::seed_from_u64(req.seed ^ 0xa9f4_b8e1_3940_122c);
        let env = Environment {
            direction,
            brain: &brain,
            activity: &activity,
            mode: req.mode,
            job: Job {
                seed: req.seed,
                variant: Variant::Full,
                guards: false,
                loss_only: false,
                protection: 0,
            },
            innovations: (0..BURN + 30 + req.observe.max(256))
                .map(|_| noise.gen::<u8>() as usize)
                .collect(),
        };
        for task in &req.grid {
            task.validate()?;
        }
        let mut base = World::new(req.seed);
        for _ in 0..BURN + 30 {
            env.step(&mut base, Order::Sweep(0));
        }
        base.audit();
        let pre = &base.history[BURN + 1..];
        if req.observe > 0 {
            for _ in 0..req.observe {
                env.step(&mut base, Order::Sweep(0));
            }
            base.audit();
            let rows: Vec<_> = base.history[BURN + 31..]
                .iter()
                .map(|b| {
                    assert_eq!(b.whale, 0);
                    [
                        b.o,
                        b.h,
                        b.l,
                        b.c,
                        b.v,
                        b.trace.as_ref().unwrap().rate as i64,
                        b.oi,
                    ]
                })
                .collect();
            println!("{}", serde_json::to_string(&(req, rows))?);
        } else if req.calibrate.is_some() {
            let rates: usize = base.history[71..]
                .iter()
                .map(|x| x.trace.as_ref().unwrap().rate)
                .sum();
            println!("{}", rates);
        } else if req.grid.is_empty() {
            let mut runs = Vec::new();
            let mut silent_rates = [0; 70];
            let mut cases = vec!["idle", "up", "down", "rise", "fall"];
            if matches!(req.mode, Mode::Flow | Mode::Calibrated) {
                cases.extend(["locked_up", "locked_down", "locked_rise", "locked_fall"]);
            }
            for case in cases {
                let mut w = base.branch();
                let locked = case.strip_prefix("locked_");
                for (t, rate) in silent_rates.iter_mut().enumerate() {
                    if t == 10 {
                        for a in &mut w.a {
                            a.post_opened = [false; 2];
                        }
                    }
                    env.controlled_step(
                        &mut w,
                        Order::Sweep(if t < 10 {
                            demand(locked.unwrap_or(case), t, 90)
                        } else {
                            0
                        }),
                        locked.map(|_| *rate),
                    );
                    if case == "idle" {
                        *rate = w.history.last().unwrap().trace.as_ref().unwrap().rate;
                    }
                }
                w.audit();
                runs.push((case, w.history.split_off(base.history.len())));
            }
            println!("{}", serde_json::to_string(&(req, pre, runs))?);
        } else {
            let results = roundtrip::batch(&env, &base, &req.grid, brain.unit as i64);
            println!("{}", serde_json::to_string(&(req, pre, results))?);
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    fn start() -> World {
        let mut w = World::new(9);
        w.bar = Bar {
            trace: Some(Trace::default()),
            ..Bar::new(START)
        };
        w
    }
    #[test]
    fn skill_is_private_realized_and_mirrored() {
        for direction in [-1, 1] {
            let ctx = Context {
                memory: true,
                direction: [1.; 3],
                trend: direction as f32,
                unit: 4.,
            };
            let mut a = Account::default();
            ctx.observe(&mut a, direction * 3, START, 1);
            a.fill(direction * 3, START, 1);
            assert_eq!(a.learning.score, 0.);
            ctx.observe(&mut a, -direction * 3, START + 8 * direction, 3);
            a.fill(-direction * 3, START + 8 * direction, 3);
            assert!(a.learning.score > 0. && a.learning.value(93) < a.learning.value(3));
            let mut p = [0.3, 0.4, 0.3];
            let mut trace = Trace::default();
            ctx.adjust(&a.learning, 4, &mut p, &mut trace);
            assert!((p[2] - p[0]) * direction as f32 > 0.);
            assert!((p.iter().sum::<f32>() - 1.).abs() < 1e-6);
            let mut untouched = [0.3, 0.4, 0.3];
            ctx.adjust(&Account::default().learning, 4, &mut untouched, &mut trace);
            assert_eq!(untouched, [0.3, 0.4, 0.3]);
        }
    }
    #[test]
    fn reference_band_rejects_better_outside_prints_and_honors_partial_queue() {
        let mut w = start();
        w.submit(1, -2, START - 1, true, Reason::Normal);
        w.submit(2, -2, START, true, Reason::Normal);
        let order = Order::Band {
            origin: 0,
            amount: 5,
            elapsed: 0,
            minutes: 1,
            lo: START,
            hi: START,
            release: 0,
        };
        order.execute(&mut w, 0, 0);
        assert_eq!(w.a[0].pos, 0);
        w.book.cancel(w.a[1].order);
        order.execute(&mut w, 0, 1);
        assert_eq!(w.a[0].pos, 2);
        w.submit(3, 1, START, true, Reason::Normal);
        Order::Peg {
            goal: 5,
            price: START,
        }
        .execute(&mut w, 2, 2);
        w.submit(4, -3, START, false, Reason::Normal);
        let trace = w.bar.trace.as_ref().unwrap();
        assert_eq!(
            (trace.passive, w.a[3].pos, w.a[0].pos, w.bar.whale),
            (2, 1, 4, 4)
        );
        assert_eq!(trace.fresh[1], 3);
        w.audit();
    }
    #[test]
    fn fixed_price_refuses_unwilling_orders_and_conserves_inventory() {
        let mut w = start();
        w.fixed_price = Some(START);
        w.submit(0, 5, START, true, Reason::Normal);
        w.submit(1, -5, START + 1, true, Reason::Normal);
        assert_eq!(w.bar.v, 0);
        w.submit(2, -5, START - 3, false, Reason::Normal);
        assert_eq!((w.bar.v, w.bar.whale, w.book.last), (5, 5, START));
        w.submit(0, -5, START, true, Reason::Normal);
        w.submit(3, 5, START + 10, false, Reason::Normal);
        assert_eq!(
            (w.a[0].ledger, w.a[0].pos, w.bar.whale, w.bar.v),
            (0, 0, 0, 10)
        );
        w.audit();
    }
    #[test]
    fn participation_uses_only_prior_twenty_and_realigns_random_packets() {
        let dir = Path::new(concat!(env!("CARGO_MANIFEST_DIR"), "/../../models"));
        let model = Activity::load(&dir.join("retail-v3"), "v").unwrap();
        let brain = Brain::load(&dir.join("retail-v2"), "v").unwrap();
        let mut h = vec![Bar::new(START); 21];
        for x in &mut h {
            x.v = 142;
            x.h += 7;
        }
        h[0].v = 100000;
        h[20].v = 284;
        let features = model.features(&h);
        for (a, b) in features
            .iter()
            .zip([2f32.ln(), 2f32.ln() / 5., 2f32.ln() / 20., 0., 0., 0.])
        {
            assert!((a - b).abs() < 1e-6);
        }
        let env = Environment {
            direction: [1.; 3],
            brain: &brain,
            activity: &model,
            mode: Mode::Flow,
            job: Job {
                seed: 9,
                variant: Variant::Full,
                guards: false,
                loss_only: false,
                protection: 0,
            },
            innovations: vec![127; 4],
        };
        let mut x = start();
        let mut y = x.branch();
        env.controlled_step(&mut x, Order::Sweep(0), Some(30));
        env.controlled_step(&mut y, Order::Sweep(0), Some(720));
        env.controlled_step(&mut x, Order::Sweep(0), Some(180));
        env.controlled_step(&mut y, Order::Sweep(0), Some(180));
        assert_eq!(x.rng.gen::<u64>(), y.rng.gen::<u64>());
    }
}
