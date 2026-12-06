use crate::{
    arena::{probability, Ledger, Table},
    exchange::Exchange,
    model::*,
    season,
};
use bot_api::Side;
use serde_json::Value;
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
};

fn config() -> Config {
    let mut c: Config = toml::from_str(include_str!("../scenarios/v2.toml")).unwrap();
    c.players = 80;
    c
}

#[test]
fn opposing_quotes_have_independent_escrow_and_time_priority() {
    let asset = Asset::Gear(Gear::new(Kind::Leopard));
    let mut ex = Exchange::new((0..3).map(|_| Account::new(10_000)).collect(), 0, 1);
    ex.two_sided = true;
    ex.adaptive = true;
    ex.accounts[0].add(asset, 6);
    ex.accounts[1].add(asset, 6);
    assert!(ex.quote(0, 0, asset, Side::Sell, 120, 6));
    assert!(ex.quote(1, 1, asset, Side::Sell, 120, 6));
    assert!(ex.quote(0, 2, asset, Side::Buy, 90, 4));
    assert!(!ex.quote(0, 2, asset, Side::Buy, 120, 1000));
    assert_eq!(ex.accounts[0].orders.len(), 2);
    assert_eq!(ex.accounts[0].cash, 10_000 - 91 * 4);
    assert!(ex.quote(2, 3, asset, Side::Buy, 120, 5));
    assert_eq!(ex.books[&asset].tape[0].maker, 0);
    assert_eq!(ex.accounts[0].orders[&(asset, Side::Sell)].qty, 1);
    assert_eq!(ex.accounts[0].orders[&(asset, Side::Buy)].posted, 2);
    // Cancel the one remaining own ask before reaching the next external seller.
    assert!(ex.quote(0, 4, asset, Side::Buy, 120, 2));
    assert_eq!(ex.books[&asset].tape.len(), 2);
    assert_eq!(ex.books[&asset].tape[1].maker, 1);
    assert!(ex.accounts[0].orders.is_empty());
    assert_eq!(ex.accounts[0].qty(asset), 3);
    assert_eq!(ex.accounts[0].cash, 10_000 + 599 - 241);
    ex.cancel_all(1, 4);
    assert_eq!(ex.accounts.iter().map(|a| a.qty(asset)).sum::<i64>(), 12);
    assert_eq!(
        ex.accounts.iter().map(|a| a.cash).sum::<i64>() + ex.treasury,
        30_000
    );
}

#[test]
fn single_immediate_order_sweeps_external_fifo_with_budget_and_no_resting_remainder() {
    let gear = Gear::new(Kind::Lion);
    let asset = Asset::Gear(gear);
    let mut ex = Exchange::new((0..4).map(|_| Account::new(20_000)).collect(), 0, 1);
    ex.two_sided = true;
    ex.observe_blocks = true;
    for (id, price, qty) in [(1, 100, 7), (2, 100, 8), (3, 101, 12)] {
        ex.accounts[id].add(asset, qty);
        ex.quote(id, 0, asset, Side::Sell, price, qty);
    }
    assert!(ex.buy_now(0, 1, gear, i64::MAX, 20, 2_008));
    let tape = &ex.books[&asset].tape;
    assert_eq!(
        tape.iter().map(|f| (f.maker, f.qty)).collect::<Vec<_>>(),
        [(1, 7), (2, 8), (3, 5)]
    );
    assert_eq!(ex.accounts[0].cash, 20_000 - 2_008);
    let receipt = serde_json::to_value(&ex.last_sweep20).unwrap();
    assert_eq!(receipt["cost_with_fees_cents"], 2_008);
    assert_eq!(receipt["legs"].as_array().unwrap().len(), 3);
    assert_eq!(ex.accounts[0].ready_gear(gear), 0);
    assert!(!ex.buy_now(0, 1, gear, i64::MAX, 20, 101));
    assert!(ex.buy_now(0, 1, gear, i64::MAX, 20, 203));
    assert!(ex.accounts[0].orders.is_empty());
    assert_eq!(ex.accounts[0].cash, 20_000 - 2_008 - 203);
    ex.accounts[0].mature(2);
    assert_eq!(ex.accounts[0].ready_gear(gear), 22);
    assert_eq!(ex.fees, 8);
}

#[test]
fn grade_and_counter_odds() {
    let m = Gear::new(Kind::Mouse);
    let e = Gear::new(Kind::Elephant);
    assert_eq!(probability(m, e, 0.), 0.75);
    assert_eq!(probability(m, Gear { level: 1, ..e }, 0.), 0.5);
    assert!((probability(m, Gear { level: 2, ..m }, 0.) - 0.1).abs() < 1e-12);
    for k in KINDS {
        let g = Gear::new(k);
        assert!((probability(m, g, 0.6) + probability(g, m, 0.6) - 1.).abs() < 1e-12);
    }
}

#[test]
fn uniform_matchups_cover_every_order_and_the_mouse_counter() {
    use crate::championship::Entry;
    let cfg: Config = toml::from_str(include_str!("../scenarios/v11.toml")).unwrap();
    let mut c = cfg.championship.unwrap();
    let entry = |kind, level, stake| Entry {
        gear: Loadout::Equipped(Gear {
            level,
            ..Gear::new(kind)
        }),
        permanent: false,
        stake,
    };
    for x in KINDS {
        for y in KINDS {
            let wind = KINDS.into_iter().find(|&k| k != x && k != y).unwrap();
            let expected = match (x, y) {
                (Kind::Mouse, Kind::Elephant) => 0.75,
                (Kind::Elephant, Kind::Mouse) => 0.25,
                _ if x == y => 0.5,
                _ if x > y => 0.6,
                _ => 0.4,
            };
            let p = c.odds(entry(x, 3, 20000), entry(y, 3, 20000), wind, 0.35);
            assert!((p - expected).abs() < 1e-12);
        }
    }
    let leopard = entry(Kind::Leopard, 0, 0);
    assert!(c.odds(entry(Kind::Tiger, 0, 0), leopard, Kind::Leopard, 0.35) < 0.6);
    assert!(c.odds(entry(Kind::Tiger, 1, 0), leopard, Kind::Mouse, 0.35) > 0.6);
    assert!(c.odds(entry(Kind::Tiger, 0, 20000), leopard, Kind::Mouse, 0.35) > 0.6);
    c.uniform_matchups = false;
    assert!(
        c.odds(entry(Kind::Tiger, 0, 0), leopard, Kind::Mouse, 0.35)
            < c.odds(entry(Kind::Lion, 0, 0), leopard, Kind::Mouse, 0.35)
    );
}

#[test]
fn v15_scores_matchups_and_caps_both_sides_at_five_and_ninety_five_percent() {
    let cfg: Config = toml::from_str(include_str!("../scenarios/v15.toml")).unwrap();
    cfg.validate().unwrap();
    let rules = cfg.championship.unwrap();
    let entry = |kind, level| {
        Loadout::Equipped(Gear {
            level,
            ..Gear::new(kind)
        })
        .into()
    };
    let mouse = entry(Kind::Mouse, 0);
    let elephant = entry(Kind::Elephant, 0);
    let leopard = entry(Kind::Leopard, 0);
    let tiger = entry(Kind::Tiger, 0);
    let odds = |a, b, wind| rules.odds(a, b, wind, cfg.unarmed_win_chance);

    assert!((odds(tiger, leopard, Kind::Lion) - 0.65).abs() < 1e-12);
    assert!((odds(leopard, tiger, Kind::Lion) - 0.35).abs() < 1e-12);
    assert!((odds(mouse, elephant, Kind::Lion) - 0.75).abs() < 1e-12);
    assert!((odds(leopard, tiger, Kind::Leopard) - 0.4825737949439924).abs() < 1e-12);
    assert!(odds(entry(Kind::Leopard, 1), tiger, Kind::Leopard) > 0.5);
    let strong = entry(Kind::Mouse, 10_000);
    assert_eq!(odds(strong, mouse, Kind::Lion), 0.95);
    assert_eq!(odds(mouse, strong, Kind::Lion), 0.05);
}

