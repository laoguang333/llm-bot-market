use super::*;
use crate::news_test_support::{observation, start};
use activity::{Execution, Mode};
use bot_api::{ComboRule, Fill};

fn setup() -> (Start, styles::Assignment, Settings, Arc<Roster>) {
    let mut s = start();
    s.rules.ticks_total = 100;
    s.params.insert("every".into(), 1.);
    s.rules.dividend_scale = 1000;
    s.rules.combo_scale = 1000;
    s.rules.combos.push(ComboRule {
        a: 0,
        b: 1,
        a_units: 1,
        b_units: 1,
        bonus: 24,
        start_tick: 0,
        end_tick: 100,
    });
    let a = styles::Assignment {
        family: styles::Family::Adaptive(styles::Adaptive::default()),
        trading_only: false,
        slot: 0,
        seed: 100,
        common_prices: false,
        risk: true,
    };
    let timing = Settings {
        mode: Mode::Independent,
        execution: Execution::Follow,
        min_active: 2,
        max_active: 10,
        clusters: 1,
        continuous_seats: false,
        sessions: None,
        seed: 777,
    };
    let r = Roster::new(
        DividendTurnover {
            floor_pct: 80,
            loss_bps: [1000; 2],
            active_loss_bps: None,
            review_ticks: None,
            retain_core: false,
            unwind_pct: 100,
            min_tenure: 3,
            confirm_ticks: 2,
            unwind_ticks: 3,
            vacancy_ticks: [4; 2],
        },
        5,
    );
    (s, a, timing, r)
}

fn agent(
    s: &Start,
    a: styles::Assignment,
    settings: Settings,
    rec: &Arc<Recorder>,
    aware: bool,
) -> Learner {
    operator(
        s,
        Clock::new(s, settings, false, Arc::clone(rec)),
        a,
        Behavior {
            revised: false,
            charts: None,
            classic_exits: Default::default(),
            aware,
            guard_quotes: true,
            pace_sales: false,
            maker_reserve: false,
            maker_budget: false,
            cash_rebid: false,
            learn_quotes: LearnQuotes::Off,
            confirm_pct: 100,
            short_trend_pct: 100,
            income_ticks: 0,
        },
        None,
    )
}

#[test]
fn private_rights_revalue_only_the_changed_contract_and_require_both_legs() {
    let (s, a, timing, _) = setup();
    let o = observation(1, true);
    let mut aware = agent(&s, a, timing, &Recorder::new(100), true);
    let mut blind = agent(&s, a, timing, &Recorder::new(100), false);
    for bot in [&mut aware, &mut blind] {
        bot.assets[0].mean = 78.;
        bot.assets[1].mean = 96.;
        bot.on_dividend_rights(1);
        assert_eq!(bot.dividend_estimate(0), Some(78.));
        assert_eq!(bot.dividend_estimate(1), Some(0.));
        bot.profile.as_mut().unwrap().update(&o, &mut bot.assets);
    }
    for i in 0..2 {
        assert_eq!(
            aware.profile.as_ref().unwrap().forecast(i),
            blind.profile.as_ref().unwrap().forecast(i)
        );
    }
    for bot in [&mut aware, &mut blind] {
        bot.on_dividend_rights(3);
        assert_eq!(bot.dividend_estimate(0), Some(78.));
        assert_eq!(bot.dividend_estimate(1), Some(bot.hurdle));
        bot.profile.as_mut().unwrap().update(&o, &mut bot.assets);
    }
    assert!(
        aware.profile.as_ref().unwrap().forecast(0) > blind.profile.as_ref().unwrap().forecast(0)
    );
}

