use super::*;
use crate::dividend_lab::styles::Family;
use crate::news_test_support::{observation, start};
use bot_api::OpenOrder;

fn make() -> Box<Holder> {
    let mut rules = start();
    rules.rules.trade_fee_bps = 2;
    rules.rules.min_fee_per_share = 1;
    let a = Assignment {
        family: Family::Mixed,
        slot: 1,
        trading_only: true,
        seed: 113,
        common_prices: false,
        risk: true,
    };
    let mut h = Holder::new(
        &rules,
        a,
        Style::Fade,
        Pressure {
            holders_pct: 100,
            release: true,
            ..Default::default()
        },
    )
    .unwrap();
    h.depth = 150;
    h.delay = 50;
    h.patience = 400;
    h.relief = 0;
    h.log = Some(Arc::new(CostLog::new(2, 500)));
    h
}

fn receipt(side: Side, qty: Qty, price: Price, fee: i64) -> Fill {
    Fill {
        order_id: 1,
        stock: 0,
        side,
        price,
        qty,
        fee,
        maker: false,
        tick: 0,
    }
}
fn watch(t: Tick, p: Price) -> Observation {
    let mut o = observation(t, true);
    o.books[0].mark = p;
    o.books[0].bids[0].price = p;
    o
}
fn sell() -> Proposal {
    Proposal::Limit(Side::Sell, 9500, 20)
}
fn buy() -> Proposal {
    Proposal::Limit(Side::Buy, 9400, 10)
}
fn mature(h: &mut Holder) {
    h.fill(&receipt(Side::Buy, 6, 9999, 6));
    assert!(matches!(
        h.decide(&watch(0, 9500), 0, false, sell()),
        Proposal::Limit(Side::Sell, _, 14)
    ));
    h.decide(&watch(50, 9750), 0, false, buy());
    assert!(h.lots[0].lock.unwrap().qualified);
}

#[test]
fn no_endowment_anchor_no_short_dip_and_no_invented_underwater_observation() {
    let mut h = make();
    assert!(matches!(
        h.decide(&watch(0, 8000), 0, false, sell()),
        Proposal::Limit(Side::Sell, _, 20)
    ));
    h.fill(&receipt(Side::Buy, 6, 9999, 6));
    h.decide(&watch(1, 9920), 0, false, sell());
    assert!(h.lots[0].lock.is_none());
    for (start, end) in [(2, 3), (5, 90)] {
        h.decide(&watch(start, 9500), 0, false, sell());
        assert!(matches!(
            h.decide(&watch(end, 10020), 0, false, buy()),
            Proposal::Limit(Side::Buy, ..)
        ));
        assert!(h.lots[0].lock.is_none());
    }
    assert_eq!(h.lots[0].qty, 6);
    assert_eq!(
        h.log.unwrap().snapshot()[0]
            .iter()
            .map(|x| x.qualified)
            .sum::<i64>(),
        0
    );
}

#[test]
fn fees_self_quotes_partial_recovery_and_a_second_purchase_do_not_change_the_old_cost() {
    let mut h = make();
    mature(&mut h);
    h.fill(&receipt(Side::Buy, 5, 9000, 5));
    let mut o = watch(51, 10002);
    o.open_orders.push(OpenOrder {
        order_id: 2,
        stock: 0,
        side: Side::Buy,
        price: 10002,
        remaining: 100,
        placed_tick: 50,
    });
    assert!(matches!(
        h.decide(&o, 0, false, buy()),
        Proposal::Limit(Side::Buy, ..)
    ));
    // A split sell may cost three cents per share at 10001..10003.
    assert!(matches!(
        h.decide(&watch(52, 10002), 0, false, buy()),
        Proposal::Limit(Side::Buy, ..)
    ));
    let exit = |n| matches!(n, Proposal::Cross{side:Side::Sell,limit:10003,qty:6,tag,rest:false} if tag==RELEASE_TAG|10000);
    assert!(exit(h.decide(&watch(53, 10003), 0, false, buy())));
    assert!(exit(h.decide(&watch(54, 10003), 0, false, buy())));
    h.fill(&receipt(Side::Sell, 2, 10003, 5));
    assert!(matches!(
        h.decide(&watch(55, 9750), 0, false, sell()),
        Proposal::Limit(Side::Sell, _, 16)
    ));
    h.fill(&receipt(Side::Sell, 3, 9750, 6));
    assert!(matches!(
        h.decide(&watch(56, 10003), 0, false, sell()),
        Proposal::Cross { qty: 4, .. }
    ));
    h.fill(&receipt(Side::Sell, 4, 10003, 9));
    assert!(h.lots[0].lock.is_none());
    assert_eq!((h.lots[0].qty, profit::cents(h.lots[0].average)), (2, 9001));
    let b = h.log.unwrap().snapshot();
    assert_eq!(
        (
            b[0][0].entered,
            b[0][10].qualified,
            b[0][10].recovered,
            b[0][10].ended
        ),
        (6, 6, 6, 6)
    );
    assert_eq!(b[0][10].qualified_basis_delta, 0);
    assert_eq!(b[0][10].recovered_age_qty, 318);
}