#[test]
fn fifo_and_partial_fill_reservations_reconcile() {
    let asset = Asset::Gear(Gear::new(Kind::Lion));
    let mut ex = Exchange::new((0..3).map(|_| Account::new(50_000)).collect(), 0, 0);
    for id in 0..2 {
        ex.accounts[id].add(asset, 4);
        assert!(ex.quote(id, 0, asset, Side::Sell, 1050, 4));
    }
    let mut snapshot = Vec::new();
    ex.record_books(0, &mut snapshot).unwrap();
    assert_eq!(
        std::str::from_utf8(&snapshot).unwrap().trim(),
        "0,Lion-L0-D4,0,1050,0,8,0,8,0,0"
    );
    snapshot.clear();
    assert!(ex.quote(2, 1, asset, Side::Buy, 1100, 6));
    let tape = &ex.books[&asset].tape;
    assert_eq!(
        tape.iter()
            .map(|t| (t.maker, t.qty, t.price))
            .collect::<Vec<_>>(),
        [(0, 4, 1050), (1, 2, 1050)]
    );
    assert_eq!(ex.fees, 4);
    ex.record_books(1, &mut snapshot).unwrap();
    assert_eq!(
        std::str::from_utf8(&snapshot).unwrap().trim(),
        "1,Lion-L0-D4,0,1050,0,2,6,0,6,0"
    );
    assert_eq!(ex.accounts[2].cash, 50_000 - 6300 - 2);
    ex.cancel_all(1, 1);
    assert_eq!(ex.accounts[1].qty(asset), 2);
    assert!(ex.quote(2, 2, asset, Side::Buy, 1010, 3));
    assert!(!ex.quote(2, 2, asset, Side::Buy, 100_000, 1));
    assert!(ex.quote(1, 3, asset, Side::Sell, 1000, 2));
    ex.cancel_all(2, 3);
    assert_eq!(ex.accounts[2].cash, 50_000 - 6300 - 2 - 2020 - 1);
    assert_eq!(
        ex.accounts.iter().map(|a| a.cash).sum::<i64>() + ex.treasury,
        150_000
    );
}

#[test]
fn purchases_age_from_fill_and_resales_restart_the_clock() {
    let g = Gear::new(Kind::Leopard);
    let asset = Asset::Gear(g);
    let mut ex = Exchange::new((0..3).map(|_| Account::new(20_000)).collect(), 0, 5);
    ex.accounts[0].add(asset, 2);
    ex.accounts[1].add(asset, 1);
    assert!(ex.quote(1, 0, asset, Side::Buy, 100, 2));
    assert!(ex.quote(0, 2, asset, Side::Sell, 100, 2));
    assert_eq!(ex.accounts[1].ready_gear(g), 1);
    assert!(!ex.upgrade(1, 2, g, Some(g), 10));
    assert!(ex.quote(1, 3, asset, Side::Sell, 101, 2));
    assert_eq!(ex.accounts[1].ready_gear(g), 1);
    ex.cancel_all(1, 3);
    assert_eq!(ex.accounts[1].ready_gear(g), 1);
    assert!(ex.quote(1, 4, asset, Side::Sell, 100, 1));
    assert!(ex.quote(2, 4, asset, Side::Buy, 100, 1));
    let cfg = config();
    let mut always_applies = rand::rngs::mock::StepRng::new(0, 0);
    assert!(crate::bots::entry(2, 4, &ex, &cfg, &[0; 5], &mut always_applies).is_none());
    ex.accounts[2].add(Asset::Material(g.kind), g.points());
    for a in &mut ex.accounts {
        a.mature(6);
    }
    assert!(!ex.upgrade(2, 6, g, None, 10));
    assert!(!ex.upgrade(1, 6, g, Some(g), 10));
    for a in &mut ex.accounts {
        a.mature(7);
    }
    assert!(ex.upgrade(1, 7, g, Some(g), 10));
    assert!(!ex.upgrade(2, 7, g, None, 10));
    ex.accounts[2].mature(9);
    assert_eq!(
        crate::bots::entry(2, 9, &ex, &cfg, &[0; 5], &mut always_applies),
        Some(g)
    );
    assert!(ex.upgrade(2, 9, g, None, 10));
}

#[test]
fn lock_cancels_both_sides_and_upgrade_preserves_wear() {
    let cfg = config();
    let g = Gear {
        durability: 2,
        ..Gear::new(Kind::Leopard)
    };
    let asset = Asset::Gear(g);
    let mut ex = Exchange::new(
        (0..8).map(|_| Account::new(1000)).collect(),
        cfg.treasury_cents,
        cfg.purchase_delay_ticks,
    );
    for id in 0..8 {
        ex.accounts[id].add(asset, 3);
    }
    assert!(ex.quote(0, 0, asset, Side::Sell, 100, 1));
    assert!(ex.quote(0, 0, Asset::Material(g.kind), Side::Buy, 5, 4));
    let entrants: Vec<_> = (0..8).map(|i| (i, Loadout::Equipped(g))).collect();
    let _t = Table::open(1, 3, &entrants, &mut ex, &cfg, &mut Ledger::default());
    assert!(ex.accounts[0].orders.is_empty());
    assert_eq!(ex.accounts[0].cash, 1000);
    assert_eq!(ex.accounts[0].qty(asset), 2);
    assert!(!ex.quote(0, 12, asset, Side::Sell, 100, 1));
    assert!(!ex.upgrade(0, 12, g, Some(g), 150));
    assert!(!ex.upgrade(0, 13, g, Some(Gear::new(Kind::Lion)), 150));
    assert!(ex.upgrade(0, 13, g, Some(g), 150));
    assert_eq!(ex.accounts[0].qty(Asset::Gear(Gear { level: 1, ..g })), 1);
    assert_eq!(ex.accounts[0].cash, 850);
}

#[test]
fn base_only_market_keeps_funded_orders_live_during_play() {
    let cfg: Config = toml::from_str(include_str!("../scenarios/v13.toml")).unwrap();
    let recipe = cfg.recipe();
    let base = recipe.base(Kind::Mouse);
    let asset = Asset::Gear(base);
    let mut ex = Exchange::new((0..9).map(|_| Account::new(1000)).collect(), 0, 1);
    ex.recipe = recipe;
    ex.adaptive = true;
    ex.accounts[8].add(asset, 3);
    assert!(ex.buy_for_upgrade(0, 0, base, 20, 2));
    assert_eq!(ex.accounts[0].cash, 958);
    for unlisted in [
        Asset::Material(Kind::Mouse),
        Asset::Gear(Gear {
            durability: 7,
            ..base
        }),
        Asset::Gear(recipe.at_level(base, 1)),
    ] {
        ex.accounts[8].add(unlisted, 1);
        assert!(!ex.quote(8, 0, unlisted, Side::Sell, 1, 1));
        assert!(!ex.quote(0, 0, unlisted, Side::Buy, 1, 1));
    }
    let entrants: Vec<_> = (0..8).map(|id| (id, Loadout::Unarmed)).collect();
    Table::open(1, 1, &entrants, &mut ex, &cfg, &mut Ledger::default());
    assert!(!ex.quote(0, 2, asset, Side::Buy, 50, 2));
    assert!(ex.quote(8, 2, asset, Side::Sell, 15, 2));
    assert_eq!(ex.accounts[0].cash, 959);
    assert_eq!(ex.accounts[8].cash, 1039);
    assert_eq!(ex.fees, 2);
    assert_eq!(ex.quote_stats.locked_maker_units, 2);
    assert_eq!(ex.quote_stats.passive_project_units, 2);
    assert_eq!(ex.accounts[0].ready_gear(base), 0);
    ex.accounts[0].mature(3);
    assert_eq!(ex.accounts[0].ready_gear(base), 2);
    assert!(!ex.upgrade_with_copies(0, 3, base, &cfg));
    assert!(ex.accounts[0].orders.is_empty());
    let marks = crate::valuation::closing_marks(&ex, &cfg);
    assert_eq!(
        marks[&Asset::Gear(recipe.at_level(base, 1))].method,
        "personal_equipment"
    );
}

#[test]
fn five_level_bands_reconcile_materials_binding_and_durability() {
    let cfg: Config = toml::from_str(include_str!("../scenarios/v13.toml")).unwrap();
    let r = cfg.recipe();
    let base = r.base(Kind::Leopard);
    let mut invested = 1;
    let rules = cfg.championship.unwrap();
    for target in 1..=50 {
        let main = r.at_level(base, target - 1);
        let result = r.at_level(base, target);
        invested += r.copies(main);
        assert_eq!(r.invested(target), invested);
        assert_eq!(r.points(Asset::Gear(result)), 8 * invested);
        assert_eq!(result.durability, 8 + 4 * target);
        if target % 5 == 0 {
            assert!(r.copies(main) > r.copies(r.at_level(base, target - 2)));
            assert!(rules.bind_fee(result) - rules.bind_fee(main) > rules.binding_fee_cents);
        }
    }
}

#[test]
fn rising_purse_is_public_and_locked_at_table_open() {
    let mut cfg: Config = toml::from_str(include_str!("../scenarios/v13.toml")).unwrap();
    cfg.purse_range_cents = Some([600000, 1000000]);
    cfg.validate().unwrap();
    let last = cfg.ticks - cfg.lock_ticks;
    assert_eq!(
        [
            cfg.purse_at(0),
            cfg.purse_at(last / 2),
            cfg.purse_at(last + 1)
        ],
        [600000, 800000, 1000000]
    );
    let mut ex = Exchange::new((0..8).map(|_| Account::new(0)).collect(), 0, 1);
    let seats: Vec<_> = (0..8).map(|id| (id, Loadout::Unarmed)).collect();
    let mut ledger = Ledger::default();
    let table = Table::open(1, last - 2, &seats, &mut ex, &cfg, &mut ledger);
    assert_eq!(table.purse, cfg.purse_at(last - 2));
    assert_eq!(ledger.minted_cash_cents, table.purse);
    assert_ne!(table.purse, cfg.purse_at(table.unlock));
}

