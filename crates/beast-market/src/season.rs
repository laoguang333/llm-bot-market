use crate::{
    arena::{event, Ledger, Table},
    bots,
    championship::Entry,
    exchange::{fee, Exchange},
    model::*,
};
use anyhow::{ensure, Result};
use bot_api::Side;
use rand::{seq::SliceRandom, Rng, SeedableRng};
use rand_chacha::ChaCha8Rng;
use serde_json::{json, Value};
use std::{
    collections::BTreeMap,
    fs::{self, File},
    io::{BufWriter, Write},
    path::Path,
};

// The season assigns identities independently of market or arena randomness.
// The bot itself receives only its account, public observations and game rules.
fn planner_cohort(use_value: &[bool], cfg: &Config) -> Vec<bool> {
    let mut selected = vec![false; use_value.len()];
    if cfg.planner_percent == 0 {
        return selected;
    }
    let mut ids: Vec<_> = (0..use_value.len()).filter(|&id| use_value[id]).collect();
    ids.shuffle(&mut ChaCha8Rng::seed_from_u64(cfg.seed ^ 0x7c31_ab51));
    if cfg.mirror_planners {
        ids.reverse();
    }
    let count = use_value.len() as u64 * u64::from(cfg.planner_percent) / 100;
    for &id in ids.iter().take(count as usize) {
        selected[id] = true;
    }
    selected
}

fn initial(cfg: &Config) -> (Exchange, [i64; 5], i64) {
    let mut accounts = Vec::new();
    let mut mass = [0; 5];
    for _ in 0..cfg.players {
        let mut a = Account::new(cfg.opening_cash_cents);
        for k in KINDS {
            let asset = Asset::Gear(cfg.recipe().base(k));
            a.add(asset, cfg.opening_per_kind);
            mass[k as usize] += cfg.opening_per_kind * cfg.recipe().points(asset);
            a.opening +=
                cfg.opening_per_kind * cfg.recipe().reference(asset, &cfg.base_prices_cents);
        }
        accounts.push(a);
    }
    if cfg.specialties {
        let triples: Vec<u8> = (0u8..32).filter(|n| n.count_ones() == 3).collect();
        let mut permits: Vec<_> = triples.iter().copied().cycle().take(cfg.players).collect();
        permits.shuffle(&mut ChaCha8Rng::seed_from_u64(cfg.seed ^ 0x24f2_8039));
        for (account, mask) in accounts.iter_mut().zip(permits) {
            account.specialties = mask;
        }
    }
    if let Some(c) = cfg.championship {
        let mut ids: Vec<_> = (0..accounts.len()).collect();
        ids.shuffle(&mut ChaCha8Rng::seed_from_u64(cfg.seed ^ 0xca87_0231));
        let count = (cfg.players as u64 * u64::from(c.crown_seekers_percent) / 100) as usize;
        for &id in &ids[..count] {
            accounts[id].crown_value = cfg.purse_cents as f64 * 1.5;
        }
        if c.binding_access_percent < 100 {
            ids.shuffle(&mut ChaCha8Rng::seed_from_u64(cfg.seed ^ 0xbead_1783));
            let count = (cfg.players as u64 * u64::from(c.binding_access_percent) / 100) as usize;
            for &id in &ids[count..] {
                accounts[id].may_bind = false;
            }
        }
        if let Some(option) = c.cashout {
            let mut group: Vec<_> = (0..cfg.players).collect();
            group.shuffle(&mut ChaCha8Rng::seed_from_u64(cfg.seed ^ 0xe230_12ca));
            if option.mirror {
                group.reverse();
            }
            for &id in group
                .iter()
                .take(cfg.players * usize::from(option.policy_percent) / 100)
            {
                accounts[id].plans_cashout = true;
            }
        }
    }
    if let Some(m) = cfg.market_makers {
        m.endow(cfg, &mut accounts, &mut mass);
    }
    let money = cfg.treasury_cents + accounts.iter().map(|a| a.cash).sum::<i64>();
    (
        Exchange::new(accounts, cfg.treasury_cents, cfg.purchase_delay_ticks),
        mass,
        money,
    )
}

#[cfg(test)]
#[test]
fn all_players_receive_the_same_cash_and_playable_gear() {
    let cfg: Config = toml::from_str(include_str!("../scenarios/v2.toml")).unwrap();
    let (ex, _, _) = initial(&cfg);
    assert_eq!(ex.accounts.len(), cfg.players);
    for a in &ex.accounts {
        assert_eq!(a.cash, cfg.opening_cash_cents);
        assert_eq!(a.bag.len(), KINDS.len());
        assert_eq!(a.unlock, 0);
        for kind in KINDS {
            assert_eq!(a.qty(Asset::Gear(Gear::new(kind))), cfg.opening_per_kind);
        }
    }
}

