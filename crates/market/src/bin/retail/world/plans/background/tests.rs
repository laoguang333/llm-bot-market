use super::*;

impl Agents<'_> {
    // The paired experiment switches at a common 30m boundary only.
    pub(in crate::retail::world) fn enable_curve(&mut self, flat: bool, instant: bool) {
        self.rule = Rule::Curve;
        self.curve_control = curve::Control {
            flat,
            instant,
            elastic: false,
        };
    }

    pub(in crate::retail::world) fn allow_elastic_refill(&mut self) {
        self.curve_control.elastic = true;
    }

    /// Change only the next passive submission after the player's fill.
    /// Price, calendar, aggressive orders and other seats are untouched.
    /// A new plan always starts with a clean schedule.
    pub(in crate::retail::world) fn delay_depleted(
        &mut self,
        w: &World,
        step: usize,
        hit: &[bool; MAKER_SEATS],
        slots: usize,
    ) -> usize {
        let mut count = 0;
        for (i, p) in self.plan.iter_mut().enumerate() {
            for leg in 0..p.rule.seats() {
                let idx = execution::seat(w, i, leg) - w.population - 5;
                if hit[idx] && p.used(w, i, leg) >= p.quote[leg].until {
                    p.resume_at[leg] = step % LENGTH[i] + slots;
                    count += 1;
                }
            }
        }
        count
    }
}

fn job() -> Job {
    Job {
        warm: 4680,
        policy: Some(Policy::Ladder),
        plan_detail: true,
        ..super::super::tests::job()
    }
}

fn models() -> Result<Models> {
    Models::load(
        &Path::new(env!("CARGO_MANIFEST_DIR")).join("../../models/retail-ladder"),
        "p",
    )
}

fn world(agents: &Agents) -> World {
    let mut w = World::new(87);
    w.bar = Bar::new(START);
    agents.setup(&mut w);
    w
}

#[test]
fn retries_cannot_spend_future_lots_or_double_trade() -> Result<()> {
    let models = models()?;
    let mut a = Agents::new(&models, job())?;
    let mut w = world(&a);
    let top = a.setup(&mut w);
    let mut row = Row {
        plans: Some(Box::default()),
        ..Default::default()
    };
    let mut p = Schedule {
        total: [8, 7, 0, 0],
        limit: [START + 3, START - 4],
        ioc: vec![[0, 0, 3], [1, 1, 7], [5, 0, 8], [18, 0, 8], [19, 1, 7]],
        ..Default::default()
    };
    p.execution(Rule::Recover, 80);
    a.plan[0] = Execution::start(&w, 0, p.clone());
    a.plan[0].rule = Rule::Recover;
    for t in 0..20 {
        if t == 1 {
            // This sale cannot trade. Only the next empty slot may retry the buy.
            w.submit(1, -10, START + 1, true, Reason::Normal);
        }
        if t == 3 {
            w.submit(2, 9, START, true, Reason::Normal);
        }
        a.plan[0].act(&mut w, 0, t, false);
        assert!(w.book.tape.len() <= 1);
        a.observe(&mut w, &mut row, t, top, (0, 0))?;
        w.book.tape.clear();
        assert_eq!(a.plan[0].schedule, p);
        assert_eq!(
            a.plan[0].filled[0],
            if t < 2 {
                0
            } else if t < 5 {
                3
            } else {
                8
            }
        );
        assert_eq!(a.plan[0].filled[1], if t < 3 { 0 } else { 7 });
    }
    assert_eq!(row.plans.as_ref().unwrap().expired[0], [0; 4]);
    w.audit();
    Ok(())
}