#[test]
fn benefit_and_cost_move_to_the_short_leg_and_public_desks_are_blind() {
    let (mut s, mut a, timing, _) = setup();
    let mut o = observation(1, true);
    for public in [false, true] {
        a.trading_only = public;
        for rate in [-24, 24] {
            s.rules.combos[0].bonus = rate;
            for (held, expected) in [(0, [1., 0.]), (20, [0.5, 0.5]), (30, [0., 1.])] {
                o.account.shares[0] = held;
                for aware in [false, true] {
                    let mut bot = agent(&s, a, timing, &Recorder::new(100), aware);
                    let p = bot.profile.as_mut().unwrap();
                    p.update(&o, &mut bot.assets);
                    for (i, weight) in expected.into_iter().enumerate() {
                        let value = if !public && aware {
                            weight * rate as f64 / 2.
                        } else {
                            0.
                        };
                        assert!((p.forecast(i) - value).abs() < 1e-8);
                    }
                }
            }
        }
    }
}

#[test]
fn drawdown_needs_confirmation_then_cancels_unwinds_and_restarts_at_actual_equity() {
    let (s, a, timing, r) = setup();
    let rec = Recorder::new(100);
    let mut desk = participant(
        &s,
        timing,
        &rec,
        a,
        Behavior {
            revised: false,
            charts: None,
            classic_exits: Default::default(),
            aware: true,
            guard_quotes: true,
            pace_sales: false,
            maker_reserve: false,
            maker_budget: false,
            cash_rebid: false,
            learn_quotes: LearnQuotes::Off,
            confirm_pct: 100,
            short_trend_pct: 100,
            income_ticks: 0,
        },
        Some(&r),
        None,
    );
    let mut o = observation(0, true);
    let mut step = |tick, loss| {
        o.tick = tick;
        o.account.equity = if loss { 2_100_000 } else { 2_400_000 };
        o.account.cash = o.account.equity - 400_000;
        assert!(!desk.dividend_waiting(tick));
        desk.on_tick(&o)
    };
    step(0, true);
    step(1, true);
    step(2, true);
    step(3, true);
    step(4, false);
    step(5, true);
    step(6, true);
    assert_eq!(step(7, true), vec![Action::CancelAll { stock: None }]);
    assert_eq!(desk.dividend_estimate(0), None);
    o.tick = 8;
    o.books[0].bids[0].price = 7000;
    let order = desk.on_tick(&o);
    assert!(matches!(
        order.as_slice(),
        [Action::Limit {
            stock: 1,
            side: Side::Sell,
            price: 9990,
            qty: 8,
            tif: Tif::Ioc,
            ..
        }]
    ));
    o.tick = 9;
    o.account.shares[1] -= 3;
    o.account.sellable[1] -= 3;
    o.account.cash += 3 * 9989;
    o.account.equity -= 33;
    o.fills = vec![Fill {
        order_id: 123,
        tick: 8,
        stock: 1,
        side: Side::Sell,
        price: 9990,
        qty: 3,
        fee: 3,
        maker: false,
    }];
    o.books[1].bids.clear();
    assert!(desk.on_tick(&o).is_empty());
    o.tick = 10;
    o.fills.clear();
    assert!(desk.on_tick(&o).is_empty());
    assert_eq!(
        desk.dividend_policy().unwrap().tenure.unwrap().state,
        "vacant"
    );
    for t in 11..14 {
        if t == 12 {
            desk.on_dividend_rights(1);
        }
        assert!(desk.dividend_waiting(t));
    }
    assert!(!desk.dividend_waiting(14));
    o.tick = 14;
    o.account.cash += 55;
    o.account.equity += 55;
    o.books[0].dividend = 25;
    o.books[1].dividend = 0;
    desk.on_tick(&o);
    assert_eq!(desk.dividend_estimate(1), Some(0.));
    assert_eq!(desk.dividend_estimate(0), Some(25.));
    let meta = desk.dividend_policy().unwrap().tenure.unwrap();
    assert_eq!(
        (
            meta.generation,
            meta.initial_equity,
            meta.entered,
            meta.vacant_decisions
        ),
        (1, o.account.equity, 14, 3)
    );
    let log = r.take_events();
    assert_eq!(
        log.iter().map(|e| (e.kind, e.tick)).collect::<Vec<_>>(),
        [("stop", 7), ("exit", 10), ("entry", 14)]
    );
    assert_eq!((log[1].offered, log[1].sold, log[1].fees), (8, 3, 3));
    assert_eq!(log[1].shares, log[2].shares);
    assert_eq!(log[2].cash - log[1].cash, 55);
    assert!(!r.reserve(13)); // another worker is still one tick behind
    assert!(r.reserve(14));
    assert!(!r.reserve(15));
    assert_eq!(rec.planned(), 100);
    assert_eq!(rec.finish().iter().map(|v| v.active).sum::<u32>(), 12);
}