#[cfg(test)]
#[test]
fn specialty_assignment_balances_all_ten_triples_with_equal_opening_assets() {
    let cfg: Config = toml::from_str(include_str!("../scenarios/v7.toml")).unwrap();
    let (ex, _, _) = initial(&cfg);
    let mut combos = BTreeMap::new();
    for a in &ex.accounts {
        assert_eq!(a.specialties.count_ones(), 3);
        assert_eq!(a.opening, ex.accounts[0].opening);
        for k in KINDS {
            assert_eq!(a.ready_gear(Gear::new(k)), cfg.opening_per_kind);
        }
        *combos.entry(a.specialties).or_insert(0) += 1;
    }
    assert_eq!(combos.len(), 10);
    assert!(combos.values().all(|&n| n == 400));
}

fn audit(
    ex: &Exchange,
    tables: &[Table],
    l: &Ledger,
    mass: [i64; 5],
    money: i64,
    tick: u32,
) -> Result<()> {
    let mut points = [0; 5];
    let mut cash = ex.treasury;
    ensure!(cash >= 0, "negative treasury at {tick}");
    let mut expected = BTreeMap::new();
    for a in &ex.accounts {
        ensure!(
            a.cash >= 0
                && (ex.recipe == Recipe::FiveLevelTiers || a.unlock <= tick || a.orders.is_empty()),
            "wallet/lock at {tick}"
        );
        cash += a.cash;
        for (&g, record) in &a.permanent {
            ensure!(
                record.expires_at.is_none_or(|end| end > tick),
                "expired equipment at {tick}"
            );
            points[g.kind as usize] += ex.recipe.points(Asset::Gear(g));
        }
        for (&g, batches) in &a.waiting {
            let pending: i64 = batches.iter().map(|&(_, n)| n).sum();
            ensure!(
                pending <= a.owned_gear(g) && batches.front().is_some_and(|&(at, _)| at > tick),
                "equipment maturity at {tick}"
            );
        }
        for (&asset, &n) in &a.bag {
            points[asset.kind() as usize] += ex.recipe.points(asset) * n;
        }
        for (&(asset, _), o) in &a.orders {
            let bid = o.side == Side::Buy;
            *expected.entry((asset, bid, o.price)).or_insert(0) += o.qty;
            if bid {
                cash += (o.price + fee(o.price)) * o.qty
            } else {
                points[asset.kind() as usize] += ex.recipe.points(asset) * o.qty
            }
        }
    }
    for (&asset, b) in &ex.books {
        for side in [Side::Buy, Side::Sell] {
            for level in b.depth(side, usize::MAX) {
                ensure!(
                    expected.remove(&(asset, side == Side::Buy, level.price)) == Some(level.qty),
                    "book escrow mismatch at {tick}"
                );
            }
        }
    }
    ensure!(expected.is_empty(), "missing order at {tick}");
    for t in tables {
        cash += t.purse + t.stakes;
        t.inventory(&mut points);
    }
    let expected_cash = money + l.minted_cash_cents;
    ensure!(
        cash == expected_cash,
        "cash at tick {tick}: {cash} != {expected_cash}"
    );
    for i in 0..5 {
        ensure!(
            points[i]
                == mass[i] + l.minted_points[i] - l.worn_points[i] - l.expired_points[i]
                    + l.recovered_points[i]
                    - ex.upgrade_waste[i],
            "material at tick {tick}, kind {i}"
        );
    }
    Ok(())
}

fn record_upgrade(
    ex: &mut Exchange,
    id: usize,
    tick: u32,
    main: Gear,
    feed: Option<Gear>,
    cfg: &Config,
    log: Option<&mut impl Write>,
) -> Result<bool> {
    let charge = cfg.upgrade_charge(main);
    let ok = if cfg.beast_loot {
        ex.upgrade_with_copies(id, tick, main, cfg)
    } else {
        ex.upgrade(id, tick, main, feed, charge)
    };
    if ok {
        if cfg.championship.is_some_and(|c| c.plan_progression)
            && ex.accounts[id].can_equip(main.kind)
        {
            ex.accounts[id].workshop = Some((main.kind, tick + 1));
        }
        if let Some(log) = log {
            event(
                log,
                json!({"event":"upgrade","tick":tick,"account":id,"main":main,"feed":feed,"base_copies":if cfg.beast_loot {cfg.recipe().copies(main)}else{0},"fee_cents":charge}),
            )?;
        }
    }
    Ok(ok)
}
fn record_binding(
    ex: &mut Exchange,
    id: usize,
    tick: u32,
    g: Gear,
    cfg: &Config,
    log: Option<&mut impl Write>,
) -> Result<()> {
    ensure!(ex.bind(id, tick, g, cfg), "unavailable binding recipe");
    let Some(log) = log else { return Ok(()) };
    let mut row = json!({"event":"bind","account":id,"tick":tick,"gear":g,"fee_cents":cfg.championship.unwrap().bind_fee(g)});
    if let Some(end) = ex.accounts[id].permanent[&g].expires_at {
        row["expires_at"] = json!(end);
    }
    event(log, row)
}

