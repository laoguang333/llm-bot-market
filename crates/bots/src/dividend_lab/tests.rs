use super::*;
use crate::news_test_support::{observation, start};
use activity::{Execution, Mode};
use bot_api::{Level, OpenOrder};

fn learner(ticks: Tick) -> (Learner, Observation, Arc<Recorder>) {
    let mut s = start();
    s.rules.ticks_total = ticks;
    s.rules.dividend_scale = 1000;
    s.params.insert("memory".into(), 1.);
    s.params.insert("every".into(), 1.);
    s.params.insert("lot".into(), 8.);
    let rec = Recorder::new(ticks);
    let settings = Settings {
        mode: Mode::Independent,
        execution: Execution::Follow,
        min_active: 2,
        max_active: 80,
        clusters: 1,
        continuous_seats: false,
        sessions: None,
        seed: 77,
    };
    let clock = Clock::new(&s, settings, false, rec.clone());
    let mut obs = observation(0, true);
    obs.ticks_total = ticks;
    obs.books[0].asks.clear();
    obs.books[0].bids.clear();
    (Learner::new(&s, Some(clock)), obs, rec)
}

#[test]
fn revised_research_seat_requires_a_turn_and_a_real_fill_before_exit() {
    let mut t = Trader::new(&start(), None);
    t.overlay = vec![Default::default(); 2];
    let mut o = observation(300, true);
    t.fast[0] = 10050.;
    t.slow[0] = 10200.;
    assert_eq!(t.research_target(&o, 0, 0.), 20);
    t.fast[0] = 9995.;
    assert_eq!(t.research_target(&o, 0, 0.), 22);
    // An unfilled IOC is not a new position. Only actual receipts change cost.
    assert_eq!(t.research_target(&o, 0, 0.), 22);
    let mut f = bot_api::Fill {
        order_id: 1,
        tick: 300,
        stock: 0,
        side: Side::Buy,
        price: 10010,
        qty: 1,
        maker: false,
        fee: 6,
    };
    t.overlay[0].receive(&f);
    o.account.shares[0] = 21;
    o.tick = 301;
    assert_eq!(t.research_target(&o, 0, 0.), 21);
    o.books[0].bids[0].price = 10220;
    assert_eq!(t.research_target(&o, 0, 0.), 20);
    o.books[0].bids[0].price = 9990;
    assert_eq!(t.research_target(&o, 0, 0.), 20);
    f.side = Side::Sell;
    f.tick = 302;
    t.overlay[0].receive(&f);
    o.account.shares[0] = 20;
    o.tick = 304;
    assert_eq!(t.research_target(&o, 0, 0.), 20);
    o.tick = 400;
    assert_eq!(t.research_target(&o, 0, 0.), 22);
    assert_eq!(t.research_target(&o, 0, -1.), 20);
}

#[test]
fn guarded_maker_uses_one_cash_budget_for_five_unequal_books() {
    let (mut bot, mut o, _) = learner(30);
    let prices = [10_000, 10_000, 10_000, 10_000, 20_000];
    bot.assets.resize(5, bot.assets[0]);
    o.account.shares = vec![20; 5];
    o.account.sellable = o.account.shares.clone();
    o.books = vec![o.books[1].clone(); 5];
    for (book, &price) in o.books.iter_mut().zip(&prices) {
        book.mark = price;
        book.bids[0].price = price;
        book.asks[0].price = price + 20;
    }
    // One side has no standing bid. The capital estimate must use the mark.
    o.books[4].bids.clear();
    let cash = 2 * (4 * 10_005 + 20_010);
    o.account.cash = cash;
    o.account.buying_power = cash;
    let quote = |b: &Learner, view: &Observation, s: usize| {
        b.paired_quotes(view, s, prices[s], prices[s] + 20, 10).0
    };
    let amount = |orders: &[Action]| {
        orders
            .iter()
            .find_map(|a| match a {
                Action::Limit {
                    side: Side::Buy,
                    qty,
                    ..
                } => Some(*qty),
                _ => None,
            })
            .unwrap_or(0)
    };
    assert_eq!(amount(&quote(&bot, &o, 0)), 8);
    bot.maker_budget = true;
    for (s, &price) in prices.iter().enumerate() {
        let n = amount(&quote(&bot, &o, s));
        assert_eq!(n, 2);
        o.account.reserved_buy += n * (price + price / 2000);
        o.account.buying_power = cash - o.account.reserved_buy;
        o.open_orders.push(OpenOrder {
            order_id: s as u64 + 1,
            stock: s,
            side: Side::Buy,
            price,
            remaining: n,
            placed_tick: 0,
        });
    }
    assert_eq!(o.account.buying_power, 0);
    // Re-evaluating a fully funded book preserves the queue, not a second order.
    assert!(!quote(&bot, &o, 4).iter().any(|a| matches!(
        a,
        Action::Cancel { .. }
            | Action::Limit {
                side: Side::Buy,
                ..
            }
    )));
}