#[test]
fn floor_includes_pending_departures_and_is_atomic() {
    let (_, _, _, r) = setup();
    assert_eq!(r.floor, 4);
    let n = std::thread::scope(|scope| {
        let workers: Vec<_> = (0..3).map(|_| scope.spawn(|| r.reserve(100))).collect();
        workers
            .into_iter()
            .map(|h| usize::from(h.join().unwrap()))
            .sum::<usize>()
    });
    assert_eq!(n, 1);
}

#[test]
fn active_losses_require_an_actual_loss_and_fractional_sales_preserve_the_core() {
    let (s, a, timing, original) = setup();
    let r = Roster::new(
        DividendTurnover {
            active_loss_bps: Some([200, 200]),
            retain_core: true,
            unwind_pct: 20,
            ..original.rule
        },
        5,
    );
    let rec = Recorder::new(100);
    let mut desk = participant(
        &s,
        timing,
        &rec,
        a,
        Behavior {
            revised: false,
            charts: None,
            classic_exits: Default::default(),
            aware: true,
            guard_quotes: true,
            pace_sales: false,
            maker_reserve: false,
            maker_budget: false,
            cash_rebid: false,
            learn_quotes: LearnQuotes::Off,
            confirm_pct: 100,
            short_trend_pct: 100,
            income_ticks: 0,
        },
        Some(&r),
        None,
    );
    let mut o = observation(3, true);
    // A 5% loss solely from the original stock basket is not an active loss.
    for b in &mut o.books {
        b.mark = 7000;
    }
    o.account.equity = 2_280_000;
    desk.on_tick(&o);
    o.tick = 6;
    desk.on_tick(&o);
    assert!(r.take_events().is_empty());
    // Lagging an even larger profit also cannot force an operator out.
    for b in &mut o.books {
        b.mark = 13000;
    }
    o.account.equity = 2_440_000;
    for t in [7, 10] {
        o.tick = t;
        desk.on_tick(&o);
    }
    assert!(r.take_events().is_empty());
    for b in &mut o.books {
        b.mark = 10000;
    }
    o.account.shares = vec![35, 4];
    o.account.sellable = o.account.shares.clone();
    o.account.equity = 2_345_000;
    o.account.cash = 1_955_000;
    o.tick = 11;
    desk.on_tick(&o);
    o.tick = 13;
    assert_eq!(desk.on_tick(&o), [Action::CancelAll { stock: None }]);
    o.tick = 14;
    assert!(matches!(
        desk.on_tick(&o).as_slice(),
        [Action::Limit {
            stock: 0,
            side: Side::Sell,
            qty: 3,
            tif: Tif::Ioc,
            ..
        }]
    ));
    o.account.shares[0] -= 3;
    o.tick = 15;
    assert!(desk.on_tick(&o).is_empty());
    let log = r.take_events();
    assert_eq!(log[0].reference, 2_400_000);
    assert_eq!(log[1].shares, [32, 4]);
    assert_eq!(log[1].kind, "exit");
}

