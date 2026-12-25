use super::*;
use crate::dividend_lab::styles::Family;
use crate::news_test_support::{observation, start};
use bot_api::{Ack, AckStatus, DividendBar, DividendHistory};

struct Tape(Vec<Option<DividendBar>>);
impl DividendHistory for Tape {
    fn period(&self) -> Tick {
        100
    }
    fn bar(&self, _stock: usize, day: Tick) -> Option<DividendBar> {
        self.0[day as usize]
    }
}

fn candle(close: Price) -> Option<DividendBar> {
    Some(DividendBar {
        high: close + 10,
        low: close - 10,
        close,
    })
}

fn charts(closes: &[Price]) -> Arc<Charts> {
    Charts::new(Arc::new(Tape(closes.iter().map(|&x| candle(x)).collect())))
}

fn assigned(kind: Kind, data: Arc<Charts>, trail_pct: u32) -> Box<Trader> {
    let a = Assignment {
        family: Family::Adaptive(Default::default()),
        trading_only: true,
        slot: 4,
        seed: 111,
        common_prices: false,
        risk: true,
    };
    Trader::new(
        data,
        kind,
        &start(),
        a,
        Exits {
            trail_pct,
            turtle_reset_pct: 0,
        },
    )
}

fn bot(kind: Kind, data: Arc<Charts>, slow: bool) -> Box<Trader> {
    let mut trader = assigned(kind, data, 0);
    trader.slow = slow;
    trader
}

fn obs(day: Tick, last: Price) -> Observation {
    let mut o = observation(day * 100 + 25, true);
    o.account.equity = 200_000;
    o.account.shares = vec![100; 5];
    o.account.sellable = vec![100; 5];
    o.books.resize(5, o.books[0].clone());
    quote(&mut o, 0, last);
    o
}

fn quote(o: &mut Observation, stock: usize, last: Price) {
    let b = &mut o.books[stock];
    b.last = last;
    b.mark = last;
    b.bids[0].price = last - 1;
    b.asks[0].price = last + 1;
}

fn fill(s: usize, side: Side, price: Price, qty: Qty) -> Fill {
    Fill {
        stock: s,
        side,
        qty,
        price,
        maker: false,
        tick: 5525,
        fee: qty,
        order_id: 12,
    }
}

fn order(p: Proposal, reason: Reason) -> Qty {
    match p {
        Proposal::Cross {
            qty,
            rest: false,
            tag,
            ..
        } if Reason::from_tag(tag) == Some(reason) => qty,
        _ => panic!("expected a real IOC for {reason:?}"),
    }
}

#[test]
fn public_cache_handles_gaps_without_future_or_synthetic_closes() {
    let mut v = vec![candle(1000); 20];
    v.extend([candle(1100), None, candle(1200)]);
    let market = Charts::new(Arc::new(Tape(v)));
    assert_eq!(market.through(19).stocks[0].n, 0.);
    assert_eq!(market.through(20).stocks[0].n, 20.);
    assert_eq!(market.through(21).stocks[0].n, (19. * 20. + 110.) / 20.);
    assert_eq!(market.through(20).stocks[0].high20, 1010);
    assert!(market.through(20).stocks[0].high55.is_none());
    assert_eq!(market.through(22).stocks[0].n, 0.);
    assert_eq!(market.through(23).stocks[0].n, 0.);
}

#[test]
fn later_worker_and_private_income_cannot_move_a_public_entry() {
    let signal = |kind, past: &[Price], last, future, sample| {
        let day = past.len() as Tick;
        let mut prices = past.to_vec();
        prices.extend([future; 2]);
        let data = charts(&prices);
        // Another worker has already requested two later sessions. The
        // lagging operator must receive the snapshot for its own clock.
        data.through(day + 2);
        let mut t = bot(kind, data, kind == Kind::Turtle);
        let mut o = obs(day, last);
        for book in &mut o.books {
            book.dividend = sample;
        }
        t.refresh(o.tick);
        let (stock, action) = t.decide(&o, 0, false);
        assert_eq!(stock, 0);
        order(action, Reason::Enter)
    };
    let mut cross = vec![1000; 20];
    cross.extend([1100; 2]);
    let mut band = vec![1000; 20];
    band.extend([850, 955]);
    for (kind, prices, last) in [
        (Kind::Turtle, vec![1000; 55], 1011),
        (Kind::Sma, cross, 1055),
        (Kind::Bollinger, band, 955),
    ] {
        let base = signal(kind, &prices, last, 100, 0);
        assert_eq!(base, signal(kind, &prices, last, 1_000_000, 0));
        assert_eq!(base, signal(kind, &prices, last, 100, -1_000_000));
    }
}

