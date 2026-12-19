use super::*;
fn models() -> (Model, Activity, Job5) {
    let dir = Path::new(concat!(env!("CARGO_MANIFEST_DIR"), "/../../models"));
    let job: Job5 = serde_json::from_value(json!({
        "seed": 18,"population":4000,"mixed":false,"minutes":100,
        "life_seconds":16,"market_pct":25,"capture":true
    }))
    .unwrap();
    (
        Model::load(&dir.join("retail-v5"), "v").unwrap(),
        Activity::load(&dir.join("retail-v3"), "v").unwrap(),
        job,
    )
}

#[test]
fn two_line_flow_forks_replay_and_keep_retail_lotteries() {
    let (mut m, activity, mut job) = models();
    let dir = Path::new(concat!(env!("CARGO_MANIFEST_DIR"), "/../../models"));
    m.lines = Some(lines::Network::load(&dir.join("retail-lines"), "v").unwrap());
    m.flow = Some(flow::Weights::load(&dir.join("retail-flow"), "v", m.unit).unwrap());
    job.capture = false;
    job.minutes = 480;
    job.fixed = true;
    job.line_quotes = Some(quotes::Style::ChartProtected);
    let plan = |opts| {
        Some(
            serde_json::from_value(json!({"resilience":{
                "doses":[5000,10000],"flow":opts
            }}))
            .unwrap(),
        )
    };
    job.acceptance =
        Some(serde_json::from_value(json!({"resilience":{"doses":[5000,10000]}})).unwrap());
    let mut old = Simulation::new(&m, &activity, job, &[]);
    job.acceptance = plan(json!({}));
    let mut neutral = Simulation::new(&m, &activity, job, &[]);
    job.acceptance =
        plan(json!({"makers_per_4000":6,"stagger":true,"budget_pct":100,"exit":"fitted"}));
    job.validate().unwrap();
    let mut study = Simulation::new(&m, &activity, job, &[]);
    assert_eq!(study.w.population, job.population + 6);
    for _ in 0..12 {
        assert_eq!(old.step(0), neutral.step(0));
        study.step(0);
        assert_eq!(old.w.clock, study.w.clock);
        assert_eq!(old.w.rng.get_word_pos(), study.w.rng.get_word_pos());
    }
    let mut child = study.fork();
    for _ in 0..10 {
        assert_eq!(study.step(50), child.step(50));
    }
    assert!(study.w.a[job.population + 1..]
        .iter()
        .all(|a| a.pos.abs() <= 3));
    assert!(study.w.a[job.population + 1..]
        .iter()
        .any(|a| a.ledger != 0));
    child.w.audit();
    study.w.audit();
}

#[test]
fn python_macd_windows_and_private_quote_isolation() {
    let mut h = vec![];
    let mut indicators = Signals::new();
    let mut values = [[0.; 3]; 3];
    let mut o = START;
    for i in 0..3507i64 {
        let c = START + i % 97 - 3 * (i % 13) + i / 80;
        h.push(Bar {
            o,
            h: c.max(o) + i % 4,
            l: c.min(o) - i % 5,
            c,
            v: 23 + i % 31,
            ..Default::default()
        });
        o = c;
        values = indicators.push(0, i as usize, c);
    }
    // Independent NumPy macd_data.features fixture: three trailing periods.
    let expected = [
        -0.5, 1., 0.25, -0.5, -0.5, -0.44895, -0.28924, 10., -1.225, -2.64865, -3.52375, -2.59976,
        -1.84798, -4.9375, -10., 5.25, -1.11803, 1.34164, 0.11180, 3.24230, -10., -0.22525,
        -0.64127, 10., -0.12857, 0.50587, 0.09108, 0.37326, -0.56435, -0.80498, -10., 2.34787,
        -3.60584, 4.70129, 0.95851, 0.82158, 2.64733, 0.00828, -0.56782, 6.31914, -0.17801,
        0.07242, 0.24978, 0.27221, -0.04486, 0.20311, -4.97515, 1.41495,
    ];
    let x = inputs(&h, 4., 1, values);
    for (a, b) in x.into_iter().zip(expected) {
        assert!((a - b).abs() < 0.0005, "{a} {b}");
    }
    for b in &mut h {
        b.quotes = 23;
        b.spread = 734;
        b.depth = [499, 8];
        b.open = [0, 400];
    }
    assert_eq!(x, inputs(&h, 4., 1, values));
}

