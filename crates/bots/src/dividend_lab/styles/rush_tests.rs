use super::*;
use crate::dividend_lab::styles::Family;
use crate::news_test_support::{observation, start};
use bot_api::OpenOrder;

fn desk() -> Box<Rush> {
    let mut trader = Rush::new(
        &start(),
        Assignment {
            family: Family::Mixed,
            slot: 3,
            trading_only: true,
            seed: 91,
            common_prices: false,
            risk: true,
        },
        Style::Flow,
        Pressure {
            rush_pct: 100,
            post_bps: 50,
            cap_bps: 300,
            breakout: true,
            fast_exit: true,
            budget_pct: 100,
            ..Default::default()
        },
    )
    .unwrap();
    trader.tolerance = 70;
    trader.pause = 100;
    trader.stale = 10;
    trader.pullback = 80;
    trader
}

fn rally(t: Tick) -> Observation {
    let mut o = observation(t, true);
    o.books[1].last = 11200;
    o.books[1].mark = 11000;
    o.books[1].asks.clear();
    o
}

#[test]
fn revised_rush_keeps_original_price_cap_and_accounts_for_partial_purchases() {
    let mut r = desk();
    r.revised = true;
    r.stretch = 600.;
    let mut o = rally(20);
    o.account.equity = 1_000_000;
    assert!(matches!(
        r.decide(&o, 20, false),
        Some((1, Proposal::Cross { qty: 2, .. }))
    ));
    let cap = r.focus.as_ref().unwrap().ceiling;
    o.tick += 1;
    o.books[1].last += 200;
    o.books[1].mark += 200;
    o.account.shares[1] += 1;
    assert!(
        matches!(r.decide(&o, 19, false), Some((1, Proposal::Cross { qty: 1, limit, .. })) if limit <= cap)
    );
    o.account.shares[1] += 1;
    assert!(matches!(r.decide(&o, 18, false), Some((1, Proposal::Wait))));
}

#[test]
fn exit_groups_are_nested_without_changing_the_entry_draws() {
    let mut selected = 0;
    for id in 0..200 {
        let a = Assignment {
            family: Family::Mixed,
            slot: 3,
            trading_only: true,
            seed: 91,
            common_prices: false,
            risk: true,
        };
        let mut initial = start();
        initial.account_index = id;
        let make = |fast_pct| {
            Rush::new(
                &initial,
                a,
                Style::Flow,
                Pressure {
                    rush_pct: 100,
                    fast_exit: true,
                    fast_pct,
                    budget_pct: 100,
                    ..Default::default()
                },
            )
            .unwrap()
        };
        let original = make(None);
        let mut inside = false;
        for pct in [0, 10, 25, 50, 75, 100] {
            let r = make(Some(pct));
            assert!(!inside || r.fast_exit());
            assert_eq!(r.tolerance, original.tolerance);
            assert_eq!(r.stretch, original.stretch);
            assert_eq!(r.span, original.span);
            assert_eq!(r.watch[0].capacity, original.watch[0].capacity);
            if pct == 0 {
                assert!(!r.fast_exit())
            }
            if pct == 25 {
                selected += usize::from(r.fast_exit());
            }
            inside = r.fast_exit();
        }
        assert!(inside);
    }
    assert!((20..80).contains(&selected));
}

#[test]
fn same_signal_price_capacity_and_attention_can_post_or_cancel() {
    for ioc in [true, false] {
        let mut d = desk();
        d.settings.ioc = ioc;
        let mut o = rally(0);
        assert!(d.decide(&o, 4, false).is_none());
        d.ready = 3;
        o.tick = 1;
        assert!(d.decide(&o, 5, false).is_none());
        o.tick = 3;
        let Some((
            1,
            Proposal::Cross {
                side: Side::Buy,
                limit,
                qty,
                tag: CHASE_TAG,
                rest,
            },
        )) = d.decide(&o, 8, false)
        else {
            panic!()
        };
        assert_eq!((limit, qty, rest), (11256, d.watch[1].capacity, !ioc));
        o.tick = 4;
        o.books[1].last = 12000;
        assert!(matches!(
            d.decide(&o, 7, false),
            Some((1, Proposal::Cross { limit: 11330, .. }))
        ));
        o.account.shares[1] += qty;
        o.tick = 5;
        assert!(matches!(d.decide(&o, 6, false), Some((1, Proposal::Wait))));
        o.tick = 6;
        o.books[1].last = 11800;
        assert!(
            matches!(d.decide(&o,5,false),Some((1,Proposal::Cross{qty:n,tag:EXIT_TAG,side:Side::Sell,rest:false,..})) if n==qty)
        );
        o.tick = 7;
        o.account.shares[1] = 21;
        assert!(matches!(
            d.decide(&o, 4, false),
            Some((1, Proposal::Cross { qty: 1, .. }))
        ));
        o.tick = 8;
        o.account.shares[1] = 20;
        assert!(d.decide(&o, 3, false).is_none());
        assert_eq!(d.ready, 108);
    }
}

#[test]
fn no_exit_of_original_inventory_and_unfilled_bids_are_cancelled() {
    let mut d = desk();
    let mut o = rally(0);
    assert!(d.decide(&o, 12, false).is_some());
    o.tick = 10;
    o.open_orders.push(OpenOrder {
        order_id: 2,
        stock: 1,
        side: Side::Buy,
        price: 11256,
        remaining: 8,
        placed_tick: 0,
    });
    assert!(matches!(d.decide(&o, 2, false), Some((1, Proposal::Wait))));
    assert!(d.focus.is_none());
}

#[test]
fn stall_trigger_respects_gate_and_defensive_state() {
    for from in [10, 11] {
        let mut d = desk();
        d.settings.fast_exit_from = from;
        let mut o = rally(0);
        assert!(d.decide(&o, 20, true).is_none());
        o.tick = 1;
        assert!(d.decide(&o, 19, false).is_some());
        o.tick = 10;
        o.account.shares[1] += 3;
        // Defense can trigger even before the ten-tick high expires.
        let response = d.decide(&o, 10, true);
        assert_eq!(response.is_some(), from == 10);
        assert_eq!(d.focus.is_some(), from == 10);
    }
}

#[test]
fn long_high_filters_a_rebound_even_when_both_momentum_scores_pass() {
    for breakout in [true, false] {
        let mut d = desk();
        d.settings.breakout = breakout;
        d.watch[1].high = 12500.;
        assert_eq!(d.decide(&rally(0), 20, false).is_none(), breakout);
    }
}