#[test]
fn tight_calendar_and_price_bounds_survive_a_jump() {
    for length in LENGTH {
        let mut p = Schedule {
            total: [17, 9, 12, 8],
            limit: [START + 4, START - 3],
            ..Default::default()
        };
        let original = p.clone();
        p.execution(Rule::Capped, 100);
        assert_eq!(p.limit, original.limit);
        assert_eq!(p.peg, Some([0, 1, 2]));
        assert_eq!(
            p.prices,
            [
                START + 4,
                START - 3,
                START + 3,
                START - 2,
                START + 2,
                START - 1
            ]
        );
        let mut e = Execution::default();
        e.schedule = p.clone();
        e.rule = Rule::Capped;
        let i = LENGTH.iter().position(|&s| s == length).unwrap();
        for t in [0, length - 3, length - 2, length - 1] {
            assert_eq!(e.limit(START, i, 0, t), START + 1);
            assert_eq!(e.limit(START, i, 1, t), START - 1);
            assert_eq!(e.limit(START + 30, i, 0, t), START + 4);
            assert_eq!(e.limit(START - 30, i, 1, t), START - 3);
        }
        assert_eq!(e.schedule, p);
    }
}

#[test]
fn reserve_is_frozen_and_only_helps_a_lagging_dominant_side() {
    for side in 0..2 {
        let mut execution = Execution::default();
        execution.rule = Rule::Recover;
        let p = &mut execution.schedule;
        p.limit = [START + 1, START - 1];
        p.total[side] = 15;
        p.total[1 - side] = 5;
        p.execution(Rule::Recover, 200);
        let sign = SIGNS[side];
        assert_eq!(p.limit[side], START + 6 * sign);
        assert_eq!(p.limit[1 - side], START - sign);
        let market = START + 3 * sign;
        let fixed = p.clone();
        assert_eq!(execution.limit(market, 1, side, 119), START + sign);
        execution.filled[1 - side] = 1;
        assert_eq!(execution.limit(market, 1, side, 0), START + 4 * sign);
        assert_eq!(
            execution.limit(START + 30 * sign, 1, side, 119),
            START + 6 * sign
        );
        execution.filled[side] = 3;
        assert_eq!(execution.limit(market, 1, side, 119), START + sign);
        assert_eq!(execution.schedule, fixed);
        execution.schedule.total[1 - side] = 0;
        execution.filled = [0; 4];
        assert_eq!(execution.limit(market, 1, side, 119), START + sign);
    }
}

#[test]
fn recruitment_and_trace_use_only_completed_bars() {
    let mut windows: [Window; 4] = Default::default();
    for j in 0..120 {
        windows[0].push(
            &Candle {
                open: START,
                high: START + 4,
                low: START - 3,
                vol: if j >= 117 { 1000 } else { 30 },
            },
            START,
        );
    }
    assert_eq!(windows[0].pulse_scale(), 25000);
    assert_eq!(windows[1].pulse_scale(), 10000);
    assert_eq!(windows[0].trace(START, true).len(), 120);
    assert_eq!(
        windows[0].trace(START, false)[0].0,
        [START, START + 4, START - 3, START, 1000]
    );
    for _ in 0..3 {
        windows[0].push(&Candle::new(START), START);
    }
    assert_eq!(windows[0].pulse_scale(), 4000);
}

#[test]
fn python_long_history_at_warmup_and_after_rotation() {
    // Same deterministic sequence and weighted checksums as test_ladder.py.
    let mut window = Window::default();
    let mut open = 10000;
    for n in 0..202 {
        let close = 10000 + n * 13 % 37 + n / 5 - i64::from(n % 13 > 9) * 8;
        window.push(
            &Candle {
                open,
                high: open.max(close) + n % 5,
                low: open.min(close) - n % 4,
                vol: (n * 7 % 19).pow(2),
            },
            close,
        );
        open = close;
        let (atr, sum, norm) = match n {
            155 => (401, 44970.529893524945, 8000.00864563866),
            201 => (415, 48028.39042206481, 6087.665731269299),
            _ => continue,
        };
        let (x, r) = window.snapshot();
        assert_eq!(r, atr);
        assert!(
            (x.iter()
                .enumerate()
                .map(|(j, &x)| (j + 1) as f64 * x as f64)
                .sum::<f64>()
                - sum)
                .abs()
                < 0.001
        );
        assert!((x.iter().map(|&x| (x as f64).powi(2)).sum::<f64>() - norm).abs() < 0.001);
    }
}

