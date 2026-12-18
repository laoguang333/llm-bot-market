use super::*;

fn job() -> Job {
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
    }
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
    assert!(base
        .fork()
        .play(0, 2, &mut idle, Stream::Relative(&tape[..239]))
        .is_err());
    Ok(())
}
