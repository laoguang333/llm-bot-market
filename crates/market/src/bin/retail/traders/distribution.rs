//! Matched third-wave exits and counterfactuals during the all-retail release.
use super::*;
use serde_json::{json, Value};

#[derive(Clone, Copy, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Settings {
    pub(super) dose: i64,
    pub(super) responsive: bool,
    #[serde(default)]
    pub(super) bank_gains: bool,
    #[serde(default)]
    pub(super) gains_from_third: bool,
    #[serde(default)]
    pub(super) pure_exit_delay: bool,
}

pub(super) const THIRD_START: usize = 160;

pub(super) fn take_gain(i: usize, a: &Account, last: i64, scale: f32, unit: f32) -> bool {
    (i - 1) / 5 % 3 == 1
        && a.pos != 0
        && a.pnl(last) >= unit * scale.sqrt() * (4. + 2. * (((i - 1) / 15) % 4) as f32)
}

pub(super) fn reduce_loss(
    i: usize,
    a: &Account,
    last: i64,
    history: &[Bar],
    scale: f32,
    unit: f32,
) -> bool {
    if a.pos == 0 || !((i - 1) / 5).is_multiple_of(3) || history.len() < 5 {
        return false;
    }
    let distance = unit * scale.sqrt() * (2. + (((i - 1) / 15) % 4) as f32);
    let adverse = (history[history.len() - 5].c - last) as f32 * a.pos.signum() as f32;
    a.pnl(last) <= -distance && adverse >= 0.5 * distance
}

#[derive(Clone, Copy, PartialEq, Debug, Serialize)]
#[serde(rename_all = "snake_case")]
enum Third {
    Hold,
    Push,
    Sell,
    Passive,
    Mixed,
    Heavy,
}

struct Leg {
    first: usize,
    length: usize,
    target: i64,
    passive: bool,
}

fn leg(rule: Third, minute: usize, q: i64) -> Leg {
    let block = minute / 5;
    // Integer rounding preserves the total across the six cycles.
    let portion = |total: i64| total * (block + 1) as i64 / 6 - total * block as i64 / 6;
    let (first, length, target) = match rule {
        Third::Hold => (0, 30, 0),
        Third::Push => (0, 30, q),
        Third::Sell => (0, 30, -(q / 2)),
        _ if minute % 5 < 2 => (5 * block, 2, portion(q / 2)),
        _ => (
            5 * block + 2,
            3,
            -portion(if rule == Third::Heavy { 2 * q } else { q }),
        ),
    };
    Leg {
        first,
        length,
        target,
        passive: rule == Third::Passive && target < 0,
    }
}

#[derive(Clone, Copy, PartialEq)]
enum Delay {
    None,
    All,
    Initial,
}

fn tracking(
    sim: &mut Simulation,
    first_wave: usize,
    third_price: i64,
    release: bool,
    delay: Delay,
) {
    let solvent_at_stop = if release {
        let p = sim.w.book.last;
        sim.w
            .a
            .iter()
            .map(|a| (a.pos > 0 && a.pnl(p) >= 0.).then_some((a.entered, a.avg)))
            .collect()
    } else {
        vec![]
    };
    sim.w.measured.as_mut().unwrap().release = Some(ReleaseFlow {
        first_wave,
        third_price,
        solvent_at_stop,
        defer: delay != Delay::None,
        pure_exit_only: matches!(sim.config.acceptance, Some(PulseStudy::Distribution { distribution }) if distribution.pure_exit_delay),
        initial_losers: (delay == Delay::Initial).then(|| {
            sim.w
                .a
                .iter()
                .map(|a| (a.pos > 0 && a.pnl(sim.w.book.last) < 0.).then_some(a.entered))
                .collect()
        }),
        ..Default::default()
    });
}

