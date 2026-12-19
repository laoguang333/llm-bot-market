use super::*;

fn model() -> Result<Models> {
    Models::load(
        &Path::new(env!("CARGO_MANIFEST_DIR")).join("../../models/retail-plans"),
        "p",
    )
}
fn world() -> World {
    let mut w = World::new(87);
    w.a.resize(w.population + 13, Account::default());
    w.bar = Bar::new(START);
    w
}
pub(super) fn job() -> Job {
    Job {
        seed: 88,
        retail: 0,
        makers: 0,
        private: false,
        background_bps: 10000,
        short: false,
        direction: 1,
        dose: 6000,
        capital: 32_000_000,
        warm: 30,
        audit: true,
        idle_only: false,
        frontload: false,
        policy: None,
        plan_detail: false,
        execution: None,
        timed_pct: None,
        deadline_ticks: None,
        clock_weights: None,
        volume_clock: None,
        rephase: false,
        burst_pct: None,
        excess_only: false,
        supply_pct: None,
        display_pct: None,
        paired: false,
        live_quotes: None,
        quote_floor: None,
        history: None,
        coupling: None,
        shock: None,
        participation: None,
        retail_activity: false,
        activity_response: None,
    }
}
#[test]
fn faster_release_only_changes_long_clock_eligibility() -> Result<()> {
    let models = model()?;
    let w = world();
    let mut a = Agents::new(&models, job())?;
    let mut b = Agents::new(
        &models,
        Job {
            frontload: true,
            ..job()
        },
    )?;
    for p in [&mut a, &mut b] {
        p.decide(&w, 0, 0, &mut Stream::Live, &mut Progress::default());
    }
    for i in 0..4 {
        let (x, y) = (&a.plan[i], &b.plan[i]);
        assert_eq!(x.total, y.total);
        assert_eq!(x.limit, y.limit);
        assert_eq!(x.slots, y.slots);
        for k in 0..4 {
            assert_eq!(y.released(k, x.total[k]), x.total[k]);
            let n = x.total[k] / 3;
            assert_eq!(y.released(k, n), if i < 2 { n } else { 2 * n });
        }
    }
    Ok(())
}
#[test]
fn full_aggressive_fill_sleeps_without_a_second_draw() -> Result<()> {
    let models = model()?;
    let mut a = Agents::new(&models, job())?;
    let mut w = world();
    let mut r = Row {
        plans: Some(Box::default()),
        ..Default::default()
    };
    let mut raw = [0; 24];
    raw[0] = 3;
    raw[16] = 2;
    raw[22] = 4;
    a.plan[0] = Plan::make(&raw, START, 20, 10000, &mut a.rng[0], [0; 2]);
    let slots = a.plan[0].slots.clone();
    w.submit(1, -20, START + 2, true, Reason::Normal);
    let initial = a.rng[0].get_word_pos();
    let top = a.setup(&mut w);
    for step in 0..19 {
        a.plan[0].act(&mut w, 0, step);
        a.observe(&mut w, &mut r, step, top, (0, 0))?;
        w.book.tape.clear();
    }
    assert!(slots[..5].contains(&0));
    assert_eq!(a.plan[0].filled, [3, 0, 0, 0]);
    assert_eq!(w.a[w.population + 1].pos, 3);
    assert_eq!(w.bar.v, 3);
    assert!(r.plans.as_ref().unwrap().waiting[0] >= 14);
    assert_eq!(a.rng[0].get_word_pos(), initial);
    w.audit();
    Ok(())
}
#[test]
fn passive_reservation_partial_fill_and_expiry() -> Result<()> {
    let models = model()?;
    let mut a = Agents::new(&models, job())?;
    let mut w = world();
    let top = a.setup(&mut w);
    let mut r = Row {
        plans: Some(Box::default()),
        ..Default::default()
    };
    let mut raw = [0; 24];
    raw[2] = 7;
    raw[18] = -2;
    raw[20] = 4;
    a.plan[0] = Plan::make(&raw, START, 20, 10000, &mut a.rng[0], [0; 2]);
    for step in 0..20 {
        a.plan[0].act(&mut w, 0, step);
        if step == 0 {
            w.submit(1, -2, START - 2, false, Reason::Normal);
        }
        if step == 1 {
            w.submit(1, -8, START - 2, false, Reason::Normal);
        }
        if step == 2 {
            assert_eq!(w.book.price_levels(Buy).next_back().unwrap().1, 3);
        }
        a.observe(&mut w, &mut r, step, top, (0, 0))?;
        w.book.tape.clear();
    }
    assert_eq!(a.plan[0].filled, [0, 0, 4, 0]);
    assert_eq!(r.plans.unwrap().expired[0], [0, 0, 3, 0]);
    assert_eq!(w.book.best(Buy), None);
    w.audit();
    Ok(())
}
#[test]
fn long_clock_ignores_intrabar_shocks_and_mid_plan_fork_is_exact() -> Result<()> {
    let models = model()?;
    let dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../models");
    let m = Model::load(&dir.join("retail-v5"), "p")?;
    let act = Activity::load(&dir.join("retail-v3"), "p")?;
    let j = job();
    let mut market = Market::build(&m, &act, j, Agents::new(&models, j)?)?;
    let mut idle = Pilot::new(Strategy::Idle, j);
    let mut tape = Vec::new();
    let mut shadow = market.fork();
    let mut active = market.fork();
    let before = market.play(60, 2, &mut idle, Stream::Save(&mut tape))?;
    let changed = active.play(60, 2, &mut Pilot::new(Strategy::Pulse, j), Stream::Live)?;
    assert!(changed.iter().any(|r| r.whale > 0));
    for i in 2..4 {
        assert_eq!(market.bg.plan[i].total, active.bg.plan[i].total);
        assert_eq!(market.bg.plan[i].slots, active.bg.plan[i].slots);
        assert_eq!(market.bg.plan[i].limit, active.bg.plan[i].limit);
    }
    assert_eq!(before[0].plans.as_ref().unwrap().starts.len(), 9);
    assert_eq!(before[1].plans.as_ref().unwrap().starts.len(), 7);
    shadow.job.audit = false;
    shadow.bg.audit = false;
    for source in [Stream::Relative(&tape), Stream::Frozen(&tape)] {
        let play = shadow.fork().play(60, 2, &mut idle, source)?;
        assert_eq!(serde_json::to_value(&before)?, serde_json::to_value(&play)?);
    }
    let mut branch = market.fork();
    let x = market.play(62, 29, &mut idle, Stream::Live)?;
    let mut y = branch.play(62, 18, &mut idle, Stream::Live)?;
    y.extend(branch.play(80, 11, &mut idle, Stream::Live)?);
    assert_eq!(serde_json::to_value(&x)?, serde_json::to_value(&y)?);
    assert_eq!(x[28].plans.as_ref().unwrap().starts.len(), 9);
    Ok(())
}