#[test]
fn makers_cancel_at_the_last_real_decision_before_rest() {
    let (s, mut a, timing, _) = setup();
    a.trading_only = true;
    a.slot = 2;
    let mut o = observation(99, true);
    o.open_orders.push(bot_api::OpenOrder {
        order_id: 1,
        stock: 0,
        side: Side::Buy,
        price: 9950,
        remaining: 3,
        placed_tick: 98,
    });
    let mut maker = agent(&s, a, timing, &Recorder::new(100), true);
    assert_eq!(maker.on_tick(&o), [Action::CancelAll { stock: None }]);
}

#[test]
fn maker_withdraws_only_unprofitable_stale_sides_within_action_budget() {
    let (s, mut a, timing, _) = setup();
    a.trading_only = true;
    a.slot = 2;
    let maker = agent(&s, a, timing, &Recorder::new(100), true);
    let profile = maker.profile.as_ref().unwrap();
    let mut o = observation(2, true);
    for (id, price) in [(1, 9999), (2, 9950)] {
        o.open_orders.push(bot_api::OpenOrder {
            order_id: id,
            stock: 1,
            side: Side::Buy,
            price,
            remaining: 1,
            placed_tick: 1,
        });
    }
    let mut actions = Vec::new();
    profile.withdraw(&o, 0, &mut actions, 0);
    profile.withdraw(&o, 1, &mut actions, 2);
    assert!(actions.is_empty());
    profile.withdraw(&o, 0, &mut actions, 2);
    assert_eq!(actions, vec![Action::Cancel { order_id: 1 }]);
}

#[test]
fn a_review_resets_only_the_active_benchmark_and_does_not_erase_pending_losses() {
    let (s, a, timing, original) = setup();
    let r = Roster::new(
        DividendTurnover {
            active_loss_bps: Some([200, 200]),
            review_ticks: Some([8, 8]),
            ..original.rule
        },
        5,
    );
    let rec = Recorder::new(100);
    let mut desk = participant(
        &s,
        timing,
        &rec,
        a,
        Behavior {
            revised: false,
            charts: None,
            classic_exits: Default::default(),
            aware: true,
            guard_quotes: true,
            pace_sales: false,
            maker_reserve: false,
            maker_budget: false,
            cash_rebid: false,
            learn_quotes: LearnQuotes::Off,
            confirm_pct: 50,
            short_trend_pct: 50,
            income_ticks: 0,
        },
        Some(&r),
        None,
    );
    let mut o = observation(8, true);
    o.account.cash = 2_200_000;
    o.account.equity = 2_600_000;
    desk.on_tick(&o);
    let m = desk.dividend_policy().unwrap().tenure.unwrap();
    assert_eq!(
        (m.initial_equity, m.review_equity, m.reviewed, m.generation),
        (2_400_000, 2_600_000, 8, 0)
    );
    o.account.cash = 2_120_000;
    o.account.equity = 2_520_000;
    for t in [15, 16, 17] {
        o.tick = t;
        desk.on_tick(&o);
    }
    let events = r.take_events();
    assert_eq!(
        events.iter().map(|e| (e.kind, e.tick)).collect::<Vec<_>>(),
        [("review", 8), ("stop", 17)]
    );
    assert_eq!(events[1].breached, Some(15));
    assert_eq!(events[1].reference, 2_600_000);
    assert_eq!(rec.planned(), 100);
}