#[test]
fn pair_model_reads_correlated_public_returns_and_needs_real_quotes() {
    struct CoMoving;
    impl DividendHistory for CoMoving {
        fn period(&self) -> Tick {
            100
        }
        fn bar(&self, stock: usize, day: Tick) -> Option<DividendBar> {
            let trend = if day.is_multiple_of(2) { 1100 } else { 900 };
            match stock {
                0 => candle(trend + (day as i64 % 5 - 2) * 10),
                1 => candle(trend),
                _ => None,
            }
        }
    }
    let mut t = bot(Kind::Pairs, Charts::new(Arc::new(CoMoving)), false);
    let mut o = obs(21, 1036);
    quote(&mut o, 1, 1000);
    t.refresh(o.tick);
    assert_eq!(t.sheet.pairs.len(), 1);
    assert!(t.sheet.pairs[0].corr > 0.95);
    o.books[1].dividend = -100_000;
    let qty = order(t.decide(&o, 0, false).1, Reason::RotateOut);
    o.books[1].dividend = 100_000;
    assert_eq!(order(t.decide(&o, 0, false).1, Reason::RotateOut), qty);
    o.books[1].asks.clear();
    assert!(matches!(t.decide(&o, 0, false).1, Proposal::Wait));
}

#[test]
fn treatment_draw_preserves_lookback_and_risk_and_skips_reversion_styles() {
    let data = charts(&[1000; 55]);
    for kind in [Kind::Turtle, Kind::Sma, Kind::Bollinger, Kind::Pairs] {
        let base = assigned(kind, data.clone(), 0);
        let treated = assigned(kind, data.clone(), 100);
        assert_eq!((base.slow, base.risk_bps), (treated.slow, treated.risk_bps));
        if matches!(kind, Kind::Turtle | Kind::Sma) {
            assert_eq!((base.trail, treated.trail), (Some(false), Some(true)));
        } else {
            assert_eq!((base.trail, treated.trail), (None, None));
        }
    }
}

#[test]
fn turtle_waits_for_a_completed_pullback_after_the_last_trailing_sale() {
    let mut prices = vec![1000; 55];
    prices.extend([1100, 1120, 980, 1100]);
    for slow in [false, true] {
        let mut t = bot(Kind::Turtle, charts(&prices), slow);
        t.trail = Some(true);
        t.turtle_reset = Some(true);
        let mut o = obs(56, 1111);
        t.refresh(o.tick);
        t.legs[0] = Long {
            unit: 2,
            n: 20.,
            ..Default::default()
        };
        t.legs[0].fill(&fill(0, Side::Buy, 1012, 2), 100);
        t.legs[0].exit = Some(Reason::Trail);
        t.legs[0].fill(&fill(0, Side::Sell, 1080, 1), 100);
        assert_eq!(order(t.decide(&o, 0, false).1, Reason::Trail), 1);
        let mut last = fill(0, Side::Sell, 1110, 1);
        last.tick = o.tick;
        t.legs[0].fill(&last, 100);
        // Day 57 has a fresh high, but the day-57 correction is not yet known.
        o = obs(57, 1131);
        t.refresh(o.tick);
        assert!(matches!(t.decide(&o, 0, false).1, Proposal::Wait));
        let sold = t.legs[0];
        t.legs[0].trailed = false;
        order(t.decide(&o, 0, false).1, Reason::Enter);
        t.legs[0] = sold;
        // The operator misses day 58. The intervening public close counts.
        o = obs(59, 1131);
        t.refresh(o.tick);
        assert_eq!(t.sheet.stocks[0].reset_day, [Some(57); 2]);
        order(t.decide(&o, 0, false).1, Reason::Enter);
    }
}

#[test]
fn trailing_exit_uses_net_live_bid_and_latches_until_final_fill() {
    for kind in [Kind::Sma, Kind::Turtle] {
        let mut t = bot(kind, charts(&[1000; 55]), true);
        assert_eq!(t.trail, Some(false));
        t.trail = Some(true);
        t.costs = Costs { minimum: 1, bps: 0 };
        let mut o = obs(55, 1017);
        t.refresh(o.tick);
        // Hold a unit purchased at 1000 plus one cent per share. Skip other
        // exit rules in the crossover fixture (constant average spread).
        t.sheet = Arc::default();
        t.legs[0] = Long {
            unit: 4,
            n: 20.,
            ..Default::default()
        };
        t.legs[0].fill(&fill(0, Side::Buy, 1000, 4), 100);
        let room_before = t.risk_limit(0, 1031, 200_000);
        for (price, floor) in [
            (1017, None),
            (1018, Some(1001.)),
            (1030, Some(1013.)),
            (1020, Some(1013.)),
        ] {
            quote(&mut o, 0, price);
            assert!(matches!(t.decide(&o, 1, true).1, Proposal::Wait));
            assert_eq!(t.legs[0].net_floor, floor);
        }
        assert_eq!(t.risk_limit(0, 1031, 200_000), room_before);
        quote(&mut o, 0, 1015);
        t.trail = Some(false);
        assert!(matches!(t.decide(&o, 1, true).1, Proposal::Wait));
        t.trail = Some(true);
        assert_eq!(order(t.decide(&o, 1, true).1, Reason::Trail), 4);
        t.legs[0].fill(&fill(0, Side::Sell, 1014, 1), 100);
        quote(&mut o, 0, 1040);
        assert_eq!(order(t.decide(&o, 1, true).1, Reason::Trail), 3);
        t.legs[0].fill(&fill(0, Side::Sell, 1039, 3), 100);
        assert_eq!(t.legs[0].net_floor, None);
        assert_eq!(t.legs[0].blocked, Some(55));
    }
}