fn tick(sim: &mut Simulation, due: i64, passive: bool) -> ([i64; 13], [i64; 15]) {
    let before = sim.w.a[0].pos;
    let due = due.max(-before);
    if passive && due < 0 {
        let p = sim.w.book.last.max(sim.w.book.best(Buy).unwrap_or(0)) + 1;
        sim.w.submit(0, due, p, true, Reason::Normal);
    }
    let mut row = sim.step(if passive { 0 } else { due });
    if passive {
        sim.w.book.cancel(std::mem::take(&mut sim.w.a[0].order));
    }
    let delta = sim.w.a[0].pos - before;
    assert!(sim.w.a[0].pos >= 0);
    assert!(delta == 0 || (delta.signum() == due.signum() && delta.abs() <= due.abs()));
    let maker = delta - row[9]; // In this experiment each minute is one-sided.
    assert!(maker == 0 || (passive && maker < 0));
    row[9] = delta;
    let b = sim.w.history.last().unwrap();
    let f = sim.w.measured.as_mut().unwrap();
    f.quotes.clear();
    let r = f.release.as_mut().unwrap();
    let metrics = [
        b.close[1],
        b.loss[1],
        b.forced[1],
        b.stop[1],
        b.close[0],
        b.loss[0],
        b.forced[0],
        b.stop[0],
        std::mem::take(&mut r.high_loss),
        std::mem::take(&mut r.new_loss),
        r.new_sellers.len() as i64,
        -maker,
        r.profit_orders[1],
        r.profit_orders[0],
        std::mem::take(&mut r.high_new_loss),
    ];
    r.profit_orders = [0; 2];
    r.new_sellers.clear();
    (row, metrics)
}

fn release(base: &Simulation, first_wave: usize, third_price: i64, delay: Delay) -> Value {
    let mut sim = base.fork();
    tracking(&mut sim, first_wave, third_price, true, delay);
    let mut bars = vec![];
    let mut flow = vec![];
    for t in 0..if delay == Delay::Initial { 20 } else { 120 } {
        if t == (if delay == Delay::Initial { 10 } else { 20 }) {
            sim.w
                .measured
                .as_mut()
                .unwrap()
                .release
                .as_mut()
                .unwrap()
                .defer = false;
        }
        let (b, f) = tick(&mut sim, 0, false);
        bars.push(b);
        flow.push(f);
    }
    sim.w.audit();
    json!({"bars":bars,"flow":flow})
}

fn third(base: &Simulation, rule: Third, q: i64, first_wave: usize) -> Value {
    let mut sim = base.fork();
    let third_price = sim.w.book.last;
    tracking(&mut sim, first_wave, third_price, false, Delay::None);
    let mut start_pos = sim.w.a[0].pos;
    let mut bars = vec![];
    let mut flow = vec![];
    for m in 0..30 {
        let l = leg(rule, m, q);
        if m == l.first {
            start_pos = sim.w.a[0].pos;
        }
        let due =
            start_pos + l.target * (m + 1 - l.first) as i64 / l.length as i64 - sim.w.a[0].pos;
        let (b, f) = tick(&mut sim, due, l.passive);
        bars.push(b);
        flow.push(f);
    }
    sim.w.audit();
    json!({"rule":rule,"bars":bars,"flow":flow,"held":sim.w.a[0].pos,
        "normal":release(&sim,first_wave,third_price,Delay::None),"defer":release(&sim,first_wave,third_price,Delay::All),
        "early":release(&sim,first_wave,third_price,Delay::Initial)})
}

fn prefix<'a>(base: &Simulation<'a>, q: i64) -> (Simulation<'a>, Vec<[i64; 13]>) {
    let mut sim = base.fork();
    let mut bars = vec![];
    let mut start = 0;
    for m in 0..THIRD_START {
        let t = m.saturating_sub(60) % 50;
        if m >= 60 && t == 0 {
            start = sim.w.a[0].pos;
        }
        let due = if m >= 60 && t < 30 {
            start + q * (t + 1) as i64 / 30 - sim.w.a[0].pos
        } else {
            0
        };
        bars.push(sim.step(due));
        sim.w.measured.as_mut().unwrap().quotes.clear();
    }
    (sim, bars)
}

pub(super) fn suite(base: &Simulation, settings: Settings) -> Value {
    let first_wave = base.w.history.len() + 60;
    let (idle, idle_prefix) = prefix(base, 0);
    let reference = third(&idle, Third::Hold, settings.dose, first_wave);
    drop(idle);
    let (sim, bars) = prefix(base, settings.dose);
    let cases = [
        Third::Hold,
        Third::Push,
        Third::Sell,
        Third::Passive,
        Third::Mixed,
        Third::Heavy,
    ]
    .map(|r| third(&sim, r, settings.dose, first_wave));
    json!({"job":base.config,"prefix":bars,"idle_prefix":idle_prefix,"idle":reference,"cases":cases})
}

