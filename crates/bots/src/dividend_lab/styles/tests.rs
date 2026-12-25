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
