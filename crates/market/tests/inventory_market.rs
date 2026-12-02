use bot_api::{Action, Bot, Observation, Side};
use market::config::Config;
use market::report::run_match;
use std::path::Path;

fn config() -> Config {
    Config::load(Path::new(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../../scenarios/inventory-v1.toml"
    )))
    .unwrap()
}

#[test]
fn endowments_and_fee_bound_are_checked() {
    let mut cfg = config();
    cfg.bots[4].shares_each = 1;
    assert!(cfg.validate().is_err());
    cfg.bots[4].shares_each = 0;
    cfg.bots[0].shares_each -= 1;
    assert!(cfg.validate().is_err());
    cfg.bots[0].shares_each += 1;
    cfg.fees.min_fee_per_share = 1;
    assert!(cfg.validate().is_err());
}

#[test]
fn percentage_fee_bounds_the_fixed_amount_at_the_lowest_admissible_quote() {
    let mut cfg = config();
    cfg.fees.trade_fee_bps = 2;
    cfg.fees.min_fee_per_share = 0;
    for s in &mut cfg.stocks {
        s.initial_price = 10_000;
    }
    cfg.inventory_market.as_mut().unwrap().min_quote_cents = 5_001;
    assert!(cfg.validate().is_ok());
    let rules = cfg.rules(&[100; 10]);
    assert_eq!(rules.fill_fee(5_001, 1), 2);
    assert_eq!(rules.fill_fee(10_000, 100), 200);
    // Maximum accrued this tick is 0.44 cent per share.
    cfg.inventory_market.as_mut().unwrap().min_quote_cents = 2_201;
    assert!(cfg.validate().is_ok());
    cfg.inventory_market.as_mut().unwrap().min_quote_cents = 2_200;
    assert!(cfg.validate().is_err());
}

#[test]
fn minimum_quote_applies_to_resting_orders_and_market_fills_pay_two_basis_points() {
    let mut cfg = config();
    cfg.ticks = 3;
    cfg.bots.truncate(5);
    cfg.bots[4].count = 1;
    cfg.schedule.threads = 1;
    cfg.fees.trade_fee_bps = 2;
    cfg.fees.min_fee_per_share = 0;
    for stock in &mut cfg.stocks {
        stock.initial_price = 10_000;
    }
    cfg.inventory_market.as_mut().unwrap().min_quote_cents = 5_001;
    struct Probe(String);
    impl Bot for Probe {
        fn on_tick(&mut self, obs: &Observation) -> Vec<Action> {
            match (self.0.as_str(), obs.tick) {
                ("Atlas", 0) => vec![
                    Action::limit(0, Side::Sell, 5_000, 3),
                    Action::limit(0, Side::Sell, 5_001, 3),
                ],
                ("income_holder#0", 1) => vec![Action::market(0, Side::Buy, 3)],
                _ => vec![],
            }
        }
    }
    let r = run_match(
        &cfg,
        24101,
        &|_, s| {
            assert_eq!(
                s.rules.holder_contract.as_ref().unwrap().min_quote_cents,
                5_001
            );
            Some(Box::new(Probe(s.owner.clone())))
        },
        None,
    )
    .unwrap();
    assert_eq!(r.trades, 1);
    assert_eq!(r.accounts[0].stats.rejects, 1);
    for i in [0, 4] {
        assert_eq!(r.accounts[i].stats.trade_fees, 4);
        assert_eq!(r.accounts[i].stats.volume_notional, 15_003);
    }
}

#[test]
fn signed_accrual_survives_sale_and_rate_changes_and_tail_matches_stepping() {
    let cfg = config();
    let contract = cfg.inventory_market.as_ref().unwrap();
    let mut holder = contract.holder(&cfg, 91, 0, "Atlas");
    holder.epochs = vec![vec![-18; 10], vec![44; 10]];
    holder.reset_ticks = 10;
    let mut paid = 0;
    for t in 1..10 {
        let q = if t < 6 { 1 } else { 0 };
        paid += holder.pay(0, t, q, 100);
    }
    assert_eq!(paid, 0); // -90/100 cent earned before sale
    paid += holder.pay(0, 10, 5, 100);
    assert_eq!(paid, 1); // -90 + 220 = 130 units
    let shares = [1, 0, 0, 0, 0, 0, 0, 0, 0, 0];
    let tail = holder.tail(&shares, 8, 100).unwrap();
    assert_eq!(tail, (30 + 8 * 44) / 100);
    assert_eq!(tail, (0..8).map(|_| holder.pay(0, 10, 1, 100)).sum::<i64>());
}