#[test]
fn scarce_bid_capacity_respects_real_fees_and_skips_full_books() {
    let (mut bot, mut o, _) = learner(30);
    bot.maker_budget = true;
    let mut qty = |cash, other| {
        o.account.cash = cash;
        o.account.buying_power = 2_000_000;
        o.account.shares[1] = other;
        let (orders, _, _) = bot.paired_quotes(&o, 0, 10_000, 10_020, 4);
        orders
            .iter()
            .find_map(|a| match a {
                Action::Limit {
                    side: Side::Buy,
                    qty,
                    ..
                } => Some(*qty),
                _ => None,
            })
            .unwrap_or(0)
    };
    assert_eq!(qty(10004, 20), 0);
    assert_eq!(qty(10005, 20), 1);
    assert_eq!(qty(40020, 20), 2);
    assert_eq!(qty(40020, 24), 4);
}

#[test]
fn paired_maker_respects_cash_inventory_and_queue_priority() {
    let (mut bot, mut o, _) = learner(30);
    o.account.sellable = o.account.shares.clone();
    let quote = |b: &Learner, v: &Observation| b.paired_quotes(v, 0, 9990, 10010, 10);
    let (both, bid, ask) = quote(&bot, &o);
    assert!(bid && ask);
    assert!(matches!(
        both.as_slice(),
        [
            Action::Limit {
                side: Side::Buy,
                qty: 8,
                ..
            },
            Action::Limit {
                side: Side::Sell,
                qty: 8,
                ..
            }
        ]
    ));
    o.account.buying_power = 0;
    o.account.cash = 0;
    let (one, bid, ask) = quote(&bot, &o);
    assert!(!bid && ask);
    assert!(matches!(
        one.as_slice(),
        [Action::Limit {
            side: Side::Sell,
            ..
        }]
    ));
    o.open_orders = vec![
        OpenOrder {
            order_id: 1,
            stock: 0,
            side: Side::Buy,
            price: 9990,
            remaining: 3,
            placed_tick: 0,
        },
        OpenOrder {
            order_id: 2,
            stock: 0,
            side: Side::Sell,
            price: 10010,
            remaining: 4,
            placed_tick: 0,
        },
    ];
    o.account.reserved_buy = 9995 * 3;
    o.account.cash = o.account.reserved_buy;
    o.account.sellable[0] = 16;
    let (actions, bid, ask) = quote(&bot, &o);
    assert!(actions.is_empty() && bid && ask);
    // Selling down an overweight inventory is the only permissible side.
    o.account.shares[0] = 30;
    o.account.sellable[0] = 26;
    let (one, bid, ask) = quote(&bot, &o);
    assert!(!bid && ask);
    assert_eq!(one, vec![Action::Cancel { order_id: 1 }]);
    bot.max_orders = 1;
    o.open_orders.clear();
    let (actions, _, _) = bot.paired_quotes(&o, 0, 9990, 10010, 0);
    assert!(matches!(
        actions.as_slice(),
        [Action::Limit {
            side: Side::Sell,
            qty: 8,
            ..
        }]
    ));
}

