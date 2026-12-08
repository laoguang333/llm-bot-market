//! v4. Shared completed-bar forecasts at five time scales.
use super::*;
use serde_json::json;
use std::{hint::black_box, time::Instant};
use study::{Environment, Order};

const SCALES: [usize; 5] = [1, 5, 15, 30, 60];
const HISTORY: usize = 36060;
#[derive(Clone, Copy, Default, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
enum Regime {
    #[default]
    Base,
    Mixed,
    Hard,
    Charts,
    Signals,
    Wide,
    Uniform,
    Joint,
    Slow,
    Paced,
    Local,
    TakeNear,
    MidNear,
    StopNear,
    StopSlice,
}
impl Regime {
    fn mixed(self) -> bool {
        matches!(
            self,
            Self::Mixed | Self::Charts | Self::Signals | Self::Joint | Self::Slow
        )
    }
    fn hard(self) -> bool {
        !matches!(
            self,
            Self::Base | Self::Mixed | Self::Local | Self::TakeNear | Self::MidNear
        )
    }
}
#[derive(Clone, Copy, Default)]
pub struct Periods {
    regime: Regime,
    cache: [[f32; 4]; 5],
}
impl Periods {
    pub fn take_near(&self) -> bool {
        matches!(self.regime, Regime::Local | Regime::TakeNear)
    }
    pub fn mid_near(&self) -> bool {
        matches!(self.regime, Regime::Local | Regime::MidNear)
    }
    pub fn exit(&self, pos: i64, last: i64, unit: i64, forced: bool) -> (i64, i64) {
        let limit = if pos > 0 { 1 } else { 2 * START };
        if !forced {
            match self.regime {
                Regime::StopSlice => return ((-pos).clamp(-3, 3), limit),
                Regime::StopNear => return (-pos, (last - unit * pos.signum()).max(1)),
                _ => {}
            }
        }
        (-pos, limit)
    }
    pub fn group(&self, i: usize) -> usize {
        // Equal representation in each 400-account activity block and each
        // stop-distance class. Never derive a hidden market state from a seed.
        if self.regime == Regime::Base || self.regime == Regime::Hard {
            0
        } else {
            (i - 1) % 5
        }
    }
    pub fn awake(&self, g: usize, packet: u32) -> bool {
        !matches!(self.regime, Regime::Slow | Regime::Paced)
            || ((packet >> 1) as f64) < 2147483648. / (SCALES[g] as f64).sqrt()
    }
    pub fn inputs(&self, g: usize, short: [f32; 4], unit: f32) -> ([f32; 4], f32, f32, f32) {
        let scale = SCALES[g] as f32;
        let stop = match self.regime {
            Regime::Joint | Regime::Wide | Regime::Slow => unit * scale.sqrt(),
            Regime::Uniform => unit * SCALES.map(|s| (s as f32).sqrt()).iter().sum::<f32>() / 5.,
            _ => unit,
        };
        if self.regime == Regime::Charts && g > 0 {
            (self.cache[g], unit, 1., stop)
        } else if g > 0 && self.regime.mixed() {
            (self.cache[g], unit * scale.sqrt(), scale, stop)
        } else {
            (short, unit, 1., stop)
        }
    }
    pub fn update(&mut self, brain: &Brain, h: &[Bar], ctx: Option<study::Context>) {
        if !self.regime.mixed() {
            return;
        }
        for (g, &scale) in SCALES.iter().enumerate().skip(1) {
            if !(h.len() - 1).is_multiple_of(scale) {
                continue;
            }
            let mut x = brain.scaled(Variant::Full, h, scale);
            for (v, m) in x[..3].iter_mut().zip(ctx.unwrap().direction) {
                *v *= m;
            }
            self.cache[g] = x;
        }
    }
}