#[test]
fn subscriptions_cannot_hide_losses_or_redemptions_trigger_a_stop() {
    let (mut s, mut assignment, timing, roster) = setup();
    s.rules.stocks.resize(5, s.rules.stocks[0].clone());
    s.shares.resize(5, 0);
    assignment.trading_only = true;
    let trader = agent(&s, assignment, timing, &Recorder::new(100), true);
    let mut desk = Desk::new(
        &s,
        assignment,
        Behavior {
            revised: false,
            charts: None,
            classic_exits: Default::default(),
            aware: true,
            guard_quotes: true,
            pace_sales: false,
            maker_reserve: false,
            maker_budget: false,
            cash_rebid: false,
            learn_quotes: LearnQuotes::Off,
            confirm_pct: 50,
            short_trend_pct: 50,
            income_ticks: 0,
        },
        roster,
        None,
        trader,
    );
    let mut o = observation(5, true);
    o.books.resize(5, o.books[0].clone());
    o.account.shares.resize(5, 0);
    o.account.sellable.resize(5, 0);
    let mut statement = DividendStatement {
        deposited: 600_000,
        ..Default::default()
    };
    desk.on_dividend_statement(statement);
    o.account.equity = 3_000_000;
    o.account.cash = 2_600_000;
    assert_eq!(desk.assessment(&o).unwrap().adjusted, 2_400_000);
    assert!(!desk.stop(&o));
    desk.schedule_review(o.tick, o.account.equity);
    desk.template.cash = o.account.cash;
    // Contracting the balance sheet is neutral to the review and to lifetime P&L.
    statement.withdrawn = 450_000;
    desk.on_dividend_statement(statement);
    o.account.equity -= 450_000;
    o.account.cash -= 450_000;
    o.tick = 9;
    assert_eq!(desk.assessment(&o).unwrap().adjusted, 3_000_000);
    assert!(!desk.stop(&o));
    assert!(desk.breached.is_none());
    // Even well above entry equity, a 300k trading loss breaches the 10% stop.
    statement.deposited += 900_000;
    desk.on_dividend_statement(statement);
    o.account.equity += 600_000;
    o.account.cash += 600_000;
    o.tick = 10;
    assert!(!desk.stop(&o));
    o.tick = 12;
    assert!(desk.stop(&o));
    desk.enter(&o);
    assert_eq!(desk.net_to_client(), 0);
    assert_eq!(desk.assessment(&o).unwrap().adjusted, o.account.equity);
}

#[test]
fn non_makers_choose_to_cancel_before_the_market_pause() {
    let (mut s, a, mut timing, _) = setup();
    s.rules.ticks_total = 200;
    timing.sessions = Some(activity::Sessions {
        period: 100,
        closed: 20,
        limited_pct: 0,
    });
    let mut trader = agent(&s, a, timing, &Recorder::new(200), true);
    trader.profile.as_mut().unwrap().guard_quotes = false;
    let mut o = observation(79, true);
    o.open_orders.push(bot_api::OpenOrder {
        order_id: 2,
        stock: 1,
        side: Side::Sell,
        price: 10050,
        remaining: 2,
        placed_tick: 77,
    });
    assert_eq!(trader.on_tick(&o), [Action::CancelAll { stock: None }]);
    assert!((80..100).all(|t| trader.dividend_waiting(t)));
    assert!(!trader.dividend_waiting(100));
    let clock = trader.clock.as_ref().unwrap();
    assert!(!clock.reopening(0) && clock.reopening(100) && !clock.reopening(105));
}

#[test]
fn funded_maker_uses_the_same_reduced_neutral_for_quoting_and_size() {
    let (mut s, mut a, timing, _) = setup();
    s.cash = 30_000;
    a.trading_only = true;
    a.slot = 2;
    let mut maker = agent(&s, a, timing, &Recorder::new(100), true);
    maker.maker_budget = true;
    maker.redemption = Some(10_000);
    let mut o = observation(2, true);
    o.account.equity = 430_000;
    o.account.cash = 30_000;
    let p = maker.profile.as_mut().unwrap();
    p.update(&o, &mut maker.assets);
    p.size_inventory(&o, &maker.assets, 10_000);
    assert_eq!(p.neutral_inventory(20), 14);
    let Proposal::Both { bid, ask, band } = p.proposal(&o, &maker.assets, 0, None) else {
        panic!()
    };
    assert_eq!(band, 2);
    // Holdings are still real: above the smaller upper band, only ask.
    let (_, buy, sell) = maker.paired_quotes(&o, 0, bid, ask, band);
    assert!(!buy && sell);
    assert_eq!(maker.assets[0].initial, 20);
    o.account.shares[0] = 14;
    o.account.cash += 60_000;
    let (_, buy, sell) = maker.paired_quotes(&o, 0, bid, ask, band);
    assert!(buy && sell);
}