#[test]
fn actual_passive_basket_excludes_crossed_units_and_traces_confirmed_material() {
    let cfg: Config = toml::from_str(include_str!("../scenarios/v13.toml")).unwrap();
    let mut ex = Exchange::new((0..8).map(|_| Account::new(100000)).collect(), 0, 1);
    ex.adaptive = true;
    ex.recipe = cfg.recipe();
    ex.trace_routes = true;
    ex.baskets = Some(Default::default());
    let g = ex.recipe.base(Kind::Mouse);
    let asset = Asset::Gear(g);
    ex.accounts[1].add(asset, 80);
    assert!(ex.quote(1, 2, asset, Side::Sell, 7, 5));
    assert!(ex.buy_for_upgrade(0, 2, g, 7, 25));
    assert!(ex.buy_for_upgrade(0, 3, g, 7, 20)); // Same order retains priority.
    assert!(ex.quote(1, 4, asset, Side::Sell, 7, 8));
    ex.accounts[0].mature(5);
    assert!(ex.upgrade_with_copies(0, 5, g, &cfg)); // Two may have come from the partial basket.
    assert!(ex.quote(1, 6, asset, Side::Sell, 7, 12));
    assert_eq!(
        ex.accounts[0].basket_sample.as_ref().unwrap().route.buys,
        18
    );
    ex.accounts[0].mature(7);
    let eighth = ex.recipe.at_level(g, 8);
    ex.accounts[0].add(Asset::Gear(eighth), 1);
    assert!(ex.upgrade_with_copies(0, 7, eighth, &cfg));
    let main = ex.recipe.at_level(eighth, 9);
    let mut seats: Vec<_> = (0..8).map(|id| (id, Loadout::Unarmed)).collect();
    seats[0].1 = Loadout::Equipped(main);
    Table::open(1, 7, &seats, &mut ex, &cfg, &mut Ledger::default());
    assert!(ex.buy_for_upgrade(2, 12, g, 7, 20));
    assert!(ex.quote(1, 13, asset, Side::Sell, 7, 3));
    assert!(ex.buy_for_upgrade(2, 14, g, 8, 20));
    let mut output = Vec::new();
    ex.baskets
        .as_ref()
        .unwrap()
        .write(&ex.accounts, 15, &mut output)
        .unwrap();
    let log = String::from_utf8(output).unwrap();
    assert!(log.contains(",2,20,7,4,6,complete,20,1,18,"));
    assert!(log.contains(",12,20,7,13,14,cancelled,3,0,"));
    assert!(log.contains(",14,20,8,,15,close,0,0,"));
    assert!(ex.buy_for_upgrade(2, 16, g, 9, 17));
    assert!(ex.quote(1, 17, asset, Side::Sell, 9, 17));
    let mut goals = Vec::new();
    ex.baskets
        .as_ref()
        .unwrap()
        .write_goals(18, &mut goals)
        .unwrap();
    let goals = String::from_utf8(goals).unwrap();
    assert_eq!(goals.lines().count(), 3);
    assert!(goals.lines().last().unwrap().ends_with(",17,20,2,true"));
    assert_eq!(
        ex.accounts[0].basket_sample.as_ref().unwrap().route.fielded,
        1
    );
}

#[test]
fn visible_twenty_piece_cost_consumes_multiple_ask_levels() {
    let recipe = Recipe::FiveLevelTiers;
    let asset = Asset::Gear(recipe.base(Kind::Tiger));
    let mut ex = Exchange::new(vec![Account::new(0), Account::new(0)], 0, 1);
    ex.recipe = recipe;
    ex.accounts[0].add(asset, 7);
    ex.accounts[1].add(asset, 25);
    assert!(ex.quote(0, 0, asset, Side::Sell, 4, 7));
    let mut snapshot = Vec::new();
    ex.record_books(0, &mut snapshot).unwrap();
    assert!(snapshot.ends_with(b",\n"));
    snapshot.clear();
    assert!(ex.quote(1, 1, asset, Side::Sell, 20, 25));
    ex.record_books(1, &mut snapshot).unwrap();
    assert!(snapshot.ends_with(b",308\n")); // 7 × 5 cents + 13 × 21 cents.
}

// Independently replay the public files to catch ordering/locking bugs that aggregate audits miss.
#[test]
fn season_outputs_reconcile_every_table_and_trade() {
    replay_season(config());
}

#[test]
fn use_value_season_outputs_reconcile_every_table_and_trade() {
    let mut cfg = config();
    cfg.entry_fee_cents = 500;
    cfg.allow_forging = true;
    cfg.use_value_percent = 100;
    replay_season(cfg);
}

#[test]
fn empty_accounts_can_bootstrap_under_both_trading_strategies() {
    let mut cfg = open_config();
    cfg.opening_cash_cents = 0;
    cfg.opening_per_kind = 0;
    cfg.use_value_percent = 50;
    replay_season(cfg);
}

fn open_config() -> Config {
    let mut cfg: Config = toml::from_str(include_str!("../scenarios/v4.toml")).unwrap();
    cfg.players = 80;
    cfg
}

fn loot_config() -> Config {
    toml::from_str(include_str!("../scenarios/v7.toml")).unwrap()
}

fn championship_config() -> Config {
    toml::from_str(include_str!("../scenarios/v8.toml")).unwrap()
}

#[test]
fn small_grades_accumulate_and_binding_cost_accelerates() {
    let cfg: Config = toml::from_str(include_str!("../scenarios/v9.toml")).unwrap();
    let r = cfg.recipe();
    let c = cfg.championship.unwrap();
    let gear = |level| Gear {
        level,
        ..Gear::new(Kind::Lion)
    };
    let entry = |level| Loadout::Equipped(gear(level)).into();
    assert_eq!(
        (0..6).map(|l| r.copies(gear(l))).collect::<Vec<_>>(),
        [1, 1, 2, 2, 3, 3]
    );
    for level in 0..300 {
        assert_eq!(
            r.invested(level + 1) - r.invested(level),
            r.copies(gear(level))
        );
    }
    assert_eq!(
        (0..5).map(|l| c.bind_fee(gear(l))).collect::<Vec<_>>(),
        [500, 1000, 2000, 3500, 5500]
    );
    for level in [1, 6] {
        let odds = 1.2f64.powi(level as i32);
        assert!(
            (c.odds(entry(level), entry(0), Kind::Lion, 0.35) - odds / (1. + odds)).abs() < 1e-12
        );
    }
    assert_eq!(c.odds(entry(10000), entry(0), Kind::Mouse, 0.35), 0.96);
    assert_eq!(c.odds(entry(0), entry(10000), Kind::Mouse, 0.35), 0.04);
}

#[test]
fn bot_buys_affordable_cold_start_ingredients_and_fields_the_result() {
    use crate::{championship::Entry, use_value::History};
    let mut cfg: Config = toml::from_str(include_str!("../scenarios/v9.toml")).unwrap();
    cfg.ticks = 2400;
    let mut ex = Exchange::new((0..8).map(|_| Account::new(33000)).collect(), 0, 5);
    ex.trace_routes = true;
    ex.recipe = cfg.recipe();
    let base = Gear::new(Kind::Tiger);
    let asset = Asset::Gear(base);
    ex.accounts[0].fielded_kinds = 1 << Kind::Mouse as u8;
    ex.accounts[1].add(asset, 3);
    let prices = History::default().prices(&BTreeMap::new(), 10, &cfg, &ex);
    assert!(ex.quote(1, 10, asset, Side::Sell, 33000, 3));
    assert!(!prices.source_upgrade(0, &mut ex, &cfg, 10));
    assert!(ex.quote(1, 10, asset, Side::Sell, 2, 3));
    assert!(prices.source_upgrade(0, &mut ex, &cfg, 10));
    assert_eq!(ex.accounts[0].qty(asset), 2);
    assert_eq!(ex.accounts[0].workshop, Some((Kind::Tiger, 15)));
    assert!(!ex.upgrade_with_copies(0, 14, base, &cfg));
    ex.accounts[0].mature(15);
    assert_eq!(
        prices.workshop_upgrade(&ex.accounts[0], &ex, &cfg, base.kind),
        Some(base)
    );
    assert!(ex.upgrade_with_copies(0, 15, base, &cfg));
    let product = Gear { level: 1, ..base };
    assert!(ex.bind(0, 16, product, &cfg));
    let mut entries: Vec<_> = (0..8).map(|i| (i, Entry::from(Loadout::Unarmed))).collect();
    entries[0].1 = Entry {
        gear: Loadout::Equipped(product),
        permanent: true,
        stake: 0,
    };
    Table::open(1, 17, &entries, &mut ex, &cfg, &mut Ledger::default());
    for r in &ex.accounts[0].routes {
        assert_eq!(
            (r.buys, r.used_base, r.fielded, r.first_species),
            (2, 2, 1, 1)
        );
        let (g, at, permanent, o) = r.example.unwrap();
        assert_eq!(
            (g, at, permanent, o.first_buy, o.last_upgrade),
            (product, 17, true, 10, 15)
        );
    }
}