#[test]
fn profit_is_a_single_tagged_ioc_even_after_a_resting_order() {
    let (bot, mut obs, _) = learner(30);
    obs.open_orders.push(OpenOrder {
        order_id: 99,
        stock: 0,
        side: Side::Buy,
        price: 9995,
        remaining: 1,
        placed_tick: 0,
    });
    let (actions, desired) = bot.quote(
        &obs,
        0,
        None,
        Proposal::TakeProfit {
            bid: 9990,
            quantity: 12,
            unit_cost: 9500,
        },
    );
    assert_eq!(desired, Some((Side::Sell, 8)));
    assert!(matches!(actions.as_slice(),[
        Action::Cancel{order_id:99},
        Action::Limit{price:9990,qty:8,side:Side::Sell,tif:Tif::Ioc,cid,..}
    ] if *cid == styles::PROFIT_TAG | 9500));
}

#[test]
fn all_four_public_strategies_ignore_both_held_and_flat_income() {
    for family in [
        styles::Family::Mixed,
        styles::Family::Adaptive(styles::Adaptive::default()),
        styles::Family::Adaptive(styles::Adaptive {
            pressure: Some(styles::Pressure {
                holders_pct: 100,
                release: true,
                rush_pct: 100,
                post_bps: 50,
                cap_bps: 300,
                budget_pct: 100,
                fast_exit: true,
                ..Default::default()
            }),
            ..Default::default()
        }),
    ] {
        for slot in 0..4 {
            let (mut a, mut obs, _) = learner(80);
            let (mut b, _, _) = learner(80);
            for agent in [&mut a, &mut b] {
                agent.profile = Some(Profile::new(
                    &start(),
                    styles::Assignment {
                        family,
                        trading_only: true,
                        slot,
                        seed: 81,
                        common_prices: false,
                        risk: true,
                    },
                ));
            }
            for t in 0..80 {
                obs.tick = t;
                obs.account.shares[1] = 0;
                for book in &mut obs.books {
                    book.last = 10000 + 50 * i64::from(t % 7);
                    book.mark = book.last;
                    book.dividend = -1_000_000;
                }
                let left = a.on_tick(&obs);
                for book in &mut obs.books {
                    book.dividend = 1_000_000;
                }
                assert_eq!(left, b.on_tick(&obs));
                assert!(a.dividend_estimate(0).is_none());
                assert!(b.dividend_estimate(1).is_none());
            }
        }
    }
}

#[test]
fn rebids_use_only_the_cash_left_after_cancelling_one_order() {
    let (mut bot, mut o, _) = learner(240_000);
    bot.fee = 2;
    bot.min_fee = 1;
    o.account.buying_power = 0;
    // 601002, payout 10x. Map the stock being repriced to book 0 and
    // the unrelated live bid, if any, to book 1.
    for (tick, cash, reserved, old, bid, qty, expected) in [
        (82_607, 2266, 2302, 1150, 1148, 2, 1),
        (126_459, 12100, 12108, 1523, 1522, 5, 4),
    ] {
        o.tick = tick;
        o.account.cash = cash;
        o.account.reserved_buy = reserved;
        o.open_orders = vec![OpenOrder {
            order_id: 1,
            stock: 0,
            side: Side::Buy,
            price: old,
            remaining: qty,
            ..OpenOrder::default()
        }];
        if tick == 126_459 {
            o.open_orders.push(OpenOrder {
                order_id: 2,
                stock: 1,
                side: Side::Buy,
                price: 1121,
                remaining: 4,
                ..OpenOrder::default()
            });
        }
        let cancel = Action::Cancel { order_id: 1 };
        let limit = || Proposal::Limit(Side::Buy, bid, qty);
        bot.cash_rebid = false;
        assert_eq!(
            bot.quote(&o, 0, None, limit()).0,
            vec![cancel.clone(), Action::limit(0, Side::Buy, bid, qty)]
        );
        bot.cash_rebid = true;
        let (orders, desired) = bot.quote(&o, 0, None, limit());
        assert_eq!(
            orders,
            vec![cancel.clone(), Action::limit(0, Side::Buy, bid, expected)]
        );
        assert_eq!(desired, Some((Side::Buy, expected)));
        let other = reserved - (old + 1) * qty;
        assert!(expected * (bid + 1) <= cash - other && (expected + 1) * (bid + 1) > cash - other);
        o.account.cash = other + (bid + 1) * qty;
        assert_eq!(bot.quote(&o, 0, None, limit()).1, Some((Side::Buy, qty)));
        o.account.cash = other - 1;
        assert_eq!(bot.quote(&o, 0, None, limit()), (vec![cancel], None));
    }
}