#[test]
fn frozen_calendar_conserves_even_small_and_one_sided_budgets() -> Result<()> {
    let models = models()?;
    let mut rng = ChaCha8Rng::seed_from_u64(77);
    for (i, length) in LENGTH.into_iter().enumerate() {
        for cap in [1, 2, 9, 500, 40000] {
            let mut draw = models.sample(i, &Window::default(), &mut rng);
            draw.atr20 = 200;
            draw.amount = [cap, cap - 1, 3 * cap, 2 * cap];
            let e = models.example(i, &draw);
            let p = Schedule::new(&draw, e, START, length, [10000; 3], false);
            let near = Schedule::new(&draw, e, START, length, [10000; 3], true);
            let mut small = Schedule::new(&draw, e, START, length, [10000, 10000, 2500], false);
            assert!((0..2).all(|j| small.display[j] >= 1 && small.display[j] <= p.display[j]));
            small.display = p.display;
            assert_eq!(small, p);
            assert_eq!(p.total, draw.amount);
            assert_eq!(p.slow, near.slow);
            assert_eq!(p.release, near.release);
            assert_eq!(p.ioc, near.ioc);
            assert_eq!(p.limit, near.limit);
            assert_eq!(p.atr20, 200);
            assert_eq!(p.radius20, 200.min(e.atr20 * 2));
            let m = ((p.radius20 * 7 + 200) / 400).max(1);
            let f = ((p.radius20 + 10) / 20).max(m + 1);
            assert_eq!(p.prices[2..], [START - m, START + m, START - f, START + f]);
            for (k, row) in p.release.iter().enumerate() {
                for s in 0..2 {
                    assert_eq!(row[s], k * length / 4);
                    assert!(
                        row[s] < row[s + 2]
                            && row[s + 2] < row[s + 4]
                            && row[s + 4] < (k + 1) * length / 4
                    );
                }
            }
            assert!(p.ioc.windows(2).all(|r| r[0][0] < r[1][0]));
            for s in 0..2 {
                assert_eq!(p.fast.iter().map(|a| a[s]).sum::<i64>(), p.total[s]);
                assert_eq!(
                    p.slow
                        .iter()
                        .map(|a| a[s] + a[s + 2] + a[s + 4])
                        .sum::<i64>(),
                    p.total[s + 2]
                );
                let mut last = 0;
                for &[at, side, due] in &p.ioc {
                    if side as usize == s {
                        assert!(last <= due && due <= p.total[s] && (at as usize) < length);
                        last = due;
                    }
                }
                assert_eq!(last, p.total[s]);
            }
        }
    }
    Ok(())
}

#[test]
fn partial_sweep_protects_own_levels_and_retries_below_cap() -> Result<()> {
    let models = models()?;
    let mut a = Agents::new(&models, job())?;
    let mut w = world(&a);
    let top = a.setup(&mut w);
    let mut row = Row {
        plans: Some(Box::default()),
        ..Default::default()
    };
    let mut p = Schedule {
        total: [7, 0, 0, 18],
        limit: [START + 4, START - 4],
        display: [3, 3],
        prices: [START, START + 1, START - 2, START + 2, START - 4, START + 4],
        ioc: vec![[2, 0, 2], [4, 0, 7], [19, 0, 7]],
        ..Default::default()
    };
    p.slow[0] = [0, 6, 0, 6, 0, 6];
    p.release[0] = [0, 0, 1, 1, 2, 2];
    a.plan[0] = Execution::start(&w, 0, p.clone());
    let mut middle = 0;
    let mut far = 0;
    for step in 0..20 {
        match step {
            1 => {
                // A partial passive fill spends one lot, not the whole clip.
                w.submit(1, 1, START + 1, false, Reason::Normal);
                w.submit(2, -2, START + 1, true, Reason::Normal);
            }
            3 => {
                w.submit(3, -2, START + 2, true, Reason::Normal);
                w.submit(4, -100, START + 5, true, Reason::Normal);
            }
            18 => w.submit(5, -10, START + 4, true, Reason::Normal),
            _ => {}
        }
        a.plan[0].act(&mut w, 0, step, false);
        a.observe(&mut w, &mut row, step, top, (0, 0))?;
        w.book.tape.clear();
        let id = |j| w.a[execution::seat(&w, 0, j)].order;
        if step == 1 {
            middle = id(3);
            assert!(middle > 0);
        }
        if step == 2 {
            assert_eq!(a.plan[0].filled, [2, 0, 0, 1]);
            assert_eq!(id(3), middle);
            far = id(5);
            assert!(far > 0);
        }
        if step == 4 {
            assert_eq!(a.plan[0].filled, [4, 0, 0, 1]);
            assert_ne!(id(3), middle);
            assert_eq!(id(5), far);
        }
        assert_eq!(a.plan[0].schedule, p);
    }
    let progress = row.plans.unwrap();
    assert_eq!(progress.fills[0], [7, 0, 0, 1]);
    assert_eq!(progress.expired[0], [0, 0, 0, 17]);
    assert_eq!(w.a[4].pos, 0);
    assert!(w
        .book
        .resting_orders()
        .all(|o| o.account as usize <= w.population));
    w.audit();
    Ok(())
}