/// Change only the time allowed for the same buy target; keep each starting book.
pub(super) fn pace_study(base: &Simulation, q: i64) -> Value {
    let mut states = vec![];
    for prior_dose in [0, q] {
        let (start, prefix_bars) = prefix(base, prior_dose);
        let mut cases = vec![];
        for minutes in [0, 30, 60, 120] {
            let mut sim = start.fork();
            let position = sim.w.a[0].pos;
            let mut bars = vec![];
            let mut closes = vec![];
            let mut decisions = vec![];
            for m in 0..150 {
                let buy = if m < minutes {
                    position + q * (m + 1) / minutes - sim.w.a[0].pos
                } else {
                    0
                };
                bars.push(sim.step(buy));
                let b = sim.w.history.last().unwrap();
                closes.push([b.close[0], b.close[1], b.forced[0], b.forced[1]]);
                decisions.push([sim.stats.decisions, sim.stats.changed_actions]);
                sim.w.measured.as_mut().unwrap().quotes.clear();
            }
            sim.w.audit();
            cases
                .push(json!({"minutes":minutes,"bars":bars,"closes":closes,"decisions":decisions}));
        }
        states.push(json!({"prior_dose":prior_dose,"prefix":prefix_bars,"cases":cases}));
    }
    json!({"job":base.config,"states":states})
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn personal_exits_are_symmetric_and_bounded_by_own_cost() {
        let h = vec![Bar::new(100); 5];
        let mut a = Account {
            pos: 3,
            avg: 100.,
            ..Default::default()
        };
        assert!(reduce_loss(1, &a, 94, &h, 1., 2.));
        assert!(!reduce_loss(1, &a, 102, &h, 1., 2.));
        assert!(!reduce_loss(1, &a, 94, &vec![Bar::new(94); 5], 1., 2.));
        assert!(take_gain(6, &a, 109, 1., 2.));
        a.pos = -3;
        assert!(reduce_loss(1, &a, 106, &h, 1., 2.));
        assert!(take_gain(6, &a, 91, 1., 2.));
        assert!(!take_gain(6, &a, 106, 1., 2.));
    }
    #[test]
    fn selective_delay_leaves_the_other_cohort_free_to_sell() {
        let mut w = World::new(91);
        w.bar = Bar::new(START);
        w.submit(1, -6, START, true, Reason::Normal);
        for i in [2, 3] {
            w.submit(i, 3, i64::MAX, false, Reason::Normal);
        }
        w.submit(5, -1, START - 2, true, Reason::Normal);
        w.submit(6, 1, i64::MAX, false, Reason::Normal);
        w.submit(4, 6, START - 2, true, Reason::Normal);
        let mut losers = vec![None; w.a.len()];
        losers[2] = Some(w.a[2].entered);
        let mut solvent = vec![None; w.a.len()];
        solvent[3] = Some((w.a[3].entered, START as f32));
        w.measured = Some(AcceptanceFlow {
            release: Some(ReleaseFlow {
                defer: true,
                initial_losers: Some(losers),
                solvent_at_stop: solvent,
                third_price: START,
                ..Default::default()
            }),
            ..Default::default()
        });
        w.submit(2, -2, 1, false, Reason::Margin);
        w.submit(3, -2, 1, false, Reason::Normal);
        assert_eq!((w.a[2].pos, w.a[3].pos), (3, 1));
        assert_eq!(
            w.measured
                .as_ref()
                .unwrap()
                .release
                .as_ref()
                .unwrap()
                .new_loss,
            2
        );
        w.measured
            .as_mut()
            .unwrap()
            .release
            .as_mut()
            .unwrap()
            .pure_exit_only = true;
        w.submit(2, -1, 1, false, Reason::Normal);
        assert_eq!(w.a[2].pos, 3);
        w.submit(2, -4, 1, false, Reason::Normal);
        assert_eq!(w.a[2].pos, -1);
        w.audit();
    }
    #[test]
    fn planned_sizes_and_order_types() {
        for (case, sells) in [
            (Third::Passive, 11000),
            (Third::Mixed, 11000),
            (Third::Heavy, 22000),
        ] {
            let mut totals = [0, 0];
            for m in 0..30 {
                let l = leg(case, m, 11000);
                if m == l.first {
                    totals[usize::from(l.target < 0)] += l.target.abs();
                }
                assert_eq!(l.passive, case == Third::Passive && m % 5 >= 2);
            }
            assert_eq!(totals, [5500, sells]);
        }
    }
}
