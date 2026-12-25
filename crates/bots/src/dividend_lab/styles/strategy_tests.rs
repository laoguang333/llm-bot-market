use super::*;
use crate::dividend_lab::activity::Budget;
use crate::news_test_support::{observation, start};
use bot_api::{Fill, Level, Money, OpenOrder};

fn profile(slot: usize) -> Profile {
    quote_profile(slot, true)
}

fn quote_profile(slot: usize, two_sided: bool) -> Profile {
    let mut s = start();
    s.rules.dividend_scale = 1000;
    s.rules.trade_fee_bps = 2;
    s.rules.min_fee_per_share = 1;
    let mut p = Profile::new(
        &s,
        Assignment {
            family: Family::Adaptive(Adaptive {
                two_sided,
                ..Adaptive::default()
            }),
            trading_only: true,
            slot,
            seed: 121,
            common_prices: false,
            risk: true,
        },
    );
    p.state[0].bias = 1;
    p
}

fn trade(side: Side, price: Price, qty: Qty, fee: Money) -> Fill {
    Fill {
        order_id: 1,
        stock: 0,
        side,
        price,
        qty,
        fee,
        tick: 0,
        maker: false,
    }
}

#[test]
fn profits_count_only_rebought_surplus_and_both_fees() {
    let mut p = profile(0);
    p.profit_threshold = 100;
    let mut o = observation(0, true);
    o.books[0].bids[0].price = 2000;
    assert!(p.take_profit(&o, 0, 32).is_none());
    // Selling then replacing the endowment is not a free long.
    p.fills(&[
        trade(Side::Sell, 1100, 4, 4),
        trade(Side::Buy, 999, 6, 6),
        trade(Side::Buy, 1199, 2, 2),
    ]);
    o.account.shares[0] = 24;
    // Entry 1100 net. A bid of 1111 covers 1% before the selling fee only.
    o.books[0].bids[0].price = 1111;
    assert!(p.take_profit(&o, 0, 32).is_none());
    o.books[0].bids[0].price = 1112;
    assert!(matches!(
        p.take_profit(&o, 0, 32),
        Some(Proposal::TakeProfit {
            quantity: 2,
            unit_cost: 1100,
            bid: 1112
        })
    ));
    // No phantom sales or renewed halving on partial fills.
    assert!(matches!(
        p.take_profit(&o, 0, 32),
        Some(Proposal::TakeProfit { quantity: 2, .. })
    ));
    for left in [1, 0] {
        o.account.shares[0] -= 1;
        p.fills(&[trade(Side::Sell, 1112, 1, 1)]);
        if left == 1 {
            assert!(matches!(
                p.take_profit(&o, 0, 32),
                Some(Proposal::TakeProfit { quantity: 1, .. })
            ));
        } else {
            assert!(matches!(p.take_profit(&o, 0, 32), Some(Proposal::Wait)));
        }
    }
    o.books[0].bids[0].price = 1123;
    assert!(matches!(
        p.take_profit(&o, 0, 32),
        Some(Proposal::TakeProfit { quantity: 2, .. })
    ));
    o.books[0].bids.clear();
    assert!(matches!(p.take_profit(&o, 0, 32), Some(Proposal::Wait)));
    assert!(p.take_profit(&o, 0, 20).is_none()); // ordinary sell still allowed
    p.state[0].bias = 0;
    assert!(p.take_profit(&o, 0, 20).is_none());
    p.state[0].bias = 1;
    assert!(p.take_profit(&o, 0, 32).is_none());
}

#[test]
fn partial_reentry_uses_only_the_new_excess_and_does_not_retry_below_cost() {
    let mut p = profile(0);
    p.profit_threshold = 100;
    let mut o = observation(0, true);
    // No exit on an unrelated book, even if the other book has a profit.
    p.fills(&[trade(Side::Buy, 999, 3, 3)]);
    o.account.shares[0] = 23;
    o.books[0].bids[0].price = 1011;
    p.state[1].bias = 1;
    assert!(p.take_profit(&o, 1, 30).is_none());
    assert!(matches!(
        p.take_profit(&o, 0, 30),
        Some(Proposal::TakeProfit {
            quantity: 2,
            unit_cost: 1000,
            ..
        })
    ));
    p.fills(&[trade(Side::Sell, 1011, 1, 1)]);
    o.account.shares[0] = 22;
    o.books[0].bids[0].price = 980;
    assert!(matches!(p.take_profit(&o, 0, 30), Some(Proposal::Wait)));
    // An ordinary exit can sell the remainder. Start the next signal with
    // neither the previous cost nor its earlier stop on re-buying.
    p.fills(&[trade(Side::Sell, 980, 4, 4)]);
    o.account.shares[0] = 18;
    p.state[0].bias = 0;
    assert!(p.take_profit(&o, 0, 18).is_none());
    p.fills(&[trade(Side::Buy, 799, 3, 3)]);
    o.account.shares[0] = 21;
    p.state[0].bias = 1;
    assert!(matches!(
        p.take_profit(&o, 0, 30),
        Some(Proposal::TakeProfit {
            quantity: 1,
            unit_cost: 800,
            ..
        })
    ));
}