#[test]
fn mixed_stock_and_resales_do_not_create_completed_routes() {
    use crate::routes::{Origin, Route};
    let mut r = Route::default();
    let base = Gear::new(Kind::Tiger);
    let product = Gear { level: 1, ..base };
    r.bought(base, 1, Origin::purchase(2, 100, false));
    r.upgrade(Recipe::Doubling, base, product, 3, 3, 10);
    r.enter(product, false, 1, 11, 0);
    assert_eq!((r.used_base, r.fielded), (0, 0));
    r.bought(base, 2, Origin::purchase(12, 100, false));
    r.sold(base, 1);
    r.upgrade(Recipe::Doubling, base, product, 2, 2, 20);
    r.bind(product, 1);
    r.enter(product, true, 0, 21, 0);
    r.enter(product, true, 0, 31, 0);
    assert_eq!((r.used_base, r.fielded), (1, 1));
}

#[test]
fn graded_durability_preserves_damage_and_material_accounting() {
    let cfg: Config = toml::from_str(include_str!("../scenarios/v12.toml")).unwrap();
    let base = Gear::new(Kind::Tiger);
    let recipe = cfg.recipe();
    for level in 0..12 {
        let full = recipe.at_level(base, level);
        assert_eq!(full.durability, 4 + level);
        assert_eq!(recipe.points(Asset::Gear(full)), 8 * recipe.invested(level));
        for durability in 1..=full.durability {
            let main = Gear { durability, ..full };
            let output = recipe.at_level(main, level + 1);
            assert_eq!(output.durability, durability + 1);
            let mut ex = Exchange::new(vec![Account::new(100_000)], 0, 5);
            ex.recipe = recipe;
            ex.accounts[0].add(Asset::Gear(base), recipe.copies(main));
            ex.accounts[0].add(Asset::Gear(main), 1);
            assert!(ex.upgrade_with_copies(0, 0, main, &cfg));
            assert_eq!(ex.accounts[0].ready_gear(output), 1);
            let waste = ex.upgrade_waste[base.kind as usize];
            assert!(waste >= 0);
            assert_eq!(
                recipe.points(Asset::Gear(main)) + 8 * recipe.copies(main),
                recipe.points(Asset::Gear(output)) + waste
            );
        }
    }
}

#[test]
fn an_affordable_but_overpriced_ordinary_upgrade_is_declined() {
    use crate::use_value::History;
    let mut cfg: Config = toml::from_str(include_str!("../scenarios/v9.toml")).unwrap();
    cfg.ticks = 2400;
    let mut ex = Exchange::new((0..2).map(|_| Account::new(33000)).collect(), 0, 5);
    ex.accounts[0].may_bind = false;
    let base = Gear::new(Kind::Tiger);
    let asset = Asset::Gear(base);
    ex.accounts[1].add(asset, 2);
    let price = History::default().prices(&BTreeMap::new(), 10, &cfg, &ex);
    for (ask, buy) in [(10000, false), (2, true)] {
        assert!(
            2 * (ask + crate::exchange::fee(ask)) + cfg.upgrade_charge(base) < ex.accounts[0].cash
        );
        assert!(ex.quote(1, 10, asset, Side::Sell, ask, 2));
        assert_eq!(price.source_upgrade(0, &mut ex, &cfg, 10), buy);
    }
}

#[test]
fn a_binding_quote_cannot_crowd_out_an_affordable_one_table_upgrade() {
    use crate::use_value::History;
    let mut cfg: Config = toml::from_str(include_str!("../scenarios/v9.toml")).unwrap();
    cfg.ticks = 2400;
    let g = Gear::new(Kind::Tiger);
    let next = Gear { level: 1, ..g };
    let cash = cfg.upgrade_charge(g) + cfg.championship.unwrap().bind_fee(next);
    let mut ex = Exchange::new(vec![Account::new(cash), Account::new(0)], 0, 5);
    ex.accounts[1].add(Asset::Gear(g), 2);
    assert!(ex.quote(1, 10, Asset::Gear(g), Side::Sell, 2, 2));
    let p = History::default().prices(&BTreeMap::new(), 10, &cfg, &ex);
    assert!(p.source_upgrade(0, &mut ex, &cfg, 10));
    assert_eq!(ex.accounts[0].qty(Asset::Gear(g)), 2);
    assert!(ex.accounts[0].cash < cash && ex.accounts[0].cash >= cfg.upgrade_charge(g));
}

#[test]
fn plans_intermediate_upgrades_using_separate_pieces_after_binding() {
    use crate::use_value::History;
    let mut cfg = championship_config();
    cfg.ticks = 240;
    cfg.purse_cents = 100000;
    let mut ex = Exchange::new(vec![Account::new(50000)], 0, 5);
    let base = Gear::new(Kind::Tiger);
    let locked = Gear { level: 2, ..base };
    ex.accounts[0].add(Asset::Gear(locked), 1);
    assert!(ex.bind(0, 0, locked, &cfg));
    ex.accounts[0].add(Asset::Gear(base), 2);
    ex.accounts[0].record_purchase(base, 5, 1);
    // Current opponents are mostly competitive with the already-bound main.
    let seen = BTreeMap::from([(Some((Kind::Lion, 2)), 100)]);
    let prices = History::default().prices(&seen, 4, &cfg, &ex);
    assert_eq!(prices.project_upgrade(&ex.accounts[0], &ex, &cfg), None);
    ex.accounts[0].mature(5);
    assert_eq!(
        prices.project_upgrade(&ex.accounts[0], &ex, &cfg),
        Some(base)
    );
}

#[test]
fn money_wind_and_counter_share_one_symmetric_probability() {
    use crate::championship::Entry;
    let cfg = championship_config();
    let rules = cfg.championship.unwrap();
    let mouse = Entry::from(Loadout::Equipped(Gear::new(Kind::Mouse)));
    let elephant = Entry::from(Loadout::Equipped(Gear::new(Kind::Elephant)));
    let odds = |stake| rules.odds(mouse, Entry { stake, ..elephant }, Kind::Mouse, 0.35);
    assert!(odds(0) > 0.83);
    assert!((0.49..0.52).contains(&odds(10000)));
    assert!(odds(0) - odds(1000) > odds(10000) - odds(11000));
    let reverse = rules.odds(
        Entry {
            stake: 10000,
            ..elephant
        },
        mouse,
        Kind::Mouse,
        0.35,
    );
    assert!((odds(10000) + reverse - 1.).abs() < 1e-12);
    let mouse1 = Entry::from(Loadout::Equipped(Gear {
        level: 1,
        ..Gear::new(Kind::Mouse)
    }));
    assert!(
        rules.odds(
            mouse1,
            Entry {
                stake: 10000,
                ..elephant
            },
            Kind::Mouse,
            0.35
        ) > 0.74
    );
    let strong = Entry::from(Loadout::Equipped(Gear {
        level: 40,
        ..Gear::new(Kind::Mouse)
    }));
    assert_eq!(rules.odds(strong, elephant, Kind::Mouse, 0.35), 0.96);
}

#[test]
fn permanent_pieces_leave_the_market_and_keep_their_grade_and_condition() {
    use crate::championship::Entry;
    use rand::SeedableRng;
    let cfg = championship_config();
    let g = Gear {
        level: 2,
        durability: 1,
        ..Gear::new(Kind::Mouse)
    };
    let asset = Asset::Gear(g);
    let mut ex = Exchange::new((0..8).map(|_| Account::new(20000)).collect(), 0, 5);
    let mut players = Vec::new();
    for id in 0..8 {
        ex.accounts[id].add(asset, 1);
        ex.accounts[id].record_purchase(g, 5, 1);
        assert!(!ex.bind(id, 4, g, &cfg));
        ex.accounts[id].mature(5);
        assert!(ex.quote(id, 5, asset, Side::Sell, 25000, 1));
        assert!(!ex.bind(id, 5, g, &cfg));
        ex.cancel_all(id, 5);
        assert!(ex.bind(id, 5, g, &cfg));
        assert!(!ex.quote(id, 5, asset, Side::Sell, 25000, 1));
        assert!(!ex.upgrade_with_copies(id, 5, g, &cfg));
        players.push((
            id,
            Entry {
                gear: Loadout::Equipped(g),
                stake: 0,
                permanent: true,
            },
        ));
    }
    let mut ledger = Ledger::default();
    let mut rng = rand_chacha::ChaCha8Rng::seed_from_u64(9);
    for start in [5, 15] {
        let mut table = Table::open(start, start, &players, &mut ex, &cfg, &mut ledger);
        for tick in start + 1..start + 10 {
            table
                .advance(tick, &mut ex, &mut ledger, &mut rng, Some(&mut Vec::new()))
                .unwrap();
        }
        table
            .finish(
                start + 10,
                &mut ex,
                &mut ledger,
                &mut rng,
                Some(&mut Vec::new()),
            )
            .unwrap();
    }
    assert_eq!(ledger.worn_points, [0; 5]);
    assert_eq!(ex.binding_fees, 8 * 4500);
    assert!(ex
        .accounts
        .iter()
        .all(|a| a.qty(asset) == 0 && a.permanent[&g].starts == 2));
    assert_eq!(
        ex.accounts
            .iter()
            .map(|a| a.permanent[&g].crowns)
            .sum::<u32>(),
        2
    );
}

