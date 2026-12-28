use bot_api::*;
use std::collections::BTreeMap;

pub fn start() -> Start {
    Start {
        account: "test".into(),
        owner: "test".into(),
        account_index: 0,
        n_accounts: 2,
        seed: 1,
        params: BTreeMap::new(),
        cash: 2_000_000,
        shares: vec![20; 2],
        rules: Rules {
            stocks: vec![
                StockInfo {
                    name: "S".into(),
                    sector: 0,
                    shares_outstanding: 1000,
                    initial_dividend: 100,
                    initial_price: 10000,
                };
                2
            ],
            sectors: vec!["sector".into()],
            combos: vec![],
            ticks_total: 3000,
            tick_size: 1,
            dividend_period: 50,
            dividend_scale: 1,
            combo_period: 50,
            combo_scale: 1,
            min_dividend: 0,
            min_fee_per_share: 0,
            trade_fee_bps: 5,
            idle_period: 50,
            idle_rate: 0.002,
            credit_ratio: 0.01,
            credit_side: "both".into(),
            max_leverage: 4.0,
            maintenance_leverage: 5.0,
            loan_rate: 0.003,
            interest_period: 50,
            mark_window: 20,
            max_actions_per_tick: 20,
            max_open_orders: 40,
            book_depth: 10,
            max_tick_skew: 16,
            skip_decision_lag: 2,
            decision_budget_us: 2000,
            objective: "marked_excess_vs_hold".into(),
        },
    }
}

pub fn observation(tick: Tick, buy: bool) -> Observation {
    Observation {
        tick,
        ticks_total: 3000,
        reference_tick: tick,
        account: AccountView {
            cash: 2_000_000,
            shares: vec![20; 2],
            sellable: vec![20; 2],
            equity: 2_400_000,
            gross: 400_000,
            buying_power: 9_000_000,
            ..AccountView::default()
        },
        open_orders: vec![],
        books: vec![
            BookView {
                bids: vec![Level {
                    price: 9990,
                    qty: 100
                }],
                asks: vec![Level {
                    price: 10010,
                    qty: 100
                }],
                last: 10000,
                mark: 10000,
                dividend: 100
            };
            2
        ],
        trades: vec![
            vec![Trade {
                tick,
                price: 10000,
                qty: 20,
                aggressor: if buy { Side::Buy } else { Side::Sell }
            }];
            2
        ],
        skipped: 0,
        fills: vec![],
        acks: vec![],
        rejects: vec![],
        income: vec![],
    }
}