#[test]
fn chase_and_relief_obey_cash_sellable_size_and_the_existing_lot() {
    let (bot, mut o, _) = learner(100);
    o.account.buying_power = 0;
    let bid = || Proposal::Cross {
        side: Side::Buy,
        limit: 10000,
        qty: 100,
        rest: true,
        tag: styles::CHASE_TAG,
    };
    assert!(bot.quote(&o, 0, None, bid()).0.is_empty());
    o.open_orders.push(OpenOrder {
        order_id: 9,
        stock: 0,
        side: Side::Buy,
        price: 10000,
        remaining: 3,
        placed_tick: 0,
    });
    let (orders, _) = bot.quote(&o, 0, None, bid());
    assert!(matches!(
        orders.as_slice(),
        [
            Action::Cancel { order_id: 9 },
            Action::Limit {
                side: Side::Buy,
                qty: 3,
                tif: Tif::Gtc,
                ..
            }
        ]
    ));
    let exit = || Proposal::Cross {
        side: Side::Sell,
        limit: 10200,
        qty: 80,
        rest: false,
        tag: styles::RELEASE_TAG | 10000,
    };
    for (held, n) in [(4, 4), (20, 8)] {
        o.account.shares[0] = held;
        let (orders, _) = bot.quote(&o, 0, None, exit());
        assert!(
            matches!(orders.as_slice(),[Action::Cancel{order_id:9},Action::Limit{side:Side::Sell,qty,tif:Tif::Ioc,..}] if *qty==n)
        );
    }
}

#[test]
fn wealth_guard_cancels_another_books_bid_while_unwinding() {
    let (mut bot, mut obs, _) = learner(12);
    bot.profile = Some(Profile::new(
        &start(),
        styles::Assignment {
            family: styles::Family::Mixed,
            trading_only: false,
            slot: 3,
            seed: 72,
            common_prices: false,
            risk: true,
        },
    ));
    obs.open_orders.push(OpenOrder {
        order_id: 471,
        stock: 1,
        side: Side::Buy,
        price: 9000,
        remaining: 2,
        placed_tick: 0,
    });
    obs.account.equity = 2_200_000;
    let result = bot.on_tick(&obs);
    assert!(matches!(
        result.as_slice(),
        [
            Action::Limit {
                stock: 0,
                side: Side::Sell,
                qty: 8,
                ..
            },
            Action::Cancel { order_id: 471 }
        ]
    ));
    assert_eq!(bot.dividend_policy().unwrap().risk_events, 1);
}

#[test]
fn an_empty_opposite_book_can_fill_later_without_reissuing_the_whole_lot() {
    for side in [Side::Buy, Side::Sell] {
        let (mut bot, mut obs, rec) = learner(12);
        let sign = if side == Side::Buy { 1 } else { -1 };
        obs.books[0].dividend = 25 + sign * 100;
        let quote = bot.on_tick(&obs);
        let [Action::Limit {
            stock: 0,
            side: actual,
            price,
            qty: 8,
            tif: Tif::Gtc,
            ..
        }] = quote.as_slice()
        else {
            panic!("missing first GTC")
        };
        assert_eq!(side, *actual);
        let plan = bot.intent.unwrap();
        assert_eq!(plan.until, 7);
        obs.open_orders.push(OpenOrder {
            stock: 0,
            side,
            price: *price,
            remaining: 8,
            placed_tick: 0,
            order_id: 471,
        });
        obs.tick = 1;
        assert!(bot.on_tick(&obs).is_empty()); // Keep queue priority.
        assert_eq!(bot.intent.unwrap().until, 7);
        obs.tick = 2;
        obs.account.shares[0] += sign * 3;
        obs.open_orders[0].remaining = 5;
        obs.books[0].dividend = 25 + sign * 200;
        let next = bot.on_tick(&obs);
        assert!(matches!(next.as_slice(),[Action::Cancel{order_id:471},
            Action::Limit {stock:0,side:which,qty:5,..}] if *which==side));
        assert_eq!(bot.intent.unwrap().target, 20 + sign * 8);
        assert_eq!(rec.finish()[2].delayed_fills, 1);
        obs.tick = 3;
        obs.open_orders.clear();
        obs.account.shares[0] += sign * 5;
        assert!(matches!(
            bot.on_tick(&obs).as_slice(),
            [Action::Limit { stock: 1, .. }]
        ));
    }
}