#[test]
fn amplified_preserves_panel_average_and_shadow_does_not_trade() {
    let (mut model, activity, mut job) = models();
    let path = Path::new(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../../models/retail-v6"
    ));
    model.panel = Some(Panel::load(path, "v", model.unit).unwrap());
    job.allocation = Allocation::Diverse;
    job.capture = false;
    let mut normal = Simulation::new(&model, &activity, job, &[]);
    job.allocation = Allocation::Amplified;
    let mut stress = Simulation::new(&model, &activity, job, &[]);
    job.benchmark = true;
    let mut plain = Simulation::new(&model, &activity, job, &[]);
    for sim in [&mut normal, &mut stress, &mut plain] {
        sim.elapsed = WARM;
        sim.w.history.push(Bar::new(START + 6));
    }
    normal.step(0);
    assert_eq!(stress.step(0), plain.step(0));
    let original = normal.signals.opinions[0];
    let amplified = stress.signals.opinions[0];
    let avg = |a: &Opinions| a.iter().map(|v| v[0]).sum::<f32>() / panel::COUNT as f32;
    assert!((avg(&original) - avg(&amplified)).abs() < 1e-6);
    for (a, b) in original.iter().zip(amplified) {
        assert_eq!(a[1], b[1]);
        assert!((b[0] - avg(&original) - 4. * (a[0] - avg(&original))).abs() < 1e-6);
    }
    for _ in 0..30 {
        assert_eq!(stress.step(0), plain.step(0));
    }
    assert!(stress.stats.changed_actions > 0);
    assert_eq!(plain.stats.changed_actions, 0);
    stress.w.audit();
    plain.w.audit();
}

#[test]
fn identical_decision_with_different_books() {
    let (model, activity, job) = models();
    let mut a = Simulation::new(&model, &activity, job, &[]);
    let mut b = Simulation::new(&model, &activity, job, &[]);
    a.elapsed = WARM;
    b.elapsed = WARM;
    b.w.submit(4000, -5, START + 1, true, Reason::Normal);
    b.w.submit(3999, 3, START - 20, true, Reason::Normal);
    a.decide::<true>(0);
    b.decide::<true>(0);
    assert_eq!(a.samples.len(), 1);
    assert_eq!(a.samples[0].x, b.samples[0].x);
    assert_eq!(a.samples[0].prob, b.samples[0].prob);
    assert_eq!(
        (a.stats.limit, a.stats.market),
        (b.stats.limit, b.stats.market)
    );
    a.w.audit();
    b.w.audit();
}

#[test]
fn two_lines_quote_from_closed_history_even_when_last_trade_differs() {
    let (mut model, activity, mut job) = models();
    let dir = Path::new(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../../models/retail-lines"
    ));
    model.lines = Some(lines::Network::load(dir, "v").unwrap());
    job.capture = false;
    job.fixed = true;
    job.market_pct = 0;
    let mut a = Simulation::new(&model, &activity, job, &[]);
    let mut b = Simulation::new(&model, &activity, job, &[]);
    a.signals.update(&model, &a.w.history, job);
    b.signals.update(&model, &b.w.history, job);
    b.w.book.last = START + 100;
    for t in 0..15 {
        a.decide::<true>(t);
        b.decide::<true>(t);
    }
    let orders = |s: &Simulation| {
        let mut rows: Vec<_> =
            s.w.book
                .resting_orders()
                .map(|o| (o.id, o.account, o.price, o.qty))
                .collect();
        rows.sort_unstable();
        rows
    };
    assert!(!orders(&a).is_empty());
    assert_eq!(orders(&a), orders(&b));
}