#[test]
fn neither_intrabar_shock_nor_detail_changes_the_plan_or_rng() -> Result<()> {
    let models = models()?;
    assert!(Agents::new(
        &models,
        Job {
            warm: 4650,
            ..job()
        }
    )
    .is_err());
    assert!(Agents::new(
        &models,
        Job {
            frontload: true,
            ..job()
        }
    )
    .is_err());
    let mut a = Agents::new(&models, job())?;
    let mut b = Agents::new(
        &models,
        Job {
            plan_detail: false,
            audit: false,
            ..job()
        },
    )?;
    let mut w = world(&a);
    let top = a.setup(&mut w);
    let start = job().warm * 120;
    let mut tape = Vec::new();
    let mut r = Row::default();
    let mut other = Row::default();
    let mut w2 = w.branch();
    w2.bar = Bar::new(START);
    for step in 0..120 {
        a.submit(
            &mut w,
            &mut r,
            start + step,
            step,
            &mut Stream::Save(&mut tape),
        );
        b.submit(&mut w2, &mut other, start + step, step, &mut Stream::Live);
        if step == 5 {
            w.submit(1, 100000, START + 100, false, Reason::Normal);
        }
        a.observe(&mut w, &mut r, start + step, top, (0, 0))?;
        b.observe(&mut w2, &mut other, start + step, top, (0, 0))?;
        w.book.tape.clear();
        w2.book.tape.clear();
        for i in 0..4 {
            assert_eq!(a.rng[i].get_word_pos(), b.rng[i].get_word_pos());
            if i > 0 || step < 20 {
                assert_eq!(a.plan[i].schedule, b.plan[i].schedule);
            }
        }
    }
    assert_eq!(tape.len(), 6);
    let t = r.plans.unwrap();
    assert_eq!(t.starts.len(), 9);
    assert!(other.plans.unwrap().ladder.is_none());
    let detail = t.ladder.unwrap();
    assert_eq!(detail.schedules.len(), 9);
    for i in 0..4 {
        let v = &detail.by_slot;
        assert_eq!(
            v.iter().map(|x| x[i].iter().sum::<i64>()).sum::<i64>(),
            t.fills[i].iter().sum::<i64>()
        );
    }
    let mut fixed = Agents::new(&models, job())?;
    let mut relative = fixed.clone();
    w.book.last = START + 50;
    let mut f = Progress::default();
    let mut g = Progress::default();
    fixed.decide(&w, start, 0, &mut Stream::Frozen(&tape), &mut f);
    relative.decide(&w, start, 0, &mut Stream::Relative(&tape), &mut g);
    for i in 0..4 {
        assert_eq!(fixed.plan[i].schedule, detail.schedules[i]);
        assert_eq!(relative.plan[i].schedule.total, detail.schedules[i].total);
        assert_eq!(
            relative.plan[i].schedule.prices,
            detail.schedules[i].prices.map(|p| p + 50)
        );
    }
    Ok(())
}

