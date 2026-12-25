use super::*;
use crate::news_test_support::{observation, start};
use bot_api::Level;

fn build(trading_only: bool, slot: usize) -> Profile {
    let mut s = start();
    s.rules.dividend_scale = 1000;
    Profile::new(
        &s,
        Assignment {
            family: Family::Mixed,
            trading_only,
            slot,
            seed: 77,
            common_prices: false,
            risk: true,
        },
    )
}

fn assets() -> [Belief; 2] {
    [Belief {
        initial: 20,
        opening: 10000,
        anchor: 10000.,
        mean: 25.,
    }; 2]
}

#[test]
fn live_income_and_ranking_do_not_buy_missing_rights_or_trade_near_ties() {
    for slot in [0, 1] {
        let mut p = build(false, slot);
        p.revised = true;
        p.state[0].income = 120.;
        assert!(p.live_score(0, 40.) > 40.);
        p.rights_changed(2);
        assert!(p.live_score(0, 40.) <= 0.);
    }
    let mut p = build(false, 1);
    p.revised = true;
    p.state[0].income = 1.;
    assert!(p.live_score(0, 40.).abs() < 10.);
    p.state[1].income = 120.;
    assert!(p.live_score(0, 40.) < -40.);
}

#[test]
fn income_loss_preserves_resale_value_and_expensive_holdings_need_no_forced_trim() {
    let mut p = build(false, 0);
    p.revised = true;
    let basket = [assets()[0]; 5];
    p.state[0].slow = 12_000.;
    p.state[0].income = 150.;
    let before = p.live_score(0, 40.);
    p.rights_changed(2);
    let resale = p.live_score(0, 40.);
    assert!(resale > 40. && (before - resale - 150.).abs() < 1e-8);

    let mut o = observation(80, true);
    o.account.equity = 1_300_000;
    o.account.gross = 400_000;
    assert!(matches!(
        p.proposal(&o, &basket, 0, None),
        Proposal::Limit(Side::Buy, _, 5)
    ));
    // The 75% gross guard binds even if there is spare single-stock room.
    o.account.gross = 970_000;
    assert!(matches!(p.proposal(&o, &basket, 0, None), Proposal::Wait));
    // A price rise above the single-stock cap only blocks new risk.
    o.account.shares[0] = 30;
    assert!(matches!(p.proposal(&o, &basket, 0, None), Proposal::Wait));
    // Repurchasing an underweight core remains possible.
    o.account.shares[0] = 3;
    assert!(matches!(
        p.proposal(&o, &basket, 0, None),
        Proposal::Limit(Side::Buy, _, 10)
    ));
}

#[test]
fn a_premium_cannot_liquidate_all_of_a_valuable_private_contract() {
    let basket = [assets()[0]; 5];
    let mut o = observation(101, true);
    o.account.equity = 2_000_000;
    for slot in [0, 2] {
        let mut p = build(false, slot);
        p.revised = true;
        let x = &mut p.state[0];
        x.spot = 11_000.;
        x.income = 500.;
        // A premium triggers a sale from the discount sleeve. The income
        // holder can still buy, and the discount investor keeps its core.
        let proposal = p.proposal(&o, &basket, 0, None);
        if slot == 0 {
            assert!(matches!(proposal, Proposal::Limit(Side::Buy, _, _)));
        } else {
            assert!(matches!(proposal, Proposal::Limit(Side::Sell, _, 1)));
        }
        p.rights_changed(2);
        let Proposal::Limit(Side::Sell, _, qty) = p.proposal(&o, &basket, 0, None) else {
            panic!("a vanished premium was still counted as personal income");
        };
        assert!(qty > 5);
    }
}

#[test]
fn a_wide_market_blocks_an_unfunded_flow_reversal() {
    let mut p = build(true, 3);
    p.revised = true;
    p.state[0].flow = 0.8;
    p.state[0].flow_avg = 0.8;
    p.state[0].tape = 0.8;
    let mut o = observation(100, true);
    o.books[0].asks[0].price = 10_100;
    assert!(matches!(p.proposal(&o, &assets(), 0, None), Proposal::Wait));
    o.books[0].asks[0].price = 10_001;
    assert!(matches!(
        p.proposal(&o, &assets(), 0, None),
        Proposal::Limit(Side::Buy, _, _)
    ));
}