#[test]
fn staggered_charts_use_only_completed_closes_and_keep_decision_count() {
    let (mut model, activity, mut job) = models();
    let dir = Path::new(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../../models/retail-lines"
    ));
    model.lines = Some(lines::Network::load(dir, "v").unwrap());
    job.fixed = true;
    job.capture = false;
    job.line_quotes = Some(quotes::Style::Baseline);
    job.line_phases = 6;
    job.market_pct = 100;
    let mut sim = Simulation::new(&model, &activity, job, &[]);
    sim.step(0);
    for (old, price) in [(START, START + 17), (START + 17, START + 31)] {
        // No other resting orders. The first buy in this minute hits this offer.
        sim.w.submit(0, -1, price, true, Reason::Normal);
        let before = sim.w.clock;
        let b = sim.step(0);
        assert_eq!(sim.w.clock - before, RATE);
        assert_eq!(b[3], price);
        assert_eq!(sim.signals.lines[0].last_close(), old);
        assert!(sim.signals.lines[1..]
            .iter()
            .all(|s| s.last_close() == price));
    }
    sim.w.audit();
}

#[test]
fn expiry_at_time_boundary_and_market_remainder() {
    let (model, activity, job) = models();
    let mut s = Simulation::new(&model, &activity, job, &[]);
    s.w.bar = Bar::new(START);
    s.w.submit(1, -2, START + 1, true, Reason::Normal);
    s.queue.push_back((16000, s.w.seq));
    s.w.submit(2, -3, START + 1, true, Reason::Normal);
    s.queue.push_back((17000, s.w.seq));
    s.expire::<true>(15999);
    s.w.submit(3, 1, i64::MAX, false, Reason::Normal);
    assert_eq!(s.w.a[1].pos, -1);
    s.expire::<true>(16000);
    assert_eq!(s.stats.expired, 1);
    s.w.submit(4, -2, START + 3, true, Reason::Normal);
    s.w.submit(5, 7, i64::MAX, false, Reason::Normal);
    assert_eq!(
        (s.w.a[5].pos, s.w.a[5].order, s.w.book.last),
        (5, 0, START + 3)
    );
    assert_eq!(s.w.book.resting_orders().count(), 0);
    s.expire::<true>(17000);
    assert_eq!(s.stats.expired, 1);
    s.w.audit();
}

#[test]
fn old_report_counters_do_not_affect_decisions_or_expiry() {
    let (m, activity, job) = models();
    let mut study = Simulation::new(&m, &activity, job, &[]);
    study.elapsed = WARM + 1;
    study.w.bar = Bar::new(START);
    let mut live = study.branch();
    live.w.bar = Bar::new(START);
    for now in (0..60_000).step_by(20) {
        study.expire::<true>(now);
        study.decide::<true>(now);
        live.expire::<false>(now);
        live.decide::<false>(now);
    }
    assert!(study.stats.decisions > 0 && !study.samples.is_empty());
    assert!(live.stats.decisions == 0 && live.samples.is_empty());
    assert!(study.stats.expired > 0 && study.w.bar.v > 0);
    assert_eq!(live.w.rng.get_word_pos(), study.w.rng.get_word_pos());
    assert_eq!(live.queue, study.queue);
    assert_eq!(live.w.clock, study.w.clock);
    assert_eq!(
        serde_json::to_string(&live.w.bar).unwrap(),
        serde_json::to_string(&study.w.bar).unwrap()
    );
    let holding = |a: &Account| (a.pos, a.avg, a.ledger, a.order, a.entered, a.last_loss);
    assert!(study
        .w
        .a
        .iter()
        .map(holding)
        .eq(live.w.a.iter().map(holding)));
    let resting = |o: &Resting| (o.id, o.side, o.price, o.qty, o.account);
    assert!(study.w.book.resting_orders().map(resting).eq(live
        .w
        .book
        .resting_orders()
        .map(resting)));
    live.w.audit();
    study.w.audit();
}