#[test]
fn delayed_liquidity_and_final_attempt_still_respect_both_limits() -> Result<()> {
    let models = models()?;
    for (s, sign) in SIGNS.into_iter().enumerate() {
        let mut a = Agents::new(&models, job())?;
        let mut w = world(&a);
        let top = a.setup(&mut w);
        let mut row = Row {
            plans: Some(Box::default()),
            ..Default::default()
        };
        let mut p = Schedule {
            limit: [START + 3, START - 3],
            ioc: vec![
                [0, s as i64, 4],
                [5, s as i64, 4],
                [15, s as i64, 4],
                [19, s as i64, 4],
            ],
            ..Default::default()
        };
        p.total[s] = 4;
        a.plan[0] = Execution::start(&w, 0, p);
        w.submit(2, -20 * sign, START + 4 * sign, true, Reason::Normal);
        for step in 0..20 {
            if step == 18 {
                w.submit(1, -2 * sign, START + 3 * sign, true, Reason::Normal);
            }
            a.plan[0].act(&mut w, 0, step, false);
            a.observe(&mut w, &mut row, step, top, (0, 0))?;
            w.book.tape.clear();
            assert_eq!(a.plan[0].filled[s], if step == 19 { 2 } else { 0 });
        }
        assert_eq!(w.a[2].pos, 0);
        assert_eq!(row.plans.unwrap().expired[0][s], 2);
        w.audit();
    }
    Ok(())
}

#[test]
fn a_crossed_far_price_waits_without_chasing_or_taking() -> Result<()> {
    let models = models()?;
    let a = Agents::new(&models, job())?;
    let mut w = world(&a);
    let mut p = Schedule {
        total: [0, 0, 7, 0],
        display: [3, 3],
        ..Default::default()
    };
    p.prices[4] = START - 6;
    p.slow[0][4] = 7;
    p.release[0][4] = 3;
    let mut ex = Execution::start(&w, 0, p);
    w.submit(1, -50, START - 7, true, Reason::Normal);
    for step in 0..5 {
        ex.act(&mut w, 0, step, false);
        assert!(w.book.best(Buy).is_none() && w.book.tape.is_empty());
    }
    assert_eq!(w.book.cancel(w.a[1].order), 50);
    ex.act(&mut w, 0, 5, false);
    assert_eq!(
        w.book.price_levels(Buy).next_back(),
        Some((START - 6, 3, 1))
    );
    w.submit(1, -5, START - 2, true, Reason::Normal);
    let original = w.a[execution::seat(&w, 0, 4)].order;
    ex.act(&mut w, 0, 6, false);
    assert_eq!(w.a[execution::seat(&w, 0, 4)].order, original);
    assert_eq!(w.book.best(Buy), Some(START - 6));
    w.audit();
    Ok(())
}

#[test]
fn ignore_own_queue_when_finding_the_real_best_price() -> Result<()> {
    let models = models()?;
    let mut a = Agents::new(&models, job())?;
    let mut w = world(&a);
    let top = a.setup(&mut w);
    let mut row = Row {
        plans: Some(Box::default()),
        ..Default::default()
    };
    let mut p = Schedule {
        total: [4, 0, 0, 7],
        limit: [START + 4, START - 4],
        display: [7, 7],
        ioc: vec![[1, 0, 4], [3, 0, 4]],
        ..Default::default()
    };
    p.prices[1] = START + 1;
    p.slow[0][1] = 7;
    a.plan[0] = Execution::start(&w, 0, p);
    let seat = execution::seat(&w, 0, 1);
    let mut original = 0;
    for step in 0..4 {
        if step == 2 {
            w.submit(1, -4, START + 3, true, Reason::Normal);
        }
        a.plan[0].act(&mut w, 0, step, false);
        a.observe(&mut w, &mut row, step, top, (0, 0))?;
        w.book.tape.clear();
        if step == 0 {
            original = w.a[seat].order;
            assert!(original > 0);
        }
        if step == 1 {
            assert_eq!(w.a[seat].order, original);
        }
    }
    assert_eq!(a.plan[0].filled, [4, 0, 0, 0]);
    assert_eq!(w.a[seat].pos, 0);
    assert_eq!(w.book.last, START + 3);
    w.audit();
    Ok(())
}