#[test]
fn order_flow_needs_outside_depth_and_a_matching_print() {
    let mut o = observation(10, true);
    o.open_orders.push(bot_api::OpenOrder {
        stock: 0,
        order_id: 15,
        side: Side::Buy,
        placed_tick: 9,
        price: 9990,
        remaining: 92,
    });
    assert_eq!(live::outside_depth(&o, 0, 100., 100.), (8., 100.));
    o.open_orders[0].price = 9876;
    assert_eq!(live::outside_depth(&o, 0, 100., 100.), (100., 100.));
    let mut p = build(true, 3);
    p.revised = true;
    p.state[0].flow = 0.8;
    p.state[0].flow_avg = 0.6;
    assert_eq!(p.live_score(0, 30.), 0.);
    p.state[0].tape = -1.;
    assert_eq!(p.live_score(0, 30.), 0.);
    p.state[0].tape = 1.;
    assert!(p.live_score(0, 30.) > 30.);
    assert_eq!(
        p.passive_bound(&o.books[0], p.state[0], 25., 1.),
        Some(10009)
    );
    assert_eq!(
        p.passive_bound(&o.books[0], p.state[0], -25., -1.),
        Some(9991)
    );
    assert_eq!(p.passive_bound(&o.books[0], p.state[0], 75., 1.), None);
    o.books[0].asks.clear();
    assert_eq!(p.passive_bound(&o.books[0], p.state[0], 25., 1.), None);
    p.state[0].bias = 1;
    p.state[0].tape = -1.;
    let soft = p.live_score(0, 30.);
    assert!(soft > 0. && soft < 30.);
    p.state[0].flow = -0.8;
    p.state[0].flow_avg = -0.6;
    assert!(p.live_score(0, 30.) < -30.);
}

#[test]
fn the_first_snapshot_after_a_pause_cannot_stand_in_for_the_entire_break() {
    let mut p = build(true, 3);
    p.revised = true;
    let mut o = observation(200, true);
    p.last_update = Some(20);
    p.state[0].flow_avg = -0.9;
    p.update(&o, &mut assets());
    let x = p.state[0];
    assert!(x.flow > 0. && (x.flow_avg - x.flow / 3.).abs() < 1e-8);

    o.books[0].asks[0].price = 10450;
    o.books[0].bids[0].price = 10445;
    p.state[0].flow_avg = 0.9;
    p.state[0].spot = 10450.;
    let Proposal::Limit(Side::Buy, price, qty) = p.proposal(&o, &assets(), 0, None) else {
        panic!("missing early flow bid");
    };
    assert!(price < 10100 && qty == 2);
}

#[test]
fn entry_and_exit_bands_have_memory() {
    let mut x = Signal {
        spot: 1000.,
        ..Signal::default()
    };
    for (score, bias) in [
        (30., 0),
        (51., 1),
        (30., 1),
        (10., 0),
        (-50., -1),
        (-20., -1),
        (80., 1),
    ] {
        x.latch(score, 50., 10.);
        assert_eq!(x.bias, bias);
    }
}

#[test]
fn public_price_sources_and_scheduled_updates_use_only_current_observations() {
    let mut o = observation(0, true);
    o.books[0].last = 10001;
    o.books[0].mark = 9999;
    o.books[0].bids = vec![Level {
        price: 9996,
        qty: 1,
    }];
    o.books[0].asks = vec![Level {
        price: 10008,
        qty: 1,
    }];
    o.trades[0][0].price = 9998;
    let mut other = o.trades[0][0];
    other.qty *= 3;
    other.price = 10006;
    o.trades[0].push(other);
    assert_eq!(Source::Mark.read(&o, 0), 9999.);
    assert_eq!(Source::Last.read(&o, 0), 10001.);
    assert_eq!(Source::Midpoint.read(&o, 0), 10002.);
    assert_eq!(Source::Recent.read(&o, 0), 10004.);
    o.trades[0].clear();
    o.books[0].asks.clear();
    assert_eq!(Source::Midpoint.read(&o, 0), 10001.);
    assert_eq!(Source::Recent.read(&o, 0), 10001.);

    let mut p = build(false, 0);
    p.source = Source::Last;
    p.stats.valuation_interval = 7;
    let mut a = assets();
    p.update(&o, &mut a);
    let stored = p.state[0];
    o.tick = 6;
    o.books[0].last = 12000;
    a[0].mean = 123.;
    p.update(&o, &mut a);
    assert_eq!(p.stats.updates, 1);
    assert_eq!(p.state[0].spot, stored.spot);
    assert_eq!(p.state[0].income, stored.income);
    o.tick = 73;
    o.books[0].last = 10500;
    p.update(&o, &mut a);
    assert_eq!(p.stats.updates, 2);
    assert_eq!(p.state[0].spot, 10500.);
    assert!(p.state[0].slow > stored.slow && p.state[0].slow < 10500.);
    assert!(p.state[0].income > stored.income);
}