#[test]
fn no_fill_against_self_and_no_tag_before_activation_or_during_defense() {
    let mut p = profile(0);
    p.adaptive.as_mut().unwrap().take_profit_from = 10;
    let mut o = observation(9, true);
    o.account.shares[0] = 25;
    p.fills(&[trade(Side::Buy, 9000, 5, 11)]);
    assert!(p.take_profit(&o, 0, 30).is_none());
    o.tick = 10;
    o.open_orders = vec![OpenOrder {
        order_id: 1,
        stock: 0,
        side: Side::Buy,
        price: 9990,
        remaining: 100,
        placed_tick: 0,
    }];
    assert!(p.take_profit(&o, 0, 30).is_none());
    o.books[0].bids.push(Level {
        price: 9900,
        qty: 1,
    });
    assert!(matches!(
        p.take_profit(&o, 0, 30),
        Some(Proposal::TakeProfit {
            bid: 9900,
            quantity: 5,
            unit_cost: 9003
        })
    ));
    p.defensive = true;
    assert!(p.take_profit(&o, 0, 20).is_none());
}

#[test]
fn a_patient_order_can_wait_then_cross_without_exposing_its_entire_limit_in_a_gap() {
    let p = profile(1);
    for side in [Side::Buy, Side::Sell] {
        let buy = side == Side::Buy;
        let mut o = observation(0, true);
        let budget = Budget { start: 0, left: 8 };
        let proposal = || Proposal::Limit(side, if buy { 10010 } else { 9990 }, 6);
        let plan = Intent {
            window: 0,
            started: 0,
            until: 5,
            stock: 0,
            side,
            previous: 20,
            target: if buy { 26 } else { 14 },
            waited: true,
        };
        let price = |x| match x {
            Proposal::Limit(_, price, 6) => price,
            _ => unreachable!(),
        };
        let good = || Proposal::Limit(side, if buy { 11000 } else { 9000 }, 6);
        assert_eq!(
            price(p.stage(&o, 0, budget, None, good())),
            if buy { 10010 } else { 9990 }
        );
        assert_eq!(
            price(p.stage(&o, 0, budget, None, proposal())),
            if buy { 9991 } else { 10009 }
        );
        o.tick = 4;
        assert_eq!(
            price(p.stage(&o, 0, budget, Some(plan), proposal())),
            if buy { 10010 } else { 9990 }
        );
        o.books[0].bids.clear();
        o.books[0].asks.clear();
        let gap = || Proposal::Limit(side, if buy { 10175 } else { 9825 }, 6);
        assert_eq!(
            price(p.stage(&o, 0, budget, None, gap())),
            if buy { 10001 } else { 9999 }
        );
        assert_eq!(
            price(p.stage(&o, 0, budget, Some(plan), gap())),
            if buy { 10005 } else { 9995 }
        );
        let strict = || Proposal::Limit(side, if buy { 9980 } else { 10020 }, 6);
        assert_eq!(
            price(p.stage(&o, 0, budget, None, strict())),
            price(strict())
        );
    }
}

#[test]
fn two_sided_quotes_respect_the_live_touch_inventory_and_defense() {
    let mut p = profile(2);
    let mut o = observation(1, true);
    o.books[0].bids[0].price = 9999;
    o.books[0].asks[0].price = 10001;
    let Proposal::Both { bid, ask, band } = p.maker(&o, 0, 20, 0.) else {
        panic!()
    };
    assert!(bid < 10001 && ask > 9999 && ask - bid > 4);
    assert_eq!(band, 10);
    o.account.shares[0] = 30;
    let Proposal::Both { bid: lower, .. } = p.maker(&o, 0, 20, 0.) else {
        panic!()
    };
    assert!(lower < bid);
    p.defensive = true;
    assert!(matches!(
        p.maker(&o, 0, 20, 0.),
        Proposal::Both { band: 0, .. }
    ));
}