#[test]
fn timed_maker_partial_and_expired_lots_are_not_rebought() -> Result<()> {
    let models = models()?;
    let mut a = Agents::new(&models, job())?;
    a.rule = Rule::Tasks;
    let mut w = world(&a);
    let top = a.setup(&mut w);
    let mut row = Row {
        plans: Some(Box::default()),
        ..Default::default()
    };
    let mut p = Schedule {
        total: [12, 0, 0, 0],
        limit: [START + 3, START - 3],
        display: [8, 8],
        radius20: 80,
        ioc: vec![[0, 0, 8], [11, 0, 12], [18, 0, 12]],
        ..Default::default()
    };
    p.execution(Rule::Tasks, 80);
    p.objectives(0, START, 25);
    a.plan[0] = Execution::start(&w, 0, p.clone());
    a.plan[0].rule = a.rule;
    for time in 0..20 {
        match time {
            1 => w.submit(1, -1, START, false, Reason::Normal), // Earlier actor hits the timed bid.
            2 => w.submit(2, -4, START + 1, true, Reason::Normal),
            10 => w.submit(3, -20, START + 2, true, Reason::Normal),
            _ => {}
        }
        a.plan[0].act(&mut w, 0, time, false);
        a.observe(&mut w, &mut row, time, top, (0, 0))?;
        w.book.tape.clear();
        assert_eq!(a.plan[0].schedule, p);
        if time == 10 {
            assert_eq!(a.plan[0].filled[0], 5);
        } // Two missed lots stay expired.
        w.audit();
    }
    let trace = row.plans.unwrap();
    assert_eq!(trace.expired[0], [2, 0, 0, 0]);
    assert_eq!(trace.fills[0], [10, 0, 0, 0]);
    let scores = trace.outcomes.unwrap();
    assert_eq!(scores[0][0], [9, 7, 0, -10, 14]);
    assert_eq!(scores[0][1], [3, 2, 1, -4, 0]);
    assert_eq!(w.a[execution::seat(&w, 0, 6)].order, 0);
    Ok(())
}

#[test]
fn deadline_ioc_cannot_trade_with_the_groups_own_timed_quote() -> Result<()> {
    let models = models()?;
    let mut a = Agents::new(&models, job())?;
    a.rule = Rule::Tasks;
    let mut w = world(&a);
    let top = a.setup(&mut w);
    let mut row = Row {
        plans: Some(Box::default()),
        ..Default::default()
    };
    let mut p = Schedule {
        total: [4, 4, 0, 0],
        limit: [START + 2, START - 2],
        display: [10, 10],
        radius20: 80,
        ioc: vec![[0, 1, 4], [1, 0, 4], [18, 1, 4], [19, 0, 4]],
        ..Default::default()
    };
    p.execution(Rule::Tasks, 80);
    p.objectives(0, START, 25);
    a.plan[0] = Execution::start(&w, 0, p);
    a.plan[0].rule = a.rule;
    for time in 0..20 {
        if time == 1 {
            w.submit(2, -2, START + 1, true, Reason::Normal);
        }
        a.plan[0].act(&mut w, 0, time, false);
        for trade in &w.book.tape {
            assert_eq!(trade.maker, 2);
        }
        a.observe(&mut w, &mut row, time, top, (0, 0))?;
        w.book.tape.clear();
    }
    assert_eq!(a.plan[0].filled, [2, 0, 0, 0]);
    assert!(w.book.resting_orders().next().is_none());
    w.audit();
    Ok(())
}