#[test]
fn turtle_waits_for_strict_high_then_pyramids_from_filled_prices() {
    let mut t = bot(Kind::Turtle, charts(&[1000; 55]), true);
    let mut o = obs(54, 1011);
    t.refresh(o.tick);
    assert!(matches!(t.decide(&o, 0, false).1, Proposal::Wait));
    o.tick += 100;
    assert!(t.refresh(o.tick));
    assert!(!t.refresh(o.tick + 1));
    quote(&mut o, 0, 1010);
    assert!(matches!(t.decide(&o, 0, false).1, Proposal::Wait));
    quote(&mut o, 0, 1011);
    let q = order(t.decide(&o, 0, false).1, Reason::Enter);
    assert_eq!(t.legs[0].units(), 0);
    assert_eq!(order(t.decide(&o, 0, false).1, Reason::Enter), q);
    o.fills = vec![fill(0, Side::Buy, 1012, 2)];
    o.acks = vec![Ack {
        cid: CLASSIC_TAG | Reason::Enter as u64,
        order_id: 12,
        status: AckStatus::PartialCancelled,
        remaining: q - 2,
    }];
    t.receive(&o);
    assert_eq!(t.legs[0].full, 0);
    assert_eq!(order(t.decide(&o, 0, false).1, Reason::Enter), q - 2);
    t.legs[0].fill(&fill(0, Side::Buy, 1014, q - 2), 100);
    assert_eq!(t.legs[0].full, 1);
    quote(&mut o, 0, 1023);
    assert!(matches!(t.decide(&o, 0, false).1, Proposal::Wait));
    for i in 0..3 {
        let price = 1024 + 11 * i;
        quote(&mut o, 0, price);
        assert_eq!(order(t.decide(&o, 0, false).1, Reason::Add), q);
        t.legs[0].fill(&fill(0, Side::Buy, price + 1, q), 100);
    }
    quote(&mut o, 0, 1100);
    assert!(matches!(t.decide(&o, 0, false).1, Proposal::Wait));
    assert_eq!(t.legs[0].units(), 4);
    assert_eq!(t.legs[0].stop, 1007.);
    quote(&mut o, 0, 1007);
    o.books[0].bids.clear();
    assert!(matches!(t.decide(&o, 2, false).1, Proposal::Wait));
    assert_eq!(t.legs[0].held, 4 * q);
    let mut rebound = obs(55, 1050);
    assert_eq!(order(t.decide(&rebound, 3, false).1, Reason::Stop), 4 * q);
    t.legs[0].fill(&fill(0, Side::Sell, 1049, 2), 100);
    assert_eq!(
        order(t.decide(&rebound, 3, false).1, Reason::Stop),
        4 * q - 2
    );
    t.legs[0].fill(&fill(0, Side::Sell, 1049, 4 * q - 2), 100);
    rebound.books[0].dividend = 1_000_000;
    assert!(matches!(t.decide(&rebound, 0, false).1, Proposal::Wait));
}

#[test]
fn slow_channel_exit_and_size_depend_on_history_and_risk_not_private_samples() {
    let mut t = bot(Kind::Turtle, charts(&[1000; 55]), true);
    let mut o = obs(55, 1011);
    t.refresh(o.tick);
    let normal = order(t.decide(&o, 0, false).1, Reason::Enter);
    o.books[0].dividend = -999_999;
    assert_eq!(order(t.decide(&o, 0, false).1, Reason::Enter), normal);
    t.sheet = Arc::new(Sheet {
        stocks: [Study {
            n: 400.,
            high55: Some(1010),
            low20: 990,
            ..Default::default()
        }; 5],
        pairs: Vec::new(),
    });
    let small = order(t.decide(&o, 0, false).1, Reason::Enter);
    assert!(normal > small);
    t.legs[0].fill(&fill(0, Side::Buy, 1012, small), 100);
    quote(&mut o, 0, 989);
    assert_eq!(order(t.decide(&o, 0, true).1, Reason::Exit), small);
}