#[test]
fn an_identical_price_rally_gives_opposite_targets() {
    let mut o = observation(1, true);
    o.account.equity = 800_000;
    o.books[0].last = 10400;
    for (i, side) in [(0, Side::Buy), (1, Side::Sell)] {
        let mut p = build(true, i);
        p.state[0] = Signal {
            slow: 10000.,
            spot: 10400.,
            fast: 10300.,
            ..Signal::default()
        };
        assert!(matches!(p.proposal(&o,&assets(),0,None),Proposal::Limit(s,_,q) if s==side&&q>0));
    }
}

#[test]
fn trailing_exit_waits_for_the_previous_trend_to_clear() {
    let mut p = build(true, 0);
    let o = observation(1, true);
    p.state[0] = Signal {
        slow: 10000.,
        fast: 10300.,
        spot: 10500.,
        ..Signal::default()
    };
    assert!(matches!(
        p.proposal(&o, &assets(), 0, None),
        Proposal::Limit(Side::Buy, _, _)
    ));
    p.state[0].spot = 10200.;
    for _ in 0..2 {
        assert!(matches!(p.proposal(&o, &assets(), 0, None), Proposal::Wait));
    }
    p.state[0].fast = 10000.;
    let _ = p.proposal(&o, &assets(), 0, None);
    p.state[0].fast = 10200.;
    assert!(matches!(
        p.proposal(&o, &assets(), 0, None),
        Proposal::Limit(Side::Buy, _, _)
    ));
}

#[test]
fn risk_reopens_on_its_own_clock_and_keeps_lifetime_drawdown() {
    let mut shield = build(false, 3);
    shield.risk_check(30, 2_300_000, 0);
    assert!(shield.defensive && shield.switched);
    assert_eq!(shield.stats.risk_events, 1);
    let t = shield.resume;
    shield.risk_check(t - 1, 2_350_000, 0);
    assert!(!shield.switched && shield.defensive);
    let mut o = observation(1, true);
    assert!(matches!(
        shield.proposal(&o, &assets(), 0, None),
        Proposal::Limit(Side::Sell, _, 9)
    ));
    o.account.shares[0] = 0;
    assert!(matches!(
        shield.proposal(&o, &assets(), 0, None),
        Proposal::Wait
    ));
    shield.risk_check(t, 2_300_000, 0);
    assert!(!shield.defensive);
    assert_eq!(shield.stats.defensive_ticks, 2);
    assert_eq!(shield.stats.worst_drawdown_bps, 416);
    let mut fade = build(true, 1);
    fade.risk_check(1, 2_300_000, -100_000);
    assert!(!fade.defensive);
    fade.risk_check(2, 2_300_000, 0);
    assert!(fade.defensive);
    o.account.equity = 800_000;
    assert!(matches!(
        fade.proposal(&o, &assets(), 0, None),
        Proposal::Limit(Side::Buy, _, 20)
    ));
    let mut disabled = build(false, 3);
    disabled.risk = false;
    disabled.risk_check(2, 2_300_000, 0);
    assert!(!disabled.defensive && disabled.stats.risk_events == 0);
    assert_eq!(disabled.stats.worst_drawdown_bps, 416);
}