struct Scripted {
    owner: String,
    first_rates: Vec<i64>,
}

impl Bot for Scripted {
    fn on_tick(&mut self, obs: &Observation) -> Vec<Action> {
        if obs.tick == 0 {
            assert_eq!(
                obs.books.iter().map(|b| b.dividend).collect::<Vec<_>>(),
                self.first_rates
            );
        }
        match (self.owner.as_str(), obs.tick) {
            ("Atlas", 0) => vec![Action::limit(0, Side::Sell, 100, 3)],
            ("income_holder#0", 1) => vec![Action::market(0, Side::Buy, 3)],
            _ => vec![],
        }
    }
}

#[test]
fn transfer_cash_ranks_tail_and_treasury_reconcile_through_normal_entry_point() {
    let mut cfg = config();
    cfg.ticks = 15;
    cfg.schedule.threads = 1;
    cfg.schedule.check_interval = 3;
    cfg.bots.truncate(5);
    cfg.bots[4].count = 1;
    let market = cfg.inventory_market.as_mut().unwrap();
    market.dealer_rates = (-18, -18);
    market.retail_rates = (44, 44);
    market.reset_ticks = 4;
    let factory = |_: &str, s: &bot_api::Start| -> Option<Box<dyn Bot>> {
        let dealer = s.owner != "income_holder#0";
        assert_eq!(
            s.rules.objective,
            if dealer {
                "dealer_close_cash"
            } else {
                "retail_tail_cash"
            }
        );
        assert_eq!(s.rules.holder_contract.as_ref().unwrap().reset_ticks, 4);
        Some(Box::new(Scripted {
            owner: s.owner.clone(),
            first_rates: s
                .rules
                .stocks
                .iter()
                .map(|st| st.initial_dividend)
                .collect(),
        }))
    };
    let r = run_match(&cfg, 42, &factory, None).unwrap();
    let retail = &r.accounts[4];
    let atlas = &r.accounts[0];
    assert!(r.by_strategy.contains_key("dealer/inventory_dealer"));
    assert!(r.by_strategy.contains_key("retail/income_holder"));
    assert_eq!((r.trades, atlas.shares[0], retail.shares[0]), (1, 247, 3));
    assert_eq!(atlas.stats.trade_fees, 6);
    assert_eq!(retail.stats.trade_fees, 6);
    assert_eq!(retail.stats.dividends, 13 * 3 * 44 / 100);
    assert_eq!(
        retail.equity,
        retail.initial_cash - 306 + (13 + 1600) * 3 * 44 / 100
    );
    assert!(atlas.terminal_value < 0);
    assert_eq!((atlas.equity, atlas.rank), (atlas.cash, 1));
    assert!(r
        .accounts
        .iter()
        .all(|a| a.stats.bot_errors == 0 && a.disabled.is_empty()));
    let initial: i64 = r.accounts.iter().map(|a| a.initial_cash).sum();
    assert_eq!(
        initial,
        r.treasury + r.accounts.iter().map(|a| a.cash).sum::<i64>()
    );
    assert_eq!(
        initial,
        r.treasury_after_tail.unwrap()
            + r.accounts
                .iter()
                .map(|a| a.holder.as_ref().unwrap().cash_after_tail)
                .sum::<i64>()
    );
}

#[test]
fn same_slot_keeps_private_rates_in_the_sale_control() {
    let cfg = config();
    let market = cfg.inventory_market.as_ref().unwrap();
    let a = market.holder(&cfg, 31, 0, "Atlas");
    let mut control = cfg.clone();
    control.bots[0].bot = "inventory_seller".into();
    assert_eq!(a.epochs, market.holder(&control, 31, 0, "Atlas").epochs);
    assert_ne!(a.epochs[0], a.epochs[1]);
    assert_ne!(a.epochs, market.holder(&cfg, 31, 1, "Birch").epochs);
}