#[test]
fn timed_equipment_finishes_its_last_table_then_is_destroyed() {
    use crate::arena::{Ledger, Table};
    use crate::championship::Entry;
    use rand::{rngs::StdRng, SeedableRng};

    let mut cfg: Config = toml::from_str(include_str!("../scenarios/v16.toml")).unwrap();
    assert_eq!(
        cfg.championship.unwrap().equipment_lifetime_ticks,
        Some(144)
    );
    assert_eq!(cfg.championship.unwrap().wind_ticks, 48);
    cfg.championship.as_mut().unwrap().equipment_lifetime_ticks = Some(8);
    cfg.validate().unwrap();
    let mut ex = Exchange::new((0..8).map(|_| Account::new(100_000)).collect(), 0, 1);
    ex.recipe = cfg.recipe();
    let gear = ex.recipe.base(Kind::Tiger);
    let asset = Asset::Gear(gear);
    ex.accounts[0].add(asset, 1);
    assert!(ex.bind(0, 10, gear, &cfg));
    assert_eq!(ex.accounts[0].qty(asset), 0);
    assert!(ex.accounts[0].permanent[&gear].lasts_through(18));
    assert!(!ex.accounts[0].permanent[&gear].lasts_through(19));
    for tick in 11..14 {
        assert!(ex.expire_bindings(tick).is_empty());
    }
    let mut players: Vec<_> = (0..8)
        .map(|id| (id, Entry::from(Loadout::Unarmed)))
        .collect();
    players[0].1 = Entry {
        gear: Loadout::Equipped(gear),
        permanent: true,
        stake: 0,
    };
    let mut ledger = Ledger::default();
    let mut uniforms = StdRng::seed_from_u64(22);
    let mut log = Vec::new();
    let mut table = Table::open(1, 14, &players, &mut ex, &cfg, &mut ledger);
    for tick in 15..18 {
        table
            .advance(tick, &mut ex, &mut ledger, &mut uniforms, Some(&mut log))
            .unwrap();
        assert!(ex.expire_bindings(tick).is_empty());
    }
    table
        .finish(18, &mut ex, &mut ledger, &mut uniforms, Some(&mut log))
        .unwrap();
    let stock_after_awards = ex.accounts[0].qty(asset);
    let cash_after_awards = ex.accounts[0].cash;
    let expired = ex.expire_bindings(18);
    assert_eq!(expired.len(), 1);
    assert_eq!(
        (expired[0].0, expired[0].1, expired[0].2.starts),
        (0, gear, 1)
    );
    assert!(ex.accounts[0].permanent.is_empty());
    assert_eq!(ex.accounts[0].qty(asset), stock_after_awards);
    assert_eq!(ex.accounts[0].cash, cash_after_awards);
    assert!(ex.expire_bindings(18).is_empty());
    ex.accounts[0].add(asset, 1);
    assert!(ex.bind(0, 18, gear, &cfg));
    assert_eq!(ex.accounts[0].permanent[&gear].expires_at, Some(26));
}

#[test]
fn naked_players_support_zero_or_unequal_stakes_and_independent_late_awards() {
    use crate::championship::Entry;
    use rand::SeedableRng;
    let cfg = championship_config();
    for (start, stakes, count) in [(0, [0; 8], 5), (72, [0, 25, 0, 411, 1000, 0, 10000, 5], 10)] {
        let mut ex = Exchange::new((0..8).map(|_| Account::new(10000)).collect(), 0, 5);
        let players: Vec<_> = stakes
            .iter()
            .enumerate()
            .map(|(id, &stake)| {
                (
                    id,
                    Entry {
                        stake,
                        ..Loadout::Unarmed.into()
                    },
                )
            })
            .collect();
        let mut l = Ledger::default();
        let mut rng = rand_chacha::ChaCha8Rng::seed_from_u64(99);
        let mut table = Table::open(1, start, &players, &mut ex, &cfg, &mut l);
        let pot = stakes.iter().sum::<i64>();
        assert_eq!(table.stakes, pot);
        for (id, a) in ex.accounts.iter().enumerate() {
            assert_eq!(a.cash, 10000 - stakes[id]);
        }
        let mut log = Vec::new();
        for tick in start + 1..start + 10 {
            table
                .advance(tick, &mut ex, &mut l, &mut rng, Some(&mut log))
                .unwrap();
        }
        table
            .finish(start + 10, &mut ex, &mut l, &mut rng, Some(&mut log))
            .unwrap();
        let rank: Vec<Value> = std::str::from_utf8(&log)
            .unwrap()
            .lines()
            .map(|s| serde_json::from_str::<Value>(s).unwrap())
            .filter(|e| e["event"] == "award")
            .collect();
        let id = rank[0]["account"].as_u64().unwrap() as usize;
        let shared = 8000 + pot - stakes[id];
        let remainder = shared - shared * 25 / 100 - 2 * (shared * 15 / 100);
        assert_eq!(rank[0]["cash_cents"], stakes[id] + remainder);
        assert_eq!(rank[1]["cash_cents"], shared * 25 / 100);
        assert_eq!(l.staked_cents, l.distributed_stakes);
        assert_eq!(l.minted_cash_cents, 8000);
        assert_eq!(l.produced_units.iter().sum::<i64>(), count);
        assert_eq!(l.extracted_units, l.produced_units);
        assert_eq!(l.recovered_points, [0; 5]);
    }
}

#[test]
fn copies_are_whole_mature_and_separate_from_the_main_piece() {
    let cfg = loot_config();
    let mut ex = Exchange::new(vec![Account::new(500)], 0, 5);
    let base = Gear::new(Kind::Tiger);
    let key = Asset::Gear(base);
    ex.accounts[0].add(key, 2);
    ex.accounts[0].record_purchase(base, 5, 1);
    assert!(!ex.upgrade_with_copies(0, 4, base, &cfg));
    ex.accounts[0].mature(5);
    assert!(ex.upgrade_with_copies(0, 5, base, &cfg));
    assert_eq!(ex.accounts[0].qty(key), 0);
    let main = Gear {
        level: 1,
        durability: 1,
        ..base
    };
    ex.accounts[0].add(Asset::Gear(main), 1);
    ex.accounts[0].add(key, 1);
    assert!(!ex.upgrade_with_copies(0, 6, main, &cfg));
    ex.accounts[0].add(key, 1);
    assert!(ex.upgrade_with_copies(0, 6, main, &cfg));
    assert_eq!(
        ex.accounts[0].qty(Asset::Gear(Gear { level: 2, ..main })),
        1
    );
    assert_eq!(ex.accounts[0].cash, 50);
    assert_eq!(ex.upgrade_fees, 450);
    assert_eq!(ex.upgrade_waste[Kind::Tiger as usize], 12);
    assert!(!ex.accounts[0]
        .bag
        .keys()
        .any(|a| matches!(a, Asset::Material(_))));
}

#[test]
fn a_broken_piece_can_win_the_final_and_extract_the_same_kind_loot() {
    use rand::SeedableRng;
    let mut cfg = loot_config();
    // Make playing on more attractive than securing one base piece in this fixture.
    cfg.purse_cents = 1_000_000;
    cfg.leopard_start = 0;
    cfg.leopard_drop_chance = 1.;
    for armed in [true, false] {
        let mut ex = Exchange::new((0..8).map(|_| Account::new(0)).collect(), 0, 5);
        let g = Gear {
            durability: 1,
            ..Gear::new(Kind::Leopard)
        };
        let players: Vec<_> = (0..8)
            .map(|id| {
                let gear = if armed {
                    ex.accounts[id].add(Asset::Gear(g), 1);
                    Loadout::Equipped(g)
                } else {
                    Loadout::Unarmed
                };
                (id, gear)
            })
            .collect();
        let mut ledger = Ledger::default();
        let mut table = Table::open(1, 0, &players, &mut ex, &cfg, &mut ledger);
        let mut rng = rand_chacha::ChaCha8Rng::seed_from_u64(72);
        for tick in 1..10 {
            table
                .advance(tick, &mut ex, &mut ledger, &mut rng, Some(&mut Vec::new()))
                .unwrap();
        }
        table
            .finish(10, &mut ex, &mut ledger, &mut rng, Some(&mut Vec::new()))
            .unwrap();
        assert_eq!(ledger.duels_by_round, [4, 2, 1]);
        assert_eq!(ledger.broken_retirements, 0);
        assert_eq!(
            ledger.produced_units,
            [0, if armed { 14 } else { 0 }, 0, 0, 0]
        );
        assert_eq!(ledger.produced_units, ledger.extracted_units);
        for a in &ex.accounts {
            let expected = if armed && a.stats.crowns == 1 { 14 } else { 0 };
            assert_eq!(a.qty(Asset::Gear(Gear::new(Kind::Leopard))), expected);
            assert_eq!(a.qty(Asset::Gear(g)), 0);
        }
        assert_eq!(ex.accounts.iter().filter(|a| a.cash > 0).count(), 4);
    }
}