pub fn run(cfg: &Config, dir: &Path, audit_mode: bool) -> Result<Value> {
    cfg.validate()?;
    fs::create_dir_all(dir)?;
    let file = |name: &str| -> Result<_> { Ok(BufWriter::new(File::create(dir.join(name))?)) };
    let detail = |name: &str| audit_mode.then(|| file(name)).transpose();
    let mut log = detail("events.jsonl")?;
    let mut books = detail("books.csv")?;
    if let Some(books) = &mut books {
        write!(books,"tick,asset,best_bid,best_ask,bid_qty,ask_qty,buy_units,sell_units,bought_on_arrival,sold_on_arrival")?;
        if cfg.adaptive_market {
            write!(books, ",bid_orders,ask_orders")?;
        }
        if cfg.recipe() == Recipe::FiveLevelTiers {
            write!(books, ",buy20_max_fee_cents")?;
        }
        if cfg.observe_block_orders {
            write!(books, ",best_ask_qty,block_requests,block_depth,block_marketable,block_got20,ioc_requests,ioc_got20,ioc_exact20,ioc_exact20_filled")?;
        }
        writeln!(books)?;
    }
    let (mut ex, mass, money) = initial(cfg);
    ex.adaptive = cfg.adaptive_market;
    ex.two_sided = cfg.two_sided_quotes;
    ex.observe_blocks = cfg.observe_block_orders;
    ex.competitors = cfg.players;
    ex.recipe = cfg.recipe();
    ex.base_prices = cfg.base_prices_cents;
    ex.trace_routes = audit_mode && cfg.championship.is_some();
    ex.record_flow = audit_mode;
    ex.baskets = (audit_mode && cfg.observe_procurement).then(Default::default);
    if ex.adaptive {
        let mut traits = ChaCha8Rng::seed_from_u64(cfg.seed ^ 0x8a11_246f);
        for a in &mut ex.accounts {
            a.patience = traits.gen_range(0.0..1.0);
        }
    }
    let mut bots_rng = ChaCha8Rng::seed_from_u64(cfg.seed);
    let mut arena_rng = ChaCha8Rng::seed_from_u64(cfg.seed ^ 0xdb21_783a);
    let mut tables: Vec<Table> = Vec::new();
    let mut l = Ledger::default();
    let mut order: Vec<_> = (0..cfg.players).collect();
    let mut use_value = vec![false; cfg.players];
    let count = (cfg.players as u64 * u64::from(cfg.use_value_percent) / 100) as usize;
    use_value[..count].fill(true);
    if count > 0 && count < cfg.players {
        use_value.shuffle(&mut ChaCha8Rng::seed_from_u64(cfg.seed ^ 0x429f_87ca));
    }
    let planners = planner_cohort(&use_value, cfg);
    if cfg.equipment_planner_percent > 0 {
        let mut ids: Vec<_> = (0..cfg.players).filter(|&i| use_value[i]).collect();
        ids.shuffle(&mut ChaCha8Rng::seed_from_u64(cfg.seed ^ 0x2ecb_f006));
        let n = cfg.players as u64 * u64::from(cfg.equipment_planner_percent) / 100;
        for &id in &ids[..n as usize] {
            ex.accounts[id].equipment_planner = true;
        }
    }
    if cfg.procurement_percent > 0 {
        let mut ids: Vec<_> = (0..cfg.players)
            .filter(|&id| ex.accounts[id].equipment_planner)
            .collect();
        ids.shuffle(&mut ChaCha8Rng::seed_from_u64(cfg.seed ^ 0x3267_a196));
        let count = cfg.players as u64 * u64::from(cfg.procurement_percent) / 100;
        for &id in ids.iter().take(count as usize) {
            ex.accounts[id].procurement = true;
        }
    }
    let mut market_access = vec![true; cfg.players];
    if cfg.market_access_percent < 100 {
        let count = (cfg.players as u64 * u64::from(cfg.market_access_percent) / 100) as usize;
        market_access[count..].fill(false);
        market_access.shuffle(&mut ChaCha8Rng::seed_from_u64(cfg.seed ^ 0x34a5_c984));
    }
    let open = cfg.arena_rules == ArenaRules::Open;
    let mut overlap = 0usize;
    let mut history = crate::use_value::History::default();
    // Strategies use recent prints and the last fill even for dormant books.
    // Compact once per window, keeping one last print when the window is empty.
    let window = cfg.valuation_history_ticks.max(cfg.valuation_ticks).max(8);
    for tick in 0..=cfg.ticks {
        if !audit_mode && tick > window && tick % window == 0 {
            for book in ex.books.values_mut() {
                let end = book.tape.partition_point(|t| t.tick < tick - window);
                book.tape
                    .drain(..end.min(book.tape.len().saturating_sub(1)));
            }
        }
        if tick % 120 == 0 && cfg.championship.and_then(|c| c.cashout).is_some() {
            ex.fight_history.decay();
        }
        if cfg.beast_loot {
            ex.harvest_history.observe(l.produced_units, l.duels);
        }
        if ex.adaptive {
            ex.drop_history.observe(l.drops_by_kind);
        }
        for account in &mut ex.accounts {
            account.mature(tick);
            if account
                .match_purchase
                .is_some_and(|(_, _, expires)| tick > expires)
            {
                account.match_purchase = None;
            }
        }
        let mut i = 0;
        while i < tables.len() {
            if tick == tables[i].unlock {
                tables.swap_remove(i).finish(
                    tick,
                    &mut ex,
                    &mut l,
                    &mut arena_rng,
                    log.as_mut(),
                )?;
            } else {
                tables[i].advance(tick, &mut ex, &mut l, &mut arena_rng, log.as_mut())?;
                i += 1;
            }
        }
        for (id, gear, record) in ex.expire_bindings(tick) {
            let points = ex.recipe.points(Asset::Gear(gear));
            l.expired_points[gear.kind as usize] += points;
            l.expired_equipment += 1;
            if let Some(log) = &mut log {
                event(
                    log,
                    json!({"event":"equipment_expired","account":id,"tick":tick,
                "gear":gear,"starts":record.starts,"crowns":record.crowns,"destroyed_points":points}),
                )?;
            }
        }
        if tick < cfg.ticks {
            if let Some(m) = cfg.market_makers {
                m.quote(&mut ex, tick, 0);
            }
            order.shuffle(&mut bots_rng);
            let prices =
                (open || count > 0).then(|| history.prices(&l.public_loadouts, tick, cfg, &ex));
            let delivery = prices.as_ref().and_then(|p| p.at_delivery(tick, cfg));
            if cfg.adaptive_market && tick + 1 == cfg.ticks {
                if let Some(p) = &prices {
                    p.cancel_stale_at_close(&mut ex, &use_value);
                }
            }
            if tick <= cfg.ticks - cfg.lock_ticks {
                let mut applications = Vec::with_capacity(8);
                let mut public_stakes = 0;
                let mut seats = 0i64;
                for &id in &order {
                    if ex.treasury < cfg.table_subsidy() {
                        break;
                    }
                    if ex.accounts[id].unlock > tick {
                        continue;
                    }
                    if let Some((kind, at)) = ex.accounts[id].workshop {
                        if tick >= at && !ex.accounts[id].procurement {
                            ex.accounts[id].workshop = None;
                            let p = prices
                                .as_ref()
                                .expect("workshop uses public championship estimates");
                            if let Some(g) = p
                                .binding_choice(&ex.accounts[id], &ex, tick, cfg)
                                .filter(|g| g.kind == kind)
                            {
                                record_binding(&mut ex, id, tick, g, cfg, log.as_mut())?;
                            } else if let Some(g) =
                                p.workshop_upgrade(&ex.accounts[id], &ex, cfg, kind)
                            {
                                if record_upgrade(&mut ex, id, tick, g, None, cfg, log.as_mut())? {
                                    continue;
                                }
                            }
                        }
                    }
                    let mut entry_value = None;
                    let mut choice = match prices.as_ref().filter(|_| open || use_value[id]) {
                        Some(p) if cfg.championship.is_some() => p.championship_entry(
                            &ex.accounts[id],
                            &ex,
                            cfg,
                            &mut bots_rng,
                            &mut entry_value,
                        ),
                        Some(p) => p
                            .entry(&ex.accounts[id], &ex, cfg, &mut bots_rng)
                            .map(Entry::from),
                        None => bots::entry(id, tick, &ex, cfg, &l.field, &mut bots_rng)
                            .map(Loadout::Equipped)
                            .map(Entry::from),
                    };
                    if ex.accounts[id].procurement {
                        let due = ex.accounts[id].workshop.is_some_and(|(_, at)| tick >= at);
                        if choice.is_some() || due {
                            let p = prices.as_ref().unwrap();
                            if due {
                                ex.accounts[id].workshop = None;
                            }
                            // Reuse the selected loadout until a purchase, reservation,
                            // binding or failed upgrade can change its value.
                            let mut recheck = due || ex.accounts[id].workshop.is_some();
                            match p.prepare_entry(
                                delivery.as_ref().unwrap_or(p),
                                id,
                                &mut ex,
                                cfg,
                                market_access[id],
                                entry_value,
                            ) {
                                crate::use_value::Preparation::Wait => continue,
                                crate::use_value::Preparation::Upgrade(main) => {
                                    recheck = true;
                                    if record_upgrade(
                                        &mut ex,
                                        id,
                                        tick,
                                        main,
                                        None,
                                        cfg,
                                        log.as_mut(),
                                    )? {
                                        continue;
                                    }
                                }
                                crate::use_value::Preparation::Recheck => recheck = true,
                                crate::use_value::Preparation::Enter => {}
                            }
                            if due && ex.accounts[id].workshop.is_none() {
                                if let Some(g) = p.binding_choice(&ex.accounts[id], &ex, tick, cfg)
                                {
                                    record_binding(&mut ex, id, tick, g, cfg, log.as_mut())?;
                                }
                            }
                            if recheck && choice.is_some() {
                                let a = &ex.accounts[id];
                                choice = Some(
                                    p.owned_entry_except(
                                        a,
                                        &ex,
                                        cfg,
                                        a.workshop.map(|(kind, _)| kind),
                                    )
                                    .0,
                                );
                            }
                        }
                    }
                    if let Some(g) = choice {
                        applications.push((id, g));
                        if applications.len() == 8 {
                            let mut t = Table::open(
                                l.tables + 1,
                                tick,
                                &applications,
                                &mut ex,
                                cfg,
                                &mut l,
                            );
                            if cfg.championship.and_then(|c| c.cashout).is_some() {
                                let p = prices.as_ref().unwrap();
                                t.opening_forecast = Some(std::array::from_fn(|i| {
                                    p.opening_forecast(applications[i].1)
                                }));
                            }
                            public_stakes += t.stakes;
                            seats += 8;
                            if let Some(log) = &mut log {
                                let players: Vec<_> =
                                    applications.iter().map(|(id, e)| (id, e.gear)).collect();
                                let mut row = json!({"event":"open","tick":tick,"table":t.id,"unlock":t.unlock,"players":players});
                                if cfg.championship.is_some() {
                                    row["entries"] = json!(applications);
                                    row["wind"] = json!(t.wind);
                                    row["stakes_cents"] = json!(t.stakes);
                                    row["purse_cents"] = json!(t.purse);
                                }
                                event(log, row)?;
                            }

                            tables.push(t);
                            applications.clear();
                        }
                    }
                }
                if seats > 0 && cfg.championship.is_some() {
                    ex.mean_stake = (4 * ex.mean_stake + public_stakes / seats) / 5;
                }
            }
            if let Some(m) = cfg.market_makers {
                m.quote(&mut ex, tick, 1);
            }
            let before = ex.trades;
            for &id in &order {
                if ex.accounts[id].unlock > tick {
                    continue;
                }
                if bots_rng.gen_ratio(1, 9) && ex.accounts[id].workshop.is_none() {
                    use crate::planner::Craft;
                    let p = prices.as_ref();
                    let binding = if cfg.championship.is_some() {
                        p.and_then(|p| p.binding_choice(&ex.accounts[id], &ex, tick, cfg))
                    } else {
                        None
                    };
                    let choice = if let Some(g) = binding {
                        record_binding(&mut ex, id, tick, g, cfg, log.as_mut())?;
                        None
                    } else if let Some(main) =
                        p.and_then(|p| p.project_upgrade(&ex.accounts[id], &ex, cfg))
                    {
                        Some(Craft::Upgrade(main, None))
                    } else if planners[id] {
                        crate::planner::choose(&ex.accounts[id], &ex.books, p.unwrap(), cfg, tick)
                    } else if cfg.championship.is_some_and(|c| c.plan_progression) {
                        None
                    } else if let Some(k) = bots::forge_choice(&ex.accounts[id], cfg) {
                        p.is_none_or(|p| p.forge_ok(k, tick, cfg))
                            .then_some(Craft::Forge(k))
                    } else {
                        bots::upgrade_choice(id, &ex, cfg)
                            .filter(|&(g, feed)| p.is_none_or(|p| p.upgrade_ok(g, feed, tick, cfg)))
                            .map(|(g, feed)| Craft::Upgrade(g, feed))
                    };
                    match choice {
                        Some(Craft::Forge(kind)) if ex.forge(id, tick, kind, cfg) => {
                            l.forged += 1;
                            if let Some(log) = &mut log {
                                event(
                                    log,
                                    json!({"event":"forge","tick":tick,"account":id,"kind":kind,"fee_cents":cfg.upgrade_fee_cents}),
                                )?;
                            }
                        }
                        Some(Craft::Upgrade(main, feed)) => {
                            record_upgrade(&mut ex, id, tick, main, feed, cfg, log.as_mut())?;
                        }
                        _ => {}
                    }
                }
                if !market_access[id] {
                    continue;
                }
                match prices.as_ref().filter(|_| use_value[id]) {
                    Some(p) => p.trade(
                        delivery.as_ref().unwrap_or(p),
                        id,
                        tick,
                        &mut ex,
                        cfg,
                        &mut bots_rng,
                    ),
                    None => bots::trade(id, tick, &mut ex, cfg, &mut bots_rng),
                }
            }
            if !tables.is_empty() {
                overlap += ex.trades - before;
            }
            if let Some(books) = &mut books {
                ex.record_books(tick, books)?;
            }
        }
        if audit_mode {
            audit(&ex, &tables, &l, mass, money, tick)?;
            l.audits += 1;
        }
    }
    if let Some(mut log) = log {
        log.flush()?;
    }
    if let Some(mut books) = books {
        books.flush()?;
    }
    ensure!(tables.is_empty(), "unfinished tables");
    ensure!(
        l.produced_units == l.extracted_units,
        "unsettled equipment drops"
    );
    let closing =
        (cfg.valuation_history_ticks > 0).then(|| crate::valuation::closing_marks(&ex, cfg));
    if let Some(study) = &ex.baskets {
        study.write(&ex.accounts, cfg.ticks, &mut file("advance-bids.csv")?)?;
        study.write_goals(cfg.ticks, &mut file("procurement-goals.csv")?)?;
    }
    for id in 0..ex.accounts.len() {
        ex.cancel_all(id, cfg.ticks);
    }
    audit(&ex, &tables, &l, mass, money, cfg.ticks)?;
    l.audits += 1;
    ensure!(
        ex.treasury
            == cfg.treasury_cents
                + ex.fees
                + ex.upgrade_fees
                + ex.forge_fees
                + ex.binding_fees
                + l.entry_fees
                - (l.base_prizes - l.minted_cash_cents),
        "treasury reconciliation"
    );
    ensure!(
        l.minted_cash_cents == if open { l.base_prizes } else { 0 },
        "prize issuance reconciliation"
    );
    ensure!(
        l.staked_cents == l.distributed_stakes,
        "stake reconciliation"
    );
    if audit_mode {
        let mut trades = file("trades.csv")?;
        writeln!(trades, "tick,asset,price_cents,qty,taker,maker,side")?;
        let mut tape: Vec<_> = ex
            .books
            .iter()
            .flat_map(|(asset, b)| b.tape.iter().map(move |t| (t.tick, *asset, t)))
            .collect();
        tape.sort_by_key(|(tick, _, _)| *tick);
        for (_, asset, t) in &tape {
            writeln!(
                trades,
                "{},{},{},{},{},{},{:?}",
                t.tick,
                asset.label(),
                t.price,
                t.qty,
                t.taker,
                t.maker,
                t.aggressor
            )?;
        }
        trades.flush()?;
    }

    let mut prices = BTreeMap::new();
    let mut items: Vec<Asset> = ex.books.keys().copied().collect();
    for a in &ex.accounts {
        items.extend(a.bag.keys().copied());
    }
    items.sort_unstable();
    items.dedup();
    let legacy_marks = closing
        .is_none()
        .then(|| crate::valuation::MarketMarks::new(&ex, cfg, cfg.ticks));
    let mut valuations = detail("valuations.csv")?;
    let extra = if closing.is_some() {
        ",recent_unit_cents,history_unit_cents,history_units,stock_units,bid_units,bid_proceeds_cents"
    } else {
        ""
    };
    if let Some(valuations) = &mut valuations {
        writeln!(valuations, "asset,unit_cents,recent_units,method{extra}")?;
    }
    for asset in items {
        if let Some(closing_marks) = &closing {
            let pool = &closing_marks[&asset];
            let unit = pool.unit();
            let Some(valuations) = &mut valuations else {
                continue;
            };
            writeln!(
                valuations,
                "{},{unit},{},{},{},{},{},{},{},{}",
                asset.label(),
                pool.recent_units,
                pool.method,
                pool.recent_price,
                pool.history_price,
                pool.history_units,
                pool.stock,
                pool.bid_units,
                pool.bid_proceeds
            )?;
        } else {
            let (price, volume, method) = legacy_marks.as_ref().unwrap().estimate(asset);
            prices.insert(asset, price);
            if let Some(valuations) = &mut valuations {
                writeln!(valuations, "{},{price},{volume},{method}", asset.label())?;
            }
        }
    }
    if let Some(mut valuations) = valuations {
        valuations.flush()?;
    }
    let mut ranking = Vec::new();
    if audit_mode && cfg.championship.is_some() {
        let mut flows = file("routes-by-kind.csv")?;
        writeln!(flows, "kind,policy,bought,used,fielded")?;
        for k in KINDS {
            for (i, policy) in ["all", "project"].into_iter().enumerate() {
                let mut sum = crate::routes::Flow::default();
                for a in &ex.accounts {
                    let f = a.routes[i].by_kind[k as usize];
                    sum.bought += f.bought;
                    sum.used += f.used;
                    sum.fielded += f.fielded;
                }
                writeln!(
                    flows,
                    "{k:?},{policy},{},{},{}",
                    sum.bought, sum.used, sum.fielded
                )?;
            }
        }
        flows.flush()?;
        let mut route_file = file("routes.csv")?;
        writeln!(route_file,"account,policy,cheap_bought,used_base,fielded,first_species,example_kind,level,permanent,first_buy_tick,last_buy_tick,min_price_cents,max_price_cents,upgrade_tick,entry_tick")?;
        for (id, a) in ex.accounts.iter().enumerate() {
            for (name, r) in ["all", "project"].into_iter().zip(&a.routes) {
                if r.buys == 0 {
                    continue;
                }
                write!(
                    route_file,
                    "{id},{name},{},{},{},{}",
                    r.buys, r.used_base, r.fielded, r.first_species
                )?;
                if let Some((g, entry, bound, o)) = r.example {
                    writeln!(
                        route_file,
                        ",{:?},{},{bound},{},{},{},{},{},{entry}",
                        g.kind,
                        g.level,
                        o.first_buy,
                        o.last_buy,
                        o.min_price,
                        o.max_price,
                        o.last_upgrade
                    )?;
                } else {
                    writeln!(route_file, ",,,,,,,,,")?;
                }
            }
        }
        route_file.flush()?;
        let timed = cfg
            .championship
            .is_some_and(|c| c.equipment_lifetime_ticks.is_some());
        let mut bound = file(if timed {
            "bound-equipment.csv"
        } else {
            "permanent.csv"
        })?;
        write!(
            bound,
            "account,kind,level,durability_at_binding,starts,crowns"
        )?;
        if timed {
            write!(bound, ",expires_at")?;
        }
        writeln!(bound)?;
        for (id, a) in ex.accounts.iter().enumerate() {
            for (g, record) in &a.permanent {
                write!(
                    bound,
                    "{id},{:?},{},{},{},{}",
                    g.kind, g.level, g.durability, record.starts, record.crowns
                )?;
                if let Some(end) = record.expires_at {
                    write!(bound, ",{end}")?;
                }
                writeln!(bound)?;
            }
        }
        bound.flush()?;
    }
    let mut holdings = detail("holdings.csv")?;
    if let Some(holdings) = &mut holdings {
        writeln!(
            holdings,
            "account,asset,quantity,unit_cents,value_cents,ready_qty,waiting_qty"
        )?;
    }

    for (id, a) in ex.accounts.iter().enumerate() {
        let mut inventory = 0;
        for (asset, n) in &a.bag {
            let value = closing
                .as_ref()
                .map_or_else(|| prices[asset] * n, |v| v[asset].holding(id, *n));
            inventory += value;
            let Some(holdings) = &mut holdings else {
                continue;
            };
            let ready = match *asset {
                Asset::Gear(g) => a.ready_gear(g),
                Asset::Material(_) => *n,
            };
            writeln!(
                holdings,
                "{id},{},{n},{},{},{ready},{}",
                asset.label(),
                value / n,
                value,
                n - ready
            )?;
        }
        if id < cfg.players {
            ranking.push((std::cmp::Reverse(a.cash + inventory), id, inventory));
        }
    }
    if let Some(m) = cfg.market_makers.filter(|_| audit_mode) {
        let mut dealers = file("dealers.csv")?;
        writeln!(dealers, "account,asset,opening_cash_cents,opening_units,cash_cents,units,closing_net_unit_cents,active_vs_hold_cents,buys,sells")?;
        for (offset, a) in ex.accounts[cfg.players..].iter().enumerate() {
            let id = cfg.players + offset;
            let kind = KINDS[offset / usize::from(m.per_kind)];
            let asset = Asset::Gear(cfg.recipe().base(kind));
            let units = a.qty(asset);
            let mark = &closing.as_ref().expect("dealer closing marks")[&asset];
            let value = |n| mark.holding(id, n);
            let pnl = a.cash - m.cash_cents + value(units) - value(m.inventory);
            writeln!(
                dealers,
                "{id},{},{},{},{},{units},{},{pnl},{},{}",
                asset.label(),
                m.cash_cents,
                m.inventory,
                a.cash,
                value(100) / 100,
                a.stats.buys,
                a.stats.sells
            )?;
        }
        dealers.flush()?;
    }
    ranking.sort_unstable();
    if let Some(mut holdings) = holdings {
        holdings.flush()?;
    }
    let mut accounts = file("accounts.csv")?;
    let cashout_columns = if cfg.championship.and_then(|c| c.cashout).is_some() {
        ",plans_cashout,cashout_cents"
    } else {
        ""
    };
    writeln!(accounts,"rank,account,opening_cents,cash_cents,inventory_cents,assets_cents,change_cents,buys,sells,upgrades,starts,retreats,eliminations,bound_crowns,prize_cents,loot_points,drops,entry_fees_cents,forges,forge_fees_cents,strategy,equip_mask,market_access,staked_cents,binding_fees_cents,crown_seeker,permanent_count,binding_access,equipment_planner,match_buys,match_uses,procurement,partial_purchases{cashout_columns}")?;
    for (i, &(std::cmp::Reverse(total), id, inv)) in ranking.iter().enumerate() {
        let a = &ex.accounts[id];
        let s = &a.stats;
        write!(
            accounts,
            "{},{id},{},{},{inv},{total},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{}",
            i + 1,
            a.opening,
            a.cash,
            total - a.opening,
            s.buys,
            s.sells,
            s.upgrades,
            s.starts,
            s.retreats,
            s.eliminations,
            s.crowns,
            s.prize_cents,
            s.loot_points,
            s.drops,
            i64::from(s.starts) * cfg.entry_fee_cents,
            s.forges,
            i64::from(s.forges) * cfg.upgrade_fee_cents,
            if planners[id] {
                "craft_planner"
            } else if use_value[id] {
                "use_value"
            } else {
                "reference"
            },
            a.specialties,
            market_access[id], s.staked, s.bind_fees, a.crown_value > 0., a.permanent.len(),a.may_bind
        )?;
        write!(
            accounts,
            ",{},{},{},{},{}",
            a.equipment_planner, a.match_buys, a.match_uses, a.procurement, a.partial_purchases
        )?;
        if !cashout_columns.is_empty() {
            write!(accounts, ",{},{}", a.plans_cashout, s.cashout)?;
        }
        writeln!(accounts)?;
    }
    accounts.flush()?;
    let (std::cmp::Reverse(best), winner, _) = ranking[0];
    let mut report = json!({"config":cfg,"ledger":l,"initial_cash_with_treasury_cents":money,"initial_material_points":mass,
        "treasury_cents":ex.treasury,"trade_fees_cents":ex.fees,"upgrade_fees_cents":ex.upgrade_fees,"forge_fees_cents":ex.forge_fees,"binding_fees_cents":ex.binding_fees,"upgrade_wear_points":ex.upgrade_waste,
        "trades":ex.trades,"trades_during_tables":overlap,"participants":ex.accounts.iter().filter(|a|a.stats.starts>0).count(),
        "upgrades":ex.accounts.iter().map(|a|u64::from(a.stats.upgrades)).sum::<u64>(),"winner":winner,"winner_assets_cents":best});
    if cfg.championship.is_some() {
        report["upgrade_purchase_seller_cents"] = json!(ex.project_seller_receipts);
    }
    if cfg.observe_block_orders {
        report["last_multi_seller_ioc20"] = json!(ex.last_sweep20);
    }
    if cfg.adaptive_market {
        report["adaptive_quotes"] = serde_json::to_value(ex.quote_stats)?;
    }
    fs::write(
        dir.join("summary.json"),
        serde_json::to_vec_pretty(&report)?,
    )?;
    Ok(report)
}