#[derive(Default, Serialize)]
pub struct Probe {
    enabled: bool,
    pub policy: u128,
    pub matching: u128,
    pub public: u128,
}
impl Probe {
    pub fn start(&self) -> Option<Instant> {
        self.enabled.then(Instant::now)
    }
    pub fn add(t: Option<Instant>, counter: &mut u128) {
        if let Some(t) = t {
            *counter += t.elapsed().as_nanos();
        }
    }
}
pub fn bench(env: &Environment, seed: u64) -> Result<()> {
    let mut rows = vec![];
    for &(n, days, scaled, profile) in &[
        (N, 240, false, false),
        (N, 20, false, true),
        (10000, 3, false, false),
        (50000, 3, false, false),
        (100000, 3, false, false),
        (N, 3, true, false),
        (10000, 3, true, false),
        (50000, 3, true, false),
        (100000, 3, true, false),
    ] {
        let mut w = World::new(seed);
        w.population = n;
        w.a.resize(n + 1, Account::default());
        w.history.reserve(345 * days + HISTORY);
        let run = |w: &mut World| {
            if scaled {
                env.scaled_step(w, n);
            } else {
                env.step(w, Order::Sweep(0));
            }
        };
        for _ in 0..670 {
            run(&mut w);
        }
        w.probe.enabled = profile;
        let initial = w.clock;
        let mut laps = vec![];
        let start = Instant::now();
        for day in 1..=days {
            for _ in 0..345 {
                run(&mut w);
            }
            if [1, 20, 240].contains(&day) {
                laps.push(start.elapsed().as_secs_f64());
            }
        }
        let elapsed = start.elapsed().as_secs_f64();
        w.audit();
        rows.push(json!({"n":n,"scaled":scaled,"days":days,"elapsed":elapsed,
            "laps":laps,"calls":w.clock-initial,"profile":w.probe,"close":w.book.last}));
    }
    let loops = 1000000;
    let start = Instant::now();
    for i in 0..loops {
        let micro = black_box([(i % 100) as f32 / 50. - 1., 1., -1.]);
        black_box(
            env.brain
                .policy(i % N + 1, black_box([0.2; 10]), [0.1; 4], micro, false),
        );
    }
    let policy = start.elapsed().as_secs_f64();
    let h = vec![Bar::new(START); 720];
    let start = Instant::now();
    for _ in 0..100000 {
        black_box(net::features(black_box(&h), env.brain.unit));
    }
    let features = start.elapsed().as_secs_f64();
    println!(
        "{}",
        json!({"seed":seed,"rows":rows,"policy":policy,"features":features})
    );
    Ok(())
}

pub fn experiment(env: &mut Environment, seed: u64) -> Result<()> {
    use Regime::*;
    let mut warm = World::new(seed);
    warm.history.reserve(HISTORY);
    for _ in 0..HISTORY {
        env.step(&mut warm, Order::Sweep(0));
    }
    warm.audit();
    // Supply indicators with a long endogenous tape, without inheriting
    // extreme price levels and exhausted accounts from the history generator.
    let shift = START - warm.book.last;
    let mut fresh = World::new(seed);
    fresh.history = std::mem::take(&mut warm.history);
    for b in &mut fresh.history {
        b.o += shift;
        b.h += shift;
        b.l += shift;
        b.c += shift;
    }
    let mut warm = fresh;
    for _ in 0..660 {
        env.step(&mut warm, Order::Sweep(0));
    }
    warm.audit();
    let mut rng = ChaCha8Rng::seed_from_u64(seed ^ 0x599c_22f1);
    let coins: Vec<_> = (0..strategies::LENGTH)
        .map(|_| if rng.gen::<bool>() { 1 } else { -1 })
        .collect();
    let mut modes = vec![];
    for regime in [
        Base, Mixed, Hard, Charts, Signals, Wide, Uniform, Joint, Slow, Paced, Local,
    ] {
        let mut base = warm.branch();
        base.periods.regime = regime;
        env.job.guards = regime.hard();
        if matches!(regime, Mixed | Signals | Joint | Slow) {
            // Existing peak P&L is stored in normalized private units.
            for (i, a) in base.a.iter_mut().enumerate().skip(1) {
                a.peak /= (SCALES[base.periods.group(i)] as f32).sqrt();
            }
        }
        for _ in 0..120 {
            env.step(&mut base, Order::Sweep(0));
        }
        base.audit();
        let mut market = vec![];
        for case in ["idle", "up", "rise", "fall"] {
            let mut w = base.branch();
            let n = if case == "idle" {
                strategies::LENGTH
            } else {
                70
            };
            for t in 0..n {
                let qty = if t < 10 { demand(case, t, 90) } else { 0 };
                env.step(&mut w, Order::Sweep(qty));
            }
            w.audit();
            let rows = record(&w.history[base.history.len()..]);
            market.push((case, rows));
        }
        let mut trials = vec![];
        if matches!(regime, Base | Mixed | Hard | Joint | Slow | Local) {
            for shock in [0, if seed.is_multiple_of(2) { -1 } else { 1 }] {
                if shock != 0 && !matches!(regime, Base | Mixed) {
                    continue;
                }
                let rows: Vec<_> = strategies::RULES
                    .iter()
                    .map(|&r| strategies::play(env, &base, r, shock, &coins, seed % 1000 <= 2))
                    .collect();
                trials.push((shock, rows));
            }
        }
        modes.push(json!({"regime":regime,"start":base.book.last,"market":market,"trials":trials}));
    }
    println!(
        "{}",
        json!({"seed":seed,"warm":warm.book.last,"modes":modes})
    );
    Ok(())
}