#[test]
fn unarmed_bout_odds_respect_grade_field_and_symmetry() {
    use crate::arena::bout_probability;
    let bare = Loadout::Unarmed;
    let leopard = Gear::new(Kind::Leopard);
    let odds = |a, b, bonus| bout_probability(a, b, bonus, 0.25);
    assert_eq!(odds(bare, bare, 1.), 0.5);
    for (level, bonus, expected) in [
        (0, 0., 0.25),
        (1, 0., 0.10),
        (0, 1., 0.10),
        (2, 0., 1. / 28.),
    ] {
        let g = Loadout::Equipped(Gear { level, ..leopard });
        assert!((odds(bare, g, bonus) - expected).abs() < 1e-12);
        assert_eq!(odds(bare, g, bonus) + odds(g, bare, bonus), 1.);
    }
    let mut cfg = open_config();
    cfg.entry_fee_cents = 1;
    assert!(cfg.validate().is_err());
}

#[test]
fn all_unarmed_table_pays_the_four_survivors_and_creates_no_scrap() {
    use rand::SeedableRng;
    let cfg = open_config();
    let mut ex = Exchange::new((0..8).map(|_| Account::new(0)).collect(), 0, 5);
    let players: Vec<_> = (0..8).map(|id| (id, Loadout::Unarmed)).collect();
    let mut ledger = Ledger::default();
    let mut table = Table::open(1, 0, &players, &mut ex, &cfg, &mut ledger);
    assert_eq!(ledger.minted_cash_cents, 8000);
    assert_eq!(ex.treasury, 0);
    assert!(ex.accounts.iter().all(|a| a.cash == 0 && a.unlock == 10));
    let mut log = Vec::new();
    let mut rng = rand_chacha::ChaCha8Rng::seed_from_u64(1);
    for t in 1..10 {
        table
            .advance(t, &mut ex, &mut ledger, &mut rng, Some(&mut log))
            .unwrap();
    }
    table
        .finish(10, &mut ex, &mut ledger, &mut rng, Some(&mut log))
        .unwrap();
    let mut cash: Vec<_> = ex.accounts.iter().map(|a| a.cash).collect();
    cash.sort_unstable();
    assert_eq!(cash, [0, 0, 0, 0, 1200, 1200, 2000, 3600]);
    assert_eq!(ledger.duels_by_round, [4, 2, 1]);
    assert_eq!(ledger.retreats, 0);
    assert_eq!(ledger.entry_fees, 0);
    assert_eq!(ledger.worn_points, [0; 5]);
    assert_eq!(ledger.recovered_points, [0; 5]);
    assert_eq!(ledger.drops_by_kind.iter().sum::<u64>(), 3);
    assert_eq!(ex.accounts.iter().map(|a| a.stats.crowns).sum::<u32>(), 1);
}

fn replay_season(cfg: Config) {
    let nonce = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let thread = std::thread::current().id();
    let dir = std::env::temp_dir().join(format!(
        "beast-market-test-{}-{nonce}-{thread:?}",
        std::process::id()
    ));
    fs::create_dir(&dir).unwrap();
    let s = season::run(&cfg, &dir, true).unwrap();
    let mut locks: BTreeMap<u64, Vec<(u64, u64)>> = BTreeMap::new();
    let mut awards: BTreeMap<u64, (BTreeSet<u64>, i64, [i64; 5])> = BTreeMap::new();
    let mut loot: BTreeMap<u64, [i64; 5]> = BTreeMap::new();
    let mut first_losers = BTreeSet::new();
    let mut members: BTreeMap<u64, BTreeSet<u64>> = BTreeMap::new();
    for line in fs::read_to_string(dir.join("events.jsonl"))
        .unwrap()
        .lines()
    {
        let r: Value = serde_json::from_str(line).unwrap();
        let t = r["tick"].as_u64().unwrap();
        let table = r["table"].as_u64().unwrap_or(0);
        match r["event"].as_str().unwrap() {
            "open" => {
                let unlock = r["unlock"].as_u64().unwrap();
                assert_eq!(unlock - t, u64::from(cfg.lock_ticks));
                for seat in r["players"].as_array().unwrap() {
                    let id = seat[0].as_u64().unwrap();
                    assert!(members.entry(table).or_default().insert(id));
                    let history = locks.entry(id).or_default();
                    assert!(history.last().is_none_or(|&(_, end)| end <= t));
                    history.push((t, unlock));
                }
                assert_eq!(members[&table].len(), 8);
            }
            "duel" => {
                for gear in [&r["gear_a"], &r["gear_b"]] {
                    if gear.is_null() {
                        assert_eq!(cfg.arena_rules, ArenaRules::Open);
                    } else {
                        assert!(gear["durability"].as_u64().unwrap() > 0);
                    }
                }
                let (a, b) = (r["a"].as_u64().unwrap(), r["b"].as_u64().unwrap());
                let (loser, losing) = if r["winner"] == a {
                    (b, &r["gear_b"])
                } else {
                    assert_eq!(r["winner"], b);
                    (a, &r["gear_a"])
                };
                if r["round"] == 1 {
                    first_losers.insert((table, loser));
                }
                let recovered = r["recovered"].as_i64().unwrap();
                if losing.is_null() {
                    assert_eq!(recovered, 0);
                } else {
                    let k: Kind = serde_json::from_value(losing["kind"].clone()).unwrap();
                    loot.entry(table).or_default()[k as usize] += recovered;
                }
            }
            "award" => {
                let id = r["account"].as_u64().unwrap();
                assert!(members.get_mut(&table).unwrap().remove(&id));
                assert_eq!(locks[&id].last().unwrap().1, t);
                let (ranks, cash, points) = awards.entry(table).or_default();
                assert!(ranks.insert(r["rank"].as_u64().unwrap()));
                if cfg.arena_rules == ArenaRules::Open {
                    let first_loss = first_losers.contains(&(table, id));
                    assert_eq!(first_loss, r["rank"].as_u64().unwrap() > 4);
                    assert_eq!(first_loss, r["cash_cents"] == 0);
                    if first_loss {
                        assert!(r["drop"].is_null());
                        assert!(r["material"].as_array().unwrap().iter().all(|n| *n == 0));
                    }
                }
                *cash += r["cash_cents"].as_i64().unwrap();
                for (sum, n) in points.iter_mut().zip(r["material"].as_array().unwrap()) {
                    *sum += n.as_i64().unwrap();
                }
            }
            "upgrade" | "forge" => {
                let id = r["account"].as_u64().unwrap();
                assert!(locks
                    .get(&id)
                    .is_none_or(|l| l.last().is_none_or(|&(_, end)| end <= t)));
            }
            "withdraw" => (),
            other => panic!("unknown event {other}"),
        }
    }
    for (table, (ranks, cash, points)) in awards {
        assert_eq!(ranks, (1..=8).collect());
        assert!(members[&table].is_empty());
        assert_eq!(cash, cfg.purse_cents);
        assert_eq!(points, loot.get(&table).copied().unwrap_or_default());
    }
    for line in fs::read_to_string(dir.join("trades.csv"))
        .unwrap()
        .lines()
        .skip(1)
    {
        let c: Vec<_> = line.split(',').collect();
        let t: u64 = c[0].parse().unwrap();
        if cfg.use_value_percent == 100 {
            let notional = c[2].parse::<i64>().unwrap() * c[3].parse::<i64>().unwrap();
            assert!(notional > crate::exchange::fee(notional));
        }
        for col in [4, 5] {
            let id = c[col].parse::<u64>().unwrap();
            assert!(locks
                .get(&id)
                .is_none_or(|l| !l.iter().any(|&(start, end)| start <= t && t < end)));
        }
    }
    for metric in ["upgrades", "trades_during_tables"] {
        assert!(s[metric].as_u64().unwrap() > 0);
    }
    for metric in ["tables", "retreats", "eliminations"] {
        assert!(s["ledger"][metric].as_u64().unwrap() > 0);
    }
    for entry in fs::read_dir(&dir).unwrap() {
        fs::remove_file(entry.unwrap().path()).unwrap();
    }
    fs::remove_dir(dir).unwrap();
}