#[test]
fn spread_working_lot_uses_actual_fees_and_can_exit_at_a_loss() {
    use bot_api::Fill;
    let mut spread = build(true, 2);
    let mut o = observation(1, true);
    let buy = Fill {
        order_id: 1,
        stock: 0,
        side: Side::Buy,
        price: 10400,
        qty: 4,
        fee: 20,
        tick: 0,
        maker: true,
    };
    let partial = Fill {
        side: Side::Sell,
        qty: 1,
        price: 10410,
        fee: 5,
        ..buy
    };
    spread.fills(&[buy, partial]);
    o.account.shares[0] = 23;
    assert!(
        matches!(spread.proposal(&o,&assets(),0,None),Proposal::Limit(Side::Sell,p,3) if p>10410)
    );
    o.tick = spread.span * 3;
    assert!(
        matches!(spread.proposal(&o,&assets(),0,None),Proposal::Limit(Side::Sell,p,3) if p<10400)
    );
}

#[test]
fn spread_provider_posts_on_one_side_and_respects_the_touch() {
    let mut p = build(true, 2);
    let mut o = observation(1, true);
    o.account.shares[0] = 10;
    assert!(
        matches!(p.proposal(&o,&assets(),0,None),Proposal::Limit(Side::Buy,price,_) if price < 9995)
    );
    o.books[0].asks[0].price = 9000;
    assert!(matches!(
        p.proposal(&o, &assets(), 0, None),
        Proposal::Limit(Side::Buy, 8999, _)
    ));
    o.account.shares[0] = 21;
    o.books[0].bids[0].price = 11000;
    assert!(matches!(
        p.proposal(&o, &assets(), 0, None),
        Proposal::Limit(Side::Sell, 11001, _)
    ));
}

#[test]
fn client_inventory_scales_as_one_basket_and_only_real_sales_retire_buybacks() {
    let mut p = build(true, 2);
    p.guard_quotes = true;
    let mut o = observation(2, true);
    o.account.equity = 410_000;
    o.account.cash = 10_000;
    p.last_update = Some(o.tick);
    p.size_inventory(&o, &assets(), 10_000);
    assert_eq!(p.neutral_inventory(20), 14);
    assert!(matches!(
        p.proposal(&o, &assets(), 0, None),
        Proposal::Limit(Side::Sell, 10010, 6)
    ));
    // A rejected or missing fill does not reduce quantity.
    assert!(matches!(
        p.proposal(&o, &assets(), 0, None),
        Proposal::Limit(Side::Sell, _, 6)
    ));
    p.working[0] = RoundTrip {
        cash: 80_000,
        qty: -8,
        since: 1,
    };
    o.account.shares[0] = 12;
    assert!(p.trim_core(&o, 0, 14).is_none());
    assert_eq!((p.working[0].qty, p.working[0].cash), (-2, 20_000));
    o.account.equity = 800_000;
    o.tick += 1;
    p.size_inventory(&o, &assets(), 10_000);
    assert_eq!(p.neutral_inventory(20), 14);
    p.last_update = Some(o.tick);
    p.size_inventory(&o, &assets(), 10_000);
    assert_eq!(p.neutral_inventory(20), 20);
}

#[test]
fn multi_day_carry_requires_persistence_and_resets_only_on_own_rights_change() {
    let mut p = build(false, 0);
    let mut x = assets();
    let mut o = observation(0, true);
    p.source = Source::Mark;
    p.horizon = 500.;
    p.scale = 10000.;
    p.stats.income_horizon = Some(5000);
    p.stats.valuation_interval = 1;
    for state in &mut p.state {
        state.sustained = 25.;
    }
    x[0].mean = 125.;
    x[1].mean = 100.;
    p.update(&o, &mut x);
    let first = p.forecast(0);
    assert!(first > 5. && first < 6.);
    for t in 1..=1000 {
        o.tick = t;
        p.update(&o, &mut x);
    }
    assert!(p.forecast(0) > 40. && p.forecast(0) < 50.);
    let other = p.state[1].sustained;
    p.rights_changed(0b10);
    assert_eq!(p.state[0].sustained, 0.);
    assert_eq!(p.state[1].sustained, other);
    p.rights_changed(0b11);
    assert_eq!(p.state[0].sustained, p.hurdle);
    assert_eq!(p.state[1].sustained, other);
}