fn record(h: &[Bar]) -> Vec<[i64; 14]> {
    h.iter()
        .map(|b| {
            [
                b.o,
                b.h,
                b.l,
                b.c,
                b.v,
                b.stop[0],
                b.stop[1],
                b.open[0],
                b.open[1],
                b.close[0],
                b.close[1],
                b.whale,
                b.trace.unwrap().rate as i64,
                b.forced.iter().sum::<i64>(),
            ]
        })
        .collect()
}

// Same book at the instant each mechanism is switched on. A short
// one-scale history suffices here, with no multi-period variants.
pub fn diagnose(env: &mut Environment, seed: u64) -> Result<()> {
    use strategies::Rule::*;
    use Regime::*;
    let mut base = World::new(seed);
    for _ in 0..670 {
        env.step(&mut base, Order::Sweep(0));
    }
    base.audit();
    let mut modes = vec![];
    for regime in [Base, TakeNear, MidNear, Local, Hard, StopNear, StopSlice] {
        base.periods.regime = regime;
        env.job.guards = regime.hard();
        let mut w = base.branch();
        for _ in 0..strategies::LENGTH {
            env.step(&mut w, Order::Sweep(0));
        }
        w.audit();
        let market = record(&w.history[base.history.len()..]);
        let mut rows = vec![];
        if !regime.hard() {
            for rule in [Grid, ShortGrid, TouchGrid] {
                rows.push(strategies::play(
                    env,
                    &base,
                    rule,
                    0,
                    &[1; strategies::LENGTH],
                    false,
                ));
            }
        }
        modes.push(json!({"regime":regime,"bars":market,"trials":rows}));
    }
    println!(
        "{}",
        json!({"seed":seed,"start":base.book.last,"modes":modes})
    );
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn groups_balanced_and_exit_controls_keep_margin_priority() {
        let mut p = Periods {
            regime: Regime::Joint,
            ..Default::default()
        };
        let mut counts = [[0; 4]; 5];
        for i in 1..=400 {
            counts[p.group(i)][i % 4] += 1;
        }
        assert_eq!(counts, [[20; 4]; 5]);
        for sign in [-1, 1] {
            p.regime = Regime::StopNear;
            assert_eq!(
                p.exit(12 * sign, START, 4, false),
                (-12 * sign, START - 4 * sign)
            );
            p.regime = Regime::StopSlice;
            assert_eq!(p.exit(12 * sign, START, 4, false).0, -3 * sign);
            assert_eq!(p.exit(12 * sign, START, 4, true).0, -12 * sign);
        }
    }
    #[test]
    fn closed_groups_match_explicit_aggregation_and_hold_between_updates() {
        let dir = Path::new(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../../models/retail-v2"
        ));
        let brain = Brain::load(dir, "v").unwrap();
        let mut h = vec![Bar::new(START)];
        for i in 0..3600 {
            let mut b = Bar::new(START + i % 23);
            b.c += i % 5;
            b.h = b.c + 1;
            b.l -= 2;
            b.v = 20 + i % 37;
            h.push(b);
        }
        let compressed: Vec<_> = h[1..]
            .chunks_exact(5)
            .map(|x| Bar {
                o: x[0].o,
                c: x[4].c,
                h: x.iter().map(|b| b.h).max().unwrap(),
                l: x.iter().map(|b| b.l).min().unwrap(),
                v: x.iter().map(|b| b.v).sum(),
                ..Default::default()
            })
            .collect();
        let expected = brain.scaled(Variant::Full, &h, 5);
        let mut compressed_brain = Brain::load(dir, "v").unwrap();
        compressed_brain.unit *= 5f32.sqrt();
        let got = compressed_brain.forecast(Variant::Full, &compressed);
        for (a, b) in expected.into_iter().zip(got) {
            assert!((a - b).abs() < 1e-5);
        }
        let mut p = Periods {
            regime: Regime::Mixed,
            ..Default::default()
        };
        p.cache[1] = expected;
        h.push(Bar::new(START + 500));
        p.update(&brain, &h, None);
        assert_eq!(p.cache[1], expected);
    }
}