#[test]
fn table_can_open_with_only_the_subsidy_in_treasury() {
    let mut cfg = config();
    cfg.entry_fee_cents = 500;
    cfg.treasury_cents = cfg.purse_cents - 8 * cfg.entry_fee_cents;
    assert!(cfg.validate().is_ok());
    let g = Gear::new(Kind::Elephant);
    let entrants: Vec<_> = (0..8).map(|i| (i, Loadout::Equipped(g))).collect();
    let mut ex = Exchange::new(
        (0..8).map(|_| Account::new(500)).collect(),
        cfg.treasury_cents,
        5,
    );
    for a in &mut ex.accounts {
        a.add(Asset::Gear(g), 1);
    }
    let mut ledger = Ledger::default();
    let table = Table::open(1, 0, &entrants, &mut ex, &cfg, &mut ledger);
    assert_eq!(table.purse, 8000);
    assert_eq!(ledger.entry_fees, 4000);
    assert_eq!(ex.treasury, 0);
    assert!(ex.accounts.iter().all(|a| a.cash == 0));
    cfg.entry_fee_cents = 1001;
    assert!(cfg.validate().is_err());
}

#[test]
fn forged_gear_preserves_material_mass_and_matures_before_use() {
    let mut cfg = config();
    let g = Gear::new(Kind::Tiger);
    let mat = Asset::Material(g.kind);
    let mut ex = Exchange::new(vec![Account::new(150)], 0, 5);
    ex.accounts[0].add(mat, 8);
    assert!(!ex.forge(0, 0, g.kind, &cfg));
    cfg.allow_forging = true;
    ex.accounts[0].unlock = 3;
    assert!(!ex.forge(0, 2, g.kind, &cfg));
    assert_eq!(ex.accounts[0].qty(mat), 8);
    assert!(ex.forge(0, 3, g.kind, &cfg));
    assert_eq!(ex.accounts[0].qty(mat), 0);
    assert_eq!(ex.accounts[0].qty(Asset::Gear(g)) * g.points(), 8);
    assert_eq!(
        (ex.accounts[0].cash, ex.treasury, ex.forge_fees),
        (0, 150, 150)
    );
    ex.accounts[0].mature(7);
    assert_eq!(ex.accounts[0].ready_gear(g), 0);
    ex.accounts[0].mature(8);
    assert_eq!(ex.accounts[0].ready_gear(g), 1);
}

#[test]
fn resale_marks_ignore_the_open_tick_and_isolated_extreme_print() {
    let cfg = config();
    let gear = Asset::Gear(Gear::new(Kind::Tiger));
    let mut ex = Exchange::new(vec![Account::new(0), Account::new(50000)], 0, 5);
    ex.accounts[0].add(gear, 11);
    for (tick, price, qty) in [(1, 250, 10), (2, 6000, 1)] {
        assert!(ex.quote(0, tick, gear, Side::Sell, price, qty));
        assert!(ex.quote(1, tick, gear, Side::Buy, price, qty));
    }
    let mark = |tick| crate::valuation::MarketMarks::new(&ex, &cfg, tick).estimate(gear);
    assert_eq!(mark(1).2, "discounted_material");
    assert_eq!(mark(2), (250, 10, "volume_weighted_median"));
    assert_eq!(mark(3), (250, 11, "volume_weighted_median"));
    assert_eq!(mark(32).2, "discounted_material");
}

#[test]
fn v10_reference_prices_wagers_and_material_costs_match_the_game_rules() {
    let old: Config = toml::from_str(include_str!("../scenarios/v9.toml")).unwrap();
    let cfg: Config = toml::from_str(include_str!("../scenarios/v10.toml")).unwrap();
    cfg.validate().unwrap();
    let c = cfg.championship.unwrap();
    let old_c = old.championship.unwrap();
    let gear = |level| Gear {
        level,
        ..Gear::new(Kind::Mouse)
    };
    let r = cfg.recipe();
    assert_eq!(
        cfg.base_prices_cents,
        old.base_prices_cents.map(|x| x * 100)
    );
    assert_eq!(c.wagers_cents, old_c.wagers_cents.map(|x| x * 100));
    let entry = |stake| crate::championship::Entry {
        gear: Loadout::Equipped(gear(3)),
        permanent: false,
        stake,
    };
    assert_eq!(
        c.odds(entry(50000), entry(200000), Kind::Mouse, 0.35),
        old_c.odds(entry(500), entry(2000), Kind::Mouse, 0.35)
    );
    assert_eq!(
        (0..7).map(|l| r.copies(gear(l))).collect::<Vec<_>>(),
        [1, 1, 2, 5, 9, 12, 16]
    );
    for l in 0..100 {
        assert_eq!(r.invested(l + 1) - r.invested(l), r.copies(gear(l)));
    }
    assert_eq!(r.invested(6), 31);
    assert_eq!(cfg.upgrade_charge(gear(5)), 7500);
    assert_eq!(c.bind_fee(gear(6)), 650000);
    assert_eq!(
        (0..5)
            .map(|rank| c.drops(1199, 2400).count(rank))
            .collect::<Vec<_>>(),
        [1, 1, 1, 1, 0]
    );
    assert_eq!(
        (0..5)
            .map(|rank| c.drops(1200, 2400).count(rank))
            .collect::<Vec<_>>(),
        [2, 1, 1, 1, 0]
    );
    assert_eq!(old_c.drops(1200, 2400).total(), 10);
}

#[test]
fn closing_value_uses_observed_turnover_and_each_funded_bid_only_once() {
    let mut cfg: Config = toml::from_str(include_str!("../scenarios/v10.toml")).unwrap();
    cfg.ticks = 700;
    let asset = Asset::Gear(Gear::new(Kind::Tiger));
    let cold = Asset::Gear(Gear::new(Kind::Lion));
    let mut ex = Exchange::new((0..3).map(|_| Account::new(100000)).collect(), 0, 0);
    ex.accounts[0].add(asset, 40);
    ex.accounts[0].add(cold, 2);
    assert!(ex.quote(0, 130, asset, Side::Sell, 303, 10));
    assert!(ex.quote(1, 130, asset, Side::Buy, 303, 10));
    assert!(ex.quote(0, 697, asset, Side::Sell, 600, 6)); // escrow also belongs to the owner
    assert!(ex.quote(2, 698, asset, Side::Buy, 400, 5));
    assert!(ex.quote(1, 698, asset, Side::Buy, 201, 3));
    assert_eq!(
        crate::valuation::MarketMarks::new(&ex, &cfg, 700).estimate(asset),
        (303, 10, "history_median")
    );
    let marks = crate::valuation::closing_marks(&ex, &cfg);
    let m = &marks[&asset];
    assert_eq!(
        (
            m.stock,
            m.recent_units,
            m.history_units,
            m.history_price,
            m.bid_units
        ),
        (40, 0, 10, 303, 8)
    );
    assert_eq!(m.bid_proceeds, 5 * 302 + 3 * 200);
    assert_eq!(m.holding(0, 30), (10 * 302 + 5 * 302 + 3 * 200) * 30 / 40);
    assert_eq!(m.holding(1, 10), (10 * 302 + 5 * 302) * 10 / 40); // excludes its own bid
    assert_eq!(marks[&cold].holding(0, 2), 0);
    assert!(ex.quote(2, 699, cold, Side::Buy, 502, 1));
    let depth_only = crate::valuation::closing_marks(&ex, &cfg);
    assert_eq!(depth_only[&cold].holding(0, 2), 501);
}

#[test]
fn a_recent_price_spike_reprices_only_the_quantity_that_traded() {
    let mut cfg: Config = toml::from_str(include_str!("../scenarios/v10.toml")).unwrap();
    cfg.ticks = 700;
    let g = Asset::Gear(Gear::new(Kind::Lion));
    let mut ex = Exchange::new(vec![Account::new(100000), Account::new(100000)], 0, 0);
    ex.accounts[0].add(g, 100);
    for (tick, price, qty) in [(200, 3, 90), (690, 501, 10)] {
        assert!(ex.quote(0, tick, g, Side::Sell, price, qty));
        assert!(ex.quote(1, tick, g, Side::Buy, price, qty));
    }
    let marks = crate::valuation::closing_marks(&ex, &cfg);
    let m = &marks[&g];
    assert_eq!((m.recent_price, m.history_price), (501, 3));
    assert_eq!(m.holding(1, 100), 10 * 500 + 90 * 2);
}

