use super::*;

pub(super) fn job() -> Job {
    Job {
        seed: 23,
        retail: 0,
        makers: 0,
        private: false,
        background_bps: 10000,
        short: false,
        direction: 1,
        dose: 6000,
        capital: 3200,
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
fn public_range_changes_only_the_next_slot_count() {
    assert_eq!(reaction_rate(RATE, N, 3, 8., 0, 800), RATE);
    assert_eq!(reaction_rate(RATE, N, 2, 8., 30, 4), RATE);
    for n in [N, 2 * N, 5 * N] {
        for strength in 1..=4 {
            let mut prev = 0;
            for range in 0..=500 {
                let rate = reaction_rate(RATE * n / N, n, strength, 9., 40, range);
                assert!(rate >= prev && rate <= 4 * RATE * n / N && rate >= 30 * n / N);
                assert_eq!(rate % 6, 0);
                assert_eq!(boundary(60, rate) - boundary(40, rate), rate / 6);
                prev = rate;
            }
        }
    }
}

#[test]
fn ordinary_quote_response_uses_signed_symmetric_public_moves() {
    for sign in [-1, 1] {
        for (move_ticks, expected) in [(0, 100), (8, 100), (12, 75), (16, 50), (20, 50)] {
            assert_eq!(
                live_fraction(50, 100, 4, START, START, START + sign * move_ticks),
                expected
            );
            assert_eq!(
                live_fraction(50, 100, 4, START, START + sign * move_ticks * 2, START),
                expected
            );
        }
    }
    assert_eq!(live_fraction(80, 80, 4, START, 0, 5000), 80);
    assert!(Job {
        quote_floor: Some(50),
        ..job()
    }
    .config()
    .is_err());
}

#[test]
fn retail_ticks_are_chronological_and_complete() {
    for rate in [0, RATE, RATE * 3, RATE * 4, 209] {
        let mut seen = 0;
        for half in 0..120 {
            for j in boundary(half, rate)..boundary(half + 1, rate) {
                assert_eq!(j, seen);
                assert_eq!(j * 60000 / rate / 500, half);
                seen += 1;
            }
        }
        assert_eq!(seen, rate);
    }
}

#[test]
fn funded_round_trip_obeys_margin_and_pays_both_sides() {
    for direction in [-1, 1] {
        for capital in [900, 3200] {
            let mut w = World::new(42);
            w.a.resize(w.population + EXTRA + 1, Account::default());
            w.bar = Bar::new(START);
            Intent::seed(&mut w, 50);
            let mut pilot = Pilot::new(
                Strategy::Even,
                Job {
                    direction,
                    capital,
                    ..job()
                },
            );
            let lots = if capital < 1000 { 0 } else { 3 };
            pilot.act(&mut w, 60, 0);
            assert_eq!(w.a[0].pos, direction * lots);
            assert_eq!(pilot.desk.opened, lots);
            assert!(pilot.desk.net_flat.is_none());
            pilot.act(&mut w, 310, 0);
            pilot.act(&mut w, 459, 29);
            pilot.finish(&w);
            assert_eq!(pilot.desk.closed, lots);
            assert_eq!(pilot.desk.fees, lots as f64);
            assert_eq!(pilot.desk.residual, 0);
            assert_eq!(pilot.desk.net_flat, (lots > 0).then_some(-6.));
            w.audit();
        }
    }
}

#[test]
fn idle_reproduces_both_replays_and_audit_is_observational() -> Result<()> {
    let dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../models");
    let code = "p";
    let mut m = Model::load(&dir.join("retail-v5"), code)?;
    m.lines = Some(lines::Network::load(&dir.join("retail-lines"), code)?);
    m.flow = Some(flow::Weights::load(&dir.join("retail-flow"), code, m.unit)?);
    let act = Activity::load(&dir.join("retail-v3"), code)?;
    let law = Law::load(&dir.join("retail-horizons"), code)?;
    let j = Job {
        retail: N,
        makers: 2,
        private: true,
        background_bps: 7500,
        ..job()
    };
    let base = Market::new(&m, &act, &law, j)?;
    let mut tape = vec![];
    let mut idle = Pilot::new(Strategy::Idle, j);
    let rows = base.fork().play(0, 2, &mut idle, Stream::Save(&mut tape))?;
    assert_eq!(tape.len(), 240);
    let target = serde_json::to_value(rows)?;
    for source in [Stream::Frozen(&tape), Stream::Relative(&tape), Stream::Live] {
        let mut replay = base.fork();
        replay.job.audit = false;
        let rows = replay.play(0, 2, &mut idle, source)?;
        assert_eq!(target, serde_json::to_value(rows)?);
        assert_eq!(replay.s.w.clock - base.s.w.clock, 2 * RATE);
    }
    let mut dynamic = base.fork();
    dynamic.job.retail_activity = true;
    dynamic.job.activity_response = Some(2);
    let mut twin = dynamic.fork();
    let variable = dynamic.play(0, 30, &mut idle, Stream::Live)?;
    let count: usize = variable.iter().map(|r| r.retail_decisions.unwrap()).sum();
    assert!(variable.iter().any(|r| r.retail_decisions != Some(RATE)));
    assert!(variable
        .iter()
        .all(|r| (30..=RATE * 4).contains(&r.retail_decisions.unwrap())));
    assert_eq!(dynamic.s.w.clock - base.s.w.clock, count);
    let copy = twin.play(0, 30, &mut idle, Stream::Live)?;
    assert_eq!(serde_json::to_value(variable)?, serde_json::to_value(copy)?);
    assert!(base
        .fork()
        .play(0, 2, &mut idle, Stream::Relative(&tape[..239]))
        .is_err());
    Ok(())
}