#[test]
fn sma_needs_a_cross_and_bollinger_needs_reentry_not_a_falling_close() {
    let mut prices = vec![1000; 20];
    prices.extend([1100, 1100, 1100, 1100]);
    let mut t = bot(Kind::Sma, charts(&prices), false);
    let mut o = obs(21, 1100);
    t.refresh(o.tick);
    // The crossover is genuine, but a large gap leaves no acceptable entry.
    assert!(matches!(t.decide(&o, 0, false).1, Proposal::Wait));
    o.tick += 100;
    t.refresh(o.tick);
    quote(&mut o, 0, 1055);
    order(t.decide(&o, 0, false).1, Reason::Enter);
    t.legs[0].blocked = Some(21);
    assert!(matches!(t.decide(&o, 0, false).1, Proposal::Wait));
    t.legs[0].blocked = None;
    o.tick += 200;
    t.refresh(o.tick);
    quote(&mut o, 0, 1085);
    assert!(matches!(t.decide(&o, 0, false).1, Proposal::Wait));
    let mut prices = vec![1000; 20];
    prices.extend([850, 955]);
    let mut b = bot(Kind::Bollinger, charts(&prices), false);
    let mut o = obs(21, 850);
    b.refresh(o.tick);
    assert!(matches!(b.decide(&o, 0, false).1, Proposal::Wait));
    o.tick += 100;
    quote(&mut o, 0, 955);
    b.refresh(o.tick);
    assert!(matches!(b.decide(&o, 0, true).1, Proposal::Wait));
    let qty = order(b.decide(&o, 0, false).1, Reason::Enter);
    b.legs[0].fill(&fill(0, Side::Buy, 956, qty), 100);
    quote(&mut o, 0, 1000);
    assert_eq!(order(b.decide(&o, 0, false).1, Reason::Exit), qty);
}

#[test]
fn whole_position_risk_includes_partial_fills_other_stocks_and_fees() {
    let mut t = bot(Kind::Turtle, charts(&[1000; 55]), true);
    let mut leg = Long {
        n: 50.,
        unit: 100,
        ..Default::default()
    };
    leg.fill(&fill(0, Side::Buy, 1000, 15), 100);
    t.legs[0] = leg;
    // 2,000 cents at risk, 15 shares already exposing 102 cents each.
    assert_eq!(t.risk_limit(0, 1000, 100_000), 4);
    t.legs[1] = leg;
    t.legs[2] = leg;
    t.legs[3] = leg;
    assert_eq!(t.risk_limit(0, 1000, 100_000), 0);
    t.legs[3].fill(&fill(3, Side::Sell, 995, 15), 100);
    assert_eq!(t.risk_limit(0, 1000, 100_000), 4);
    assert_eq!(t.risk_limit(0, 1000, 50_000), 0);
}

#[test]
fn pairs_are_sell_first_net_of_fees_and_reverse_only_real_quantities() {
    let mut t = bot(Kind::Pairs, charts(&[1000; 21]), false);
    let mut o = obs(21, 1100);
    quote(&mut o, 1, 1000);
    t.refresh(o.tick);
    assert!(t.sheet.pairs.is_empty());
    t.sheet = Arc::new(Sheet {
        pairs: vec![charts::Pair {
            a: 0,
            b: 1,
            center: 0.,
            sigma: 0.04,
            corr: 0.8,
        }],
        ..Default::default()
    });
    o.account.sellable[0] = 0;
    assert!(matches!(t.decide(&o, 0, false).1, Proposal::Wait));
    o.account.sellable[0] = 100;
    order(t.decide(&o, 0, false).1, Reason::RotateOut);
    order(t.decide(&o, 0, false).1, Reason::RotateOut);
    t.rotation.fill(&fill(0, Side::Sell, 1099, 4), true);
    let (s, p) = t.decide(&o, 0, false);
    assert_eq!(s, 1);
    assert_eq!(order(p, Reason::RotateIn), 4);
    t.rotation.fill(&fill(1, Side::Buy, 1001, 3), true);
    quote(&mut o, 0, 1000);
    assert_eq!(order(t.decide(&o, 0, false).1, Reason::ReverseOut), 3);
    t.rotation.fill(&fill(1, Side::Sell, 999, 3), true);
    assert_eq!(order(t.decide(&o, 0, false).1, Reason::ReverseIn), 4);
    t.rotation.fill(&fill(0, Side::Buy, 1001, 4), true);
    quote(&mut o, 0, 1100);
    assert!(matches!(t.decide(&o, 0, false).1, Proposal::Wait));
}