#[test]
fn reserve_quote_covers_only_the_side_that_increases_inventory_distance() {
    let mut p = profile(2);
    p.guard_quotes = true;
    let mut o = observation(3, true);
    let assets = [Belief {
        initial: 20,
        opening: 10000,
        anchor: 10000.,
        mean: 25.,
    }; 2];
    for b in &mut o.books {
        b.mark = 10000;
        b.bids[0].price = 9999;
        b.asks[0].price = 10001;
    }
    o.account.equity = 400000;
    // An ordinary maker has no extra premium.
    assert_eq!(p.reserve_spread(&o, &assets), 0.);
    p.maker_opening = Some(800000);
    assert_eq!(p.reserve_spread(&o, &assets), 0.0025);
    o.account.equity = 600000;
    assert_eq!(p.reserve_spread(&o, &assets), 0.00125);
    // A price rise on the neutral shares alone does not deplete the buffer.
    o.books[1].mark += 2000;
    o.account.equity += 40000;
    assert_eq!(p.reserve_spread(&o, &assets), 0.00125);
    o.account.equity = 840000;
    assert_eq!(p.reserve_spread(&o, &assets), 0.);
    for q in [17, 20, 23] {
        o.account.shares[0] = q;
        let Proposal::Both { bid, ask, band } = p.maker(&o, 0, 20, 0.) else {
            panic!()
        };
        let Proposal::Both {
            bid: lo,
            ask: hi,
            band: after,
        } = p.maker(&o, 0, 20, 0.0025)
        else {
            panic!()
        };
        assert_eq!(after, band);
        assert_eq!(bid - lo, if q >= 20 { 25 } else { 0 });
        assert_eq!(hi - ask, if q <= 20 { 25 } else { 0 });
    }
}

#[test]
fn adverse_selection_learning_is_scoped_to_the_requested_desks() {
    use crate::dividend_lab::five::{Behavior, LearnQuotes::*};
    for mode in [Off, Maker, Spread, Both, Horizon] {
        for two_sided in [true, false] {
            for slot in [0, 2] {
                let assignment = Assignment {
                    family: Family::Adaptive(Adaptive {
                        two_sided,
                        ..Adaptive::default()
                    }),
                    trading_only: true,
                    slot,
                    seed: 121,
                    common_prices: false,
                    risk: true,
                };
                let mut p = Profile::new(&start(), assignment);
                p.five(
                    &start(),
                    assignment,
                    Behavior {
                        revised: false,
                        charts: None,
                        classic_exits: Default::default(),
                        aware: true,
                        guard_quotes: true,
                        pace_sales: false,
                        maker_reserve: true,
                        maker_budget: false,
                        cash_rebid: true,
                        learn_quotes: mode,
                        confirm_pct: 55,
                        short_trend_pct: 70,
                        income_ticks: 0,
                    },
                );
                assert_eq!(p.maker_opening.is_some(), slot == 2 && two_sided);
                assert_eq!(
                    p.feedback.is_some(),
                    slot == 2
                        && (mode == Both
                            || (mode == Horizon && two_sided)
                            || mode == if two_sided { Maker } else { Spread })
                );
            }
        }
    }
}

#[test]
fn live_makers_narrow_risk_and_spread_desks_keep_their_resting_unwind() {
    let mut p = quote_profile(2, false);
    p.guard_quotes = true;
    let mut o = observation(8, true);
    o.open_orders.push(OpenOrder {
        order_id: 18,
        stock: 0,
        side: Side::Buy,
        price: 10000,
        remaining: 4,
        placed_tick: 5,
    });
    let mut actions = vec![];
    p.withdraw(&o, 1, &mut actions, 2);
    assert!(actions.is_empty());
    assert_eq!(p.quote_band(35), 7);
    p.revised = true;
    assert_eq!(p.quote_band(35), 5);
    p.withdraw(&o, 1, &mut actions, 2);
    assert!(matches!(
        &actions[..],
        [bot_api::Action::Cancel { order_id: 18 }]
    ));
    actions.clear();
    p.working[0].qty = -4;
    p.withdraw(&o, 1, &mut actions, 2);
    assert!(actions.is_empty());
}