fn waiting_desk() -> (Desk, Observation) {
    let (s, a, timing, r) = setup();
    let roster = Roster::with_investors(
        r.rule,
        5,
        Succession::Inherit,
        [0; STYLES.len()],
        Some((2, 100)),
    );
    let trader = agent(&s, a, timing, &Recorder::new(100), true);
    let mut d = Desk::new(
        &s,
        a,
        Behavior {
            revised: false,
            charts: None,
            classic_exits: Default::default(),
            aware: true,
            guard_quotes: true,
            pace_sales: false,
            maker_reserve: false,
            maker_budget: true,
            cash_rebid: true,
            learn_quotes: LearnQuotes::Off,
            confirm_pct: 50,
            short_trend_pct: 50,
            income_ticks: 0,
        },
        roster,
        None,
        trader,
    );
    let mut o = observation(3, true);
    o.account.equity = 2_100_000;
    o.account.cash = 1_700_000;
    assert!(!d.stop(&o));
    o.tick = 5;
    assert_eq!(d.on_tick(&o), vec![Action::CancelAll { stock: None }]);
    assert_eq!(d.tenure.state, "holding");
    assert!(d.agent.profile.is_some() && d.agent.intent.is_none());
    assert!(!d.roster.reserve(o.tick));
    (d, o)
}

#[test]
fn a_hold_resumes_on_the_same_basket_price_without_a_new_trader() {
    let (mut d, mut o) = waiting_desk();
    o.tick = 6;
    // A large personal distribution alone cannot manufacture a rebound.
    o.account.cash += 400_000;
    o.account.equity += 400_000;
    assert!(d.on_tick(&o).is_empty());
    assert_eq!(d.tenure.state, "holding");
    d.on_dividend_rights(0);
    o.tick = 7;
    o.books[0].mark = 12_500;
    o.account.gross = 450_000;
    o.account.equity += 50_000;
    assert!(d.on_tick(&o).is_empty());
    assert_eq!(d.tenure.state, "trading");
    assert_eq!(d.agent.rights, 0);
    assert_eq!(d.tenure.generation, 0);
    assert_eq!(d.tenure.initial_equity, 2_400_000);
    let events = d.roster.take_events();
    assert_eq!(
        events.iter().map(|e| e.kind).collect::<Vec<_>>(),
        ["hold", "resume"]
    );
    assert_eq!(events[0].recovery_value, Some(450_000));
    assert!(d.roster.reserve(7));
}

#[test]
fn expired_hold_exits_only_on_a_current_loss_and_never_reserves_twice() {
    for loss in [true, false] {
        let (mut d, mut o) = waiting_desk();
        let Phase::Holding { end, .. } = d.phase else {
            panic!()
        };
        o.tick = end;
        if !loss {
            o.account.cash += 300_000;
            o.account.equity += 300_000;
        }
        assert!(d.on_tick(&o).is_empty());
        if loss {
            assert_eq!(d.tenure.state, "unwind");
            assert!(!d.roster.reserve(end));
            assert!(d.agent.profile.is_none());
            assert_eq!(d.roster.take_events()[1].kind, "stop");
        } else {
            assert_eq!(d.tenure.state, "trading");
            assert_eq!(d.roster.take_events()[1].kind, "release");
            // A subsequent confirmed drawdown cannot start a second wait.
            o.account.cash -= 300_000;
            o.account.equity -= 300_000;
            o.tick += 1;
            assert!(!d.stop(&o));
            o.tick += 2;
            assert!(d.stop(&o));
            assert_eq!(d.tenure.state, "unwind");
        }
    }
}