#[test]
fn last_chance_can_reach_farther_but_never_violates_the_original_price() -> Result<()> {
    let models = models()?;
    for pct in [0, 100] {
        for (side, sign) in SIGNS.into_iter().enumerate() {
            let mut a = Agents::new(&models, job())?;
            a.rule = Rule::Tasks;
            let mut w = world(&a);
            let top = a.setup(&mut w);
            let mut row = Row {
                plans: Some(Box::default()),
                ..Default::default()
            };
            let mut p = Schedule {
                total: [0; 4],
                limit: [START + 3, START - 3],
                display: [4, 4],
                radius20: 80,
                ioc: vec![[0, side as i64, 4], [18, side as i64, 4]],
                ..Default::default()
            };
            p.total[side] = 4;
            p.execution(Rule::Tasks, 0);
            p.chase = Some([1, 8]);
            p.objectives(0, START, pct);
            a.plan[0] = Execution::start(&w, 0, p.clone());
            a.plan[0].rule = a.rule;
            w.submit(1, -2 * sign, START + sign * 3, true, Reason::Normal);
            w.submit(2, -2 * sign, START + sign * 4, true, Reason::Normal);
            let eligible = if pct == 0 { 9 } else { 18 };
            for time in 0..20 {
                a.plan[0].act(&mut w, 0, time, false);
                a.observe(&mut w, &mut row, time, top, (0, 0))?;
                w.book.tape.clear();
                assert_eq!(a.plan[0].schedule, p);
                assert_eq!(a.plan[0].filled[side], if time < eligible { 0 } else { 2 });
                w.audit();
            }
            assert_eq!(w.a[2].pos, 0);
            assert_eq!(row.plans.unwrap().expired[0][side], 2);
        }
    }
    Ok(())
}

#[test]
fn finite_curve_keeps_fifo_and_charges_both_queues_to_one_budget() -> Result<()> {
    use execution::{seat, Cross};
    let models = models()?;
    let mut a = Agents::new(&models, job())?;
    a.rule = Rule::Curve;
    let mut w = world(&a);
    let top = a.setup(&mut w);
    let mut row = Row {
        plans: Some(Box::default()),
        ..Default::default()
    };
    let mut p = Schedule {
        total: [0, 0, 100, 100],
        limit: [START + 5, START - 5],
        display: [10, 10],
        radius20: 200,
        ..Default::default()
    };
    p.slow[0] = [100, 100, 0, 0, 0, 0];
    p.execution(Rule::Curve, 200);
    p.objectives(0, START, 15);
    p.curve = Some(curve::Curve::new(0, p.radius20));
    a.plan[0] = Execution::start(&w, 0, p.clone());
    a.plan[0].rule = a.rule;
    let near = seat(&w, 0, 0);
    let reserve = seat(&w, 0, 8);
    let mut id = 0;
    for time in 0..LENGTH[0] {
        a.plan[0].act(&mut w, 0, time, false);
        // No other liquidity is present. Even the final sweep must skip
        // the group's own near and reserve queues in both directions.
        for s in 0..2 {
            a.plan[0].task_cross(
                &mut w,
                0,
                Cross {
                    side: s,
                    want: 200,
                    hard: START + 50 * SIGNS[s],
                    sweep: true,
                },
            );
        }
        assert!(w.book.tape.is_empty());
        if time == 0 {
            id = w.a[near].order;
            assert_ne!(id, 0);
            assert_ne!(w.a[reserve].order, 0);
            assert!(a.plan[0].quote[8].price < a.plan[0].quote[0].price);
            w.submit(1, -1, START - 50, false, Reason::Normal);
        } else if time == 1 {
            assert_eq!(w.a[near].order, id);
            assert_eq!(a.plan[0].used(&w, 0, 0), 1);
        } else {
            w.submit(1, -500, START - 50, false, Reason::Normal);
        }
        diagnostics::curve_queues(&w, &a.plan)?;
        a.observe(&mut w, &mut row, time, top, (0, 0))?;
        w.book.tape.clear();
        a.plan[0].audit(&w, 0, time)?;
        assert_eq!(a.plan[0].schedule, p);
        assert_eq!(a.plan[0].filled[3], 0);
    }
    let bought = a.plan[0].filled[2];
    let inner = a.plan[0].used(&w, 0, 0);
    let outer = a.plan[0].used(&w, 0, 8);
    assert!(inner > 1 && outer > 0 && inner + outer <= 100);
    assert_eq!(inner + outer, bought);
    assert_eq!(row.plans.unwrap().expired[0], [0, 0, 100 - bought, 100]);
    assert!(w.book.resting_orders().next().is_none());
    w.audit();
    Ok(())
}