#[test]
fn widening_does_not_prevent_an_inventory_reduction() {
    let mut p = profile(2);
    p.guard_quotes = true;
    let mut o = observation(8, true);
    o.books[0].bids[0].price = 9999;
    o.books[0].asks[0].price = 10001;
    let mut history = feedback::Feedback::new(2, false);
    for (side, price) in [(Side::Buy, 10020), (Side::Sell, 9980)] {
        let mut f = trade(side, price, 6, 6);
        f.maker = true;
        history.fills(&[f; 48]);
    }
    history.update(&o);
    let prices = |p: &Profile, o: &Observation| {
        let Proposal::Both { bid, ask, .. } = p.maker(o, 0, 20, 0.) else {
            panic!()
        };
        (bid, ask)
    };
    for (q, db, da) in [(19, 0, 3), (20, -3, 3), (21, -3, 0)] {
        o.account.shares[0] = q;
        let (bid, ask) = prices(&p, &o);
        p.feedback = Some(Box::new(history));
        assert_eq!(prices(&p, &o), (bid + db, ask + da));
        history = *p.feedback.take().unwrap();
    }
}

#[test]
fn a_paced_defensive_sale_uses_only_current_depth_and_respects_reservation() {
    let mut p = profile(0);
    let mut o = observation(12, true);
    let lot = p.lot;
    let price = 9950;
    let offer = || Proposal::Limit(Side::Sell, price, lot);
    o.books[0].bids = vec![Level {
        price: 9999,
        qty: 1,
    }];
    o.books[0].asks = vec![Level {
        price: 10005,
        qty: lot * 6,
    }];
    p.defensive = true;
    assert!(matches!(
        p.pace_sale(&o, 0, offer()),
        Proposal::Limit(_, 9950, _)
    ));
    p.stats.paced_sells = Some(0);
    p.defensive = false;
    assert!(matches!(
        p.pace_sale(&o, 0, offer()),
        Proposal::Limit(_, 9950, _)
    ));
    p.defensive = true;
    assert!(matches!(p.pace_sale(&o, 0, offer()), Proposal::Wait));
    o.books[0].bids[0].qty = 2 * lot;
    assert!(
        matches!(p.pace_sale(&o,0,offer()), Proposal::Limit(Side::Sell,10005,q) if q==(2*lot/6).max(1))
    );
    assert!(matches!(
        p.pace_sale(&o, 0, Proposal::Limit(Side::Sell, 10111, lot)),
        Proposal::Limit(_, 10111, _)
    ));
    assert!(matches!(
        p.pace_sale(&o, 0, Proposal::Limit(Side::Buy, 9950, lot)),
        Proposal::Limit(Side::Buy, 9950, _)
    ));
    o.books[0].bids[0].qty = 40 * lot;
    assert!(matches!(p.pace_sale(&o,0,offer()), Proposal::Limit(_,9950,q) if q==lot));
    assert_eq!(p.stats.paced_sells, Some(3));
}

#[test]
fn opening_reprices_an_empty_book_without_violating_a_limit_or_sharing_income() {
    let mut p = profile(1);
    let mut o = observation(1200, true);
    o.books[0].bids.clear();
    o.books[0].asks.clear();
    let budget = Budget {
        start: o.tick,
        left: 6,
    };
    let price = |owner: &Profile, side, bound| match owner.stage(
        &o,
        0,
        budget,
        None,
        Proposal::Limit(side, bound, 4),
    ) {
        Proposal::Limit(_, p, 4) => p,
        _ => unreachable!(),
    };
    assert_eq!(price(&p, Side::Buy, 10200), 10001);
    p.set_opening(true);
    p.state[0].income = 10_000.;
    assert_eq!(price(&p, Side::Buy, 10200), 10100);
    assert_eq!(price(&p, Side::Sell, 9800), 9900);
    assert_eq!(price(&p, Side::Buy, 9950), 9950);
    assert_eq!(price(&p, Side::Sell, 10050), 10050);
    p.set_opening(false);
    assert_eq!(price(&p, Side::Sell, 9800), 9999);
    p.stats.trading_only = false;
    p.state[0].income = 0.;
    p.set_opening(true);
    p.state[0].income = 200.;
    assert!(price(&p, Side::Buy, 10200) > 10100);
    p.set_opening(true);
    p.state[0].income = -200.;
    assert!(price(&p, Side::Sell, 9800) < 9900);
    p.set_opening(false);
    assert_eq!(p.revision(0), 0.);
}