#[test]
fn one_stock_intervention_excludes_lots_qualifying_on_or_after_the_switch() {
    for (stock, from, expected) in [
        (0, 51, true),
        (1, 51, false),
        (0, 50, false),
        (0, 25, false),
    ] {
        let mut h = make();
        h.settings.existing_stock = Some(stock);
        h.settings.release_from = from;
        mature(&mut h); // confirmation is at t=50
        let action = h.decide(&watch(52, 10008), 0, false, buy());
        assert_eq!(matches!(action, Proposal::Cross { qty: 6, .. }), expected);
        assert_eq!(h.lots[0].lock.is_some(), expected);
    }
}

#[test]
fn resting_sell_racing_a_cancel_cannot_reduce_the_recovery_lot() {
    let mut h = make();
    mature(&mut h);
    h.fill(&receipt(Side::Buy, 4, 9100, 4));
    assert!(matches!(
        h.decide(&watch(51, 10003), 0, false, buy()),
        Proposal::Cross { qty: 6, .. }
    ));
    h.fill(&Fill {
        maker: true,
        ..receipt(Side::Sell, 3, 9700, 6)
    });
    h.fill(&receipt(Side::Sell, 2, 10003, 5));
    assert_eq!(h.lots[0].qty, 1);
    assert_eq!(h.lots[0].lock.unwrap().qty, 4);
}

#[test]
fn risk_timeout_and_pre_activation_recovery_restore_real_quantities() {
    for (t, defense) in [(399, true), (400, false), (90, false)] {
        let mut h = make();
        h.settings.release_from = 100;
        mature(&mut h);
        h.fill(&receipt(Side::Buy, 6, 8999, 6));
        assert!(matches!(
            h.decide(&watch(t, 10030), 0, defense, sell()),
            Proposal::Limit(Side::Sell, _, 20)
        ));
        assert!(h.lots[0].lock.is_none());
        assert_eq!(
            (h.lots[0].qty, profit::cents(h.lots[0].average)),
            (12, 9500)
        );
        let bar = &h.log.unwrap().snapshot()[0][t as usize / 5];
        assert_eq!(bar.interrupted, 6 * i64::from(defense));
        assert_eq!(bar.expired, 6 * i64::from(t == 400));
    }
}

#[test]
fn premium_changes_execution_only_after_activation_and_never_liquidates_free_shares() {
    let mut h = make();
    h.settings.premium_bps = 200;
    h.settings.release_from = 51;
    mature(&mut h);
    assert!(matches!(
        h.decide(&watch(51, 10150), 0, false, buy()),
        Proposal::Limit(Side::Buy, ..)
    ));
    assert!(matches!(
        h.decide(&watch(52, 10203), 0, false, buy()),
        Proposal::Cross { qty: 6, .. }
    ));
    h.fill(&receipt(Side::Sell, 1, 10203, 3));
    assert!(matches!(
        h.decide(&watch(55, 10150), 0, true, sell()),
        Proposal::Limit(Side::Sell, ..)
    ));
    assert_eq!(h.lots[0].qty, 5);
    assert_eq!(
        h.log.unwrap().snapshot()[0]
            .iter()
            .map(|b| b.ended)
            .sum::<i64>(),
        6
    );
}

#[test]
fn conservative_entry_cost_and_stress_freeze_are_distinct_from_protecting_one_lot() {
    let mut h = make();
    h.settings.freeze = true;
    h.fill(&receipt(Side::Buy, 3, 9998, 7));
    assert!(matches!(
        h.decide(&watch(0, 9500), 0, false, buy()),
        Proposal::Wait
    ));
    assert_eq!(h.lots[0].lock.unwrap().cost, 10001);
    assert!(matches!(
        h.decide(&watch(50, 9500), 0, false, sell()),
        Proposal::Wait
    ));
    let b = h.log.unwrap().snapshot();
    assert_eq!((b[0][0].deferred_buys, b[0][10].deferred_sells), (1, 1));
}