#[test]
fn time_expires_without_a_forced_trade_or_an_automatic_daily_cancel() {
    let (mut bot, mut obs, _) = learner(2);
    let order = bot.on_tick(&obs);
    let Action::Limit { price, side, .. } = order[0] else {
        unreachable!()
    };
    obs.open_orders.push(OpenOrder {
        order_id: 8,
        stock: 0,
        price,
        side,
        remaining: 8,
        placed_tick: 0,
    });
    obs.tick = 1;
    assert!(bot.on_tick(&obs).is_empty());
    assert!(bot.intent.is_none());
    assert!(bot.dividend_waiting(2));
}

#[test]
fn a_reversal_abandons_the_old_target_without_overriding_price_limits() {
    let (mut bot, mut obs, _) = learner(10);
    let order = bot.on_tick(&obs);
    let Action::Limit { price, side, .. } = order[0] else {
        unreachable!()
    };
    obs.open_orders.push(OpenOrder {
        order_id: 9,
        stock: 0,
        price,
        side,
        remaining: 8,
        placed_tick: 0,
    });
    obs.tick = 1;
    obs.books[0].dividend = -75;
    assert!(matches!(
        bot.on_tick(&obs).as_slice(),
        [
            Action::Cancel { order_id: 9 },
            Action::Limit {
                stock: 0,
                side: Side::Sell,
                ..
            }
        ]
    ));
    assert_eq!(bot.intent.unwrap().side, Side::Sell);
    obs.tick = 2;
    obs.open_orders[0].side = Side::Sell;
    obs.books[0].dividend = 25;
    assert_eq!(bot.on_tick(&obs), vec![Action::Cancel { order_id: 9 }]);
    assert!(bot.intent.is_none());
}

#[test]
fn sleeping_and_active_filters_see_the_same_personal_sample_and_mark() {
    let (mut asleep, _, _) = learner(80);
    let (mut awake, mut obs, _) = learner(80);
    asleep.alpha = 1. / 12.;
    awake.alpha = asleep.alpha;
    for t in 0..50 {
        let samples = [-300 + 11 * i64::from(t), -40];
        let marks = [9900 + i64::from(t), 9000];
        asleep.on_dividend_rest(DividendRest {
            tick: t,
            samples: &samples,
            marks: &marks,
            panel: None,
        });
        obs.tick = t;
        for j in 0..2 {
            obs.books[j].dividend = samples[j];
            obs.books[j].mark = marks[j];
        }
        let _ = awake.on_tick(&obs);
        for j in 0..2 {
            assert_eq!(awake.assets[j].anchor, asleep.assets[j].anchor);
            assert_eq!(awake.assets[j].mean, asleep.assets[j].mean);
        }
    }
}

#[test]
fn ioc_seat_can_wait_for_a_missing_offer_then_take_it() {
    let (mut ordinary, mut obs, _) = learner(400);
    let s = start();
    let mut seat = Trader::new(&s, ordinary.clock.take());
    seat.fast[0] = 10500.;
    assert!(seat.on_tick(&obs).is_empty());
    assert_eq!(seat.intent.unwrap().stock, 0);
    obs.tick = 1;
    obs.books[0].asks = vec![Level {
        price: 10002,
        qty: 4,
    }];
    let actions = seat.on_tick(&obs);
    assert!(matches!(
        actions.as_slice(),
        [Action::Limit {
            stock: 0,
            price: 10002,
            tif: Tif::Ioc,
            ..
        }]
    ));
}