#[test]
fn owners_cannot_mark_to_their_own_bid_but_can_use_the_next_external_bid() {
    let cfg: Config = toml::from_str(include_str!("../scenarios/v10.toml")).unwrap();
    let g = Asset::Gear(Gear::new(Kind::Lion));
    let mut ex = Exchange::new(vec![Account::new(100000), Account::new(100000)], 0, 0);
    ex.accounts[0].add(g, 4);
    assert!(ex.quote(0, 2, g, Side::Buy, 1000, 5));
    assert!(ex.quote(1, 2, g, Side::Buy, 200, 2));
    let marks = crate::valuation::closing_marks(&ex, &cfg);
    assert_eq!(marks[&g].holding(0, 4), 2 * 199);
}

#[test]
fn live_order_counts_distinguish_price_quantity_and_own_liquidity() {
    use crate::adaptive::View;
    let g = Asset::Gear(Gear::new(Kind::Mouse));
    let mut ex = Exchange::new((0..5).map(|_| Account::new(30000)).collect(), 0, 0);
    ex.adaptive = true;
    for (id, price, qty) in [(0, 1010, 1), (1, 950, 1), (2, 950, 2), (3, 100, 50)] {
        assert!(ex.quote(id, 0, g, Side::Buy, price, qty));
    }
    let view = View::read(&ex, 0, g, 1000);
    assert_eq!(
        (view.bids.best, view.bids.orders, view.bids.units),
        (Some(950), 3, 53)
    );
    assert_eq!((view.bids.near_orders, view.bids.near_units), (2, 3));
    ex.cancel(1, g, 0);
    ex.accounts[4].add(g, 2);
    ex.quote(4, 1, g, Side::Sell, 950, 2);
    let next = View::read(&ex, 4, g, 1000);
    assert_eq!(
        (next.bids.best, next.bids.near_orders, next.bids.near_units),
        (Some(950), 1, 1)
    );
    assert!(ex.accounts[4].last_ask_fill.is_empty()); // Hitting a bid is not a fast passive fill.
}

#[test]
fn fast_passive_sale_guides_only_the_same_sellers_next_matching_item() {
    use crate::adaptive::View;
    let g = Asset::Gear(Gear::new(Kind::Mouse));
    let mut ex = Exchange::new((0..3).map(|_| Account::new(5000)).collect(), 0, 0);
    ex.adaptive = true;
    ex.accounts[0].add(g, 3);
    ex.quote(0, 1, g, Side::Sell, 1000, 1);
    ex.quote(1, 2, g, Side::Buy, 1000, 1);
    let view = View::read(&ex, 0, g, 1000);
    let ask = view.ask(&ex.accounts[0], g, 3, 1000, 4000);
    assert_eq!(ask, 1050);
    assert_eq!(view.ask(&ex.accounts[1], g, 3, 1000, 4000), 1000);
    assert_eq!(
        view.ask(&ex.accounts[0], Asset::Material(Kind::Mouse), 3, 1000, 4000),
        1000
    );
    assert_eq!(view.ask(&ex.accounts[0], g, 3, 1000, 6000), 1000);
    assert_eq!(view.ask(&ex.accounts[0], g, 27, 1000, 4000), 1000);
    ex.quote(0, 3, g, Side::Sell, ask, 1);
    ex.quote(0, 4, g, Side::Sell, ask, 1);
    assert_eq!(ex.accounts[0].orders[&(g, Side::Sell)].posted, 3);
    assert!(view.ask(&ex.accounts[0], g, 6, 1000, 4000) < ask);
    ex.quote(2, 8, g, Side::Buy, ask, 1);
    assert_eq!(ex.quote_stats.raised_units_filled, 1);
    assert_eq!(view.ask(&ex.accounts[0], g, 9, 1000, 4000), 1000);
}

#[test]
fn drop_values_follow_settled_rewards_and_allow_different_memories() {
    use crate::adaptive::DropHistory;
    let mut history = DropHistory::default();
    let bids = [1000, 0, 1000, 1000, 1000];
    assert_eq!(history.values(bids), [800., 800.]);
    history.observe([100; 5]);
    let equal = history.values(bids);
    assert!(equal.iter().all(|v| (v - 800.).abs() < 1e-9));
    history.observe([100, 300, 100, 100, 100]);
    let [fast, slow] = history.values(bids);
    assert!(fast < slow && slow < 800.);
    history.observe([200, 325, 200, 200, 200]);
    assert!(history.values(bids)[0] > fast);
}

#[test]
fn planner_compares_all_ready_recipes_to_keeping_or_selling_the_inputs() {
    use crate::{
        planner::{choose, Craft},
        use_value::History,
    };
    let mut cfg: Config = toml::from_str(include_str!("../scenarios/v6.toml")).unwrap();
    cfg.valuation_min_units = 1;
    let tick = cfg.ticks - 1;
    let mouse = Gear::new(Kind::Mouse);
    let asset = Asset::Gear(mouse);
    let output = Asset::Gear(Gear { level: 1, ..mouse });
    let mut ex = Exchange::new((0..4).map(|_| Account::new(20_000)).collect(), 0, 5);
    ex.accounts[0].add(asset, 2);
    ex.accounts[0].add(Asset::Gear(Gear::new(Kind::Elephant)), 2);
    ex.accounts[1].add(output, 1);
    assert!(ex.quote(1, tick - 1, output, Side::Sell, 1800, 1));
    assert!(ex.quote(2, tick - 1, output, Side::Buy, 1800, 1));
    let p = History::default().prices(&BTreeMap::new(), tick, &cfg, &ex);
    let decision = |ex: &Exchange| choose(&ex.accounts[0], &ex.books, &p, &cfg, tick);
    let upgrade = Some(Craft::Upgrade(mouse, Some(mouse)));
    assert_eq!(decision(&ex), upgrade);
    // Its own bid cannot be cashed in. One external bid for one unit cannot
    // be counted twice when feeding two identical pieces.
    assert!(ex.quote(0, tick, asset, Side::Buy, 2000, 1));
    assert!(ex.quote(3, tick, asset, Side::Buy, 950, 1));
    assert_eq!(decision(&ex), upgrade);
    assert!(ex.quote(3, tick, asset, Side::Buy, 950, 2));
    assert_eq!(decision(&ex), None);
    ex.cancel(3, asset, tick);
    ex.accounts[0].record_purchase(mouse, tick + 5, 1);
    assert_eq!(decision(&ex), None);
}

#[test]
fn planner_charges_the_fee_and_values_refunded_same_kind_material() {
    use crate::{
        planner::{choose, Craft},
        use_value::History,
    };
    let mut cfg: Config = toml::from_str(include_str!("../scenarios/v6.toml")).unwrap();
    cfg.valuation_min_units = 1;
    let tick = cfg.ticks - 1;
    let worn = Gear {
        durability: 1,
        ..Gear::new(Kind::Tiger)
    };
    let spare = Gear::new(Kind::Tiger);
    let mat = Asset::Material(Kind::Tiger);
    let mut ex = Exchange::new((0..3).map(|_| Account::new(20_000)).collect(), 0, 0);
    ex.accounts[0].add(Asset::Gear(worn), 1);
    ex.accounts[0].add(Asset::Gear(spare), 1);
    ex.accounts[1].add(mat, 1);
    assert!(ex.quote(1, tick - 1, mat, Side::Sell, 180, 1));
    assert!(ex.quote(2, tick - 1, mat, Side::Buy, 180, 1));
    let p = History::default().prices(&BTreeMap::new(), tick, &cfg, &ex);
    // Output 450 + six returned points at 180, inputs 225 + 900 and a fee of 150.
    assert_eq!(
        choose(&ex.accounts[0], &ex.books, &p, &cfg, tick),
        Some(Craft::Upgrade(worn, Some(spare)))
    );
    cfg.upgrade_fee_cents = 405;
    assert_eq!(choose(&ex.accounts[0], &ex.books, &p, &cfg, tick), None);
}

#[test]
fn planner_values_a_playable_upgrade_only_while_a_future_seat_is_available() {
    use crate::{
        planner::{choose, Craft},
        use_value::History,
    };
    let mut cfg: Config = toml::from_str(include_str!("../scenarios/v6.toml")).unwrap();
    cfg.purse_cents = 40000;
    let g = Gear::new(Kind::Lion);
    let mut ex = Exchange::new(vec![Account::new(5000)], 0, 5);
    ex.accounts[0].add(Asset::Gear(g), 2);
    let p = History::default().prices(&BTreeMap::new(), 0, &cfg, &ex);
    assert_eq!(
        choose(&ex.accounts[0], &ex.books, &p, &cfg, 0),
        Some(Craft::Upgrade(g, Some(g)))
    );
    assert_eq!(
        choose(
            &ex.accounts[0],
            &ex.books,
            &p,
            &cfg,
            cfg.ticks - cfg.lock_ticks
        ),
        None
    );
}

#[test]
fn mixed_planner_season_reconciles() {
    let mut cfg: Config = toml::from_str(include_str!("../scenarios/v6.toml")).unwrap();
    cfg.players = 80;
    replay_season(cfg);
}
