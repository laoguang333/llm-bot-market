use crate::{arena::probability, exchange::Exchange, model::*};
use bot_api::Side;
use rand::{
    seq::{IteratorRandom, SliceRandom},
    Rng,
};

// Benchmark players observe their own free inventory, public prints/book, and published bouts.
fn mark(ex: &Exchange, asset: Asset) -> i64 {
    ex.books
        .get(&asset)
        .filter(|b| !b.tape.is_empty())
        .map_or(ex.reference(asset), |b| b.last)
}

pub fn entry(
    id: usize,
    tick: u32,
    ex: &Exchange,
    cfg: &Config,
    field: &[u32; 5],
    rng: &mut impl Rng,
) -> Option<Gear> {
    let a = &ex.accounts[id];
    if tick < a.unlock || a.cash < cfg.entry_fee_cents || !rng.gen_ratio(1, 4) {
        return None;
    }
    let bonus = if cfg.leopard_event(tick) {
        cfg.featured_level_bonus
    } else {
        0.
    };
    let total: f64 = field.iter().map(|&n| f64::from(n) + 1.).sum();
    let mut best_score = 0.;
    let mut choice = None;
    for asset in a.bag.keys() {
        let Asset::Gear(g) = *asset else { continue };
        if !a.can_equip(g.kind) || a.ready_gear(g) == 0 {
            continue;
        }
        let p: f64 = KINDS
            .into_iter()
            .zip(field)
            .map(|(k, &n)| probability(g, Gear::new(k), bonus) * (f64::from(n) + 1.) / total)
            .sum();
        let expected_cash = cfg.purse_at(tick) as f64 * (0.04 + 0.36 * p.powi(3) + 0.18 * p);
        let wear = mark(ex, *asset) as f64 / f64::from(g.durability);
        let score = expected_cash - cfg.entry_fee_cents as f64 - wear * 1.24;
        if score > best_score {
            best_score = score;
            choice = Some(g);
        }
    }
    choice
}

pub fn withdraw(
    id: usize,
    loadout: Loadout,
    field: &[Loadout],
    table: &crate::arena::Table,
    ex: &Exchange,
) -> bool {
    if !table.beast_loot {
        match loadout {
            Loadout::Unarmed => return false,
            Loadout::Equipped(g) if g.durability == 0 => return true,
            _ => {}
        }
    }
    let win = (field
        .iter()
        .map(|&other| table.odds(loadout, other))
        .sum::<f64>()
        - 0.5)
        / (field.len() - 1) as f64;
    let loot_value: i64 = KINDS
        .into_iter()
        .zip(&table.pool)
        .map(|(k, &n)| n * mark(ex, Asset::Material(k)))
        .sum();
    // Expected final payout share above the rank secured by withdrawing now.
    let [first, second, third, fourth, ..] = table.rules.shares();
    let final_gain = (first - second) as f64 / 100.;
    let final_share = second as f64 / 100. + final_gain * win;
    if table.beast_loot {
        let (cargo, opponent) = table.cargo_outlook(id, crate::adaptive::cargo_prices(ex));
        let purse = table.purse as f64 / 100.;
        let wear = |already: u32| match loadout {
            Loadout::Equipped(g) if g.durability > already => {
                let left = g.durability - already;
                mark(ex, Asset::Gear(g)) as f64 / f64::from(g.durability)
                    * (win + (1. - win) * f64::from(left.min(2)))
            }
            _ => 0.,
        };
        let final_value = |bag: f64, target: f64, damage: u32| {
            second as f64 * purse + win * (final_gain * 100. * purse + bag + target) - wear(damage)
        };
        if field.len() == 2 {
            return final_value(cargo, opponent, 0) < second as f64 * purse + cargo;
        }
        let floor = if field.len() == 3 { third } else { fourth };
        let bye = if field.len() == 3 { 1. / 3. } else { 0. };
        let finalist = |bag: f64, damage: u32| {
            (second as f64 * purse + bag).max(final_value(bag, opponent * 2., damage))
        };
        let loss = if field.len() == 3 {
            third as f64
        } else {
            (third + fourth) as f64 / 2.
        };
        let play = bye * finalist(cargo, 0)
            + (1. - bye)
                * (win * finalist(cargo + opponent, 1) + (1. - win) * loss * purse - wear(0));
        return play < floor as f64 * purse + cargo;
    }
    let Loadout::Equipped(g) = loadout else {
        unreachable!()
    };
    let gain = match field.len() {
        4 => {
            win * final_share + (1. - win) * ((third + fourth) as f64 / 200.) - fourth as f64 / 100.
        }
        3 => (1. / 3. + 2. * win / 3.) * (final_share - third as f64 / 100.),
        _ => final_gain * win,
    };
    let drop_gain = if field.len() == 4 && table.rules == ArenaRules::Open {
        let bids = crate::adaptive::drop_bids(ex);
        let mean_bid = if ex.adaptive {
            crate::adaptive::expected_drop(ex.drop_history.values(bids), ex.accounts[id].patience)
        } else {
            bids.into_iter().sum::<i64>() as f64 / KINDS.len() as f64
        };
        (0.5 + 0.5 * win) * mean_bid
    } else {
        0.
    };
    let benefit = gain * (table.purse + loot_value) as f64 + drop_gain;
    let exposure = mark(ex, Asset::Gear(g)) as f64 / f64::from(g.durability) * (2. - win);
    benefit < exposure * 1.14
}

pub fn upgrade_choice(id: usize, ex: &Exchange, cfg: &Config) -> Option<(Gear, Option<Gear>)> {
    let a = &ex.accounts[id];
    let gear: Vec<_> = a
        .bag
        .keys()
        .filter_map(|asset| match asset {
            Asset::Gear(g) if a.ready_gear(*g) > 0 => Some(*g),
            _ => None,
        })
        .collect();
    for &main in gear.iter().rev() {
        if cfg.beast_loot {
            if a.can_equip(main.kind)
                && a.cash >= cfg.upgrade_charge(main)
                && a.can_feed_copies(main, cfg.recipe())
            {
                return Some((main, None));
            }
            continue;
        }
        let loose = a.qty(Asset::Material(main.kind));
        if loose >= main.points() {
            return Some((main, None));
        }
        let spare = gear.iter().copied().find(|&s| {
            s.kind == main.kind
                && s.level <= main.level
                && (s != main || a.ready_gear(s) >= 2)
                && loose + s.points() >= main.points()
        });
        if spare.is_some() {
            return Some((main, spare));
        }
    }
    None
}

pub fn forge_choice(a: &Account, cfg: &Config) -> Option<Kind> {
    if !cfg.allow_forging || a.cash < cfg.upgrade_fee_cents {
        return None;
    }
    KINDS.into_iter().find(|&k| {
        let base = Gear::new(k);
        if a.qty(Asset::Material(k)) < base.points() {
            return false;
        }
        let free: i64 = a
            .bag
            .iter()
            .filter_map(|(s, n)| match s {
                Asset::Gear(g) if g.kind == k => Some(i64::from(g.durability) * n),
                _ => None,
            })
            .sum();
        let offered: i64 = a
            .orders
            .iter()
            .filter_map(|((s, _), o)| match s {
                Asset::Gear(g) if g.kind == k && o.side == Side::Sell => {
                    Some(i64::from(g.durability) * o.qty)
                }
                _ => None,
            })
            .sum();
        free + offered < i64::from(DURABILITY)
    })
}

pub fn trade(id: usize, tick: u32, ex: &mut Exchange, cfg: &Config, rng: &mut impl Rng) {
    let a = &ex.accounts[id];
    if !a.bag.is_empty() && rng.gen_ratio(1, 4) {
        let offer = if ex.recipe == Recipe::FiveLevelTiers {
            a.bag
                .iter()
                .filter(|(asset, _)| ex.recipe.tradable(**asset))
                .choose(rng)
        } else {
            a.bag.iter().nth(rng.gen_range(0..a.bag.len()))
        };
        let Some((&asset, &qty)) = offer else { return };
        let floor = ex.reference(asset) * 77 / 100;
        let price = ex
            .best(asset, Side::Buy)
            .filter(|&p| p >= floor)
            .unwrap_or_else(|| mark(ex, asset) * rng.gen_range(95..=108) / 100);
        ex.quote(
            id,
            tick,
            asset,
            Side::Sell,
            price.max(1),
            qty.min(if matches!(asset, Asset::Material(_)) {
                4
            } else {
                1
            }),
        );
        return;
    }
    let kind = *KINDS.choose(rng).unwrap();
    // A player can bid on any listed upgrade level, including scarce used gear.
    let listed = if rng.gen_ratio(1, 6) {
        let first = Asset::Gear(Gear {
            kind,
            level: 0,
            durability: 1,
        });
        let mut choice = None;
        let mut quotes = 0;
        for (&a, book) in ex.books.range(first..) {
            if !matches!(a, Asset::Gear(g) if g.kind==kind) {
                break;
            }
            if book
                .best(Side::Sell)
                .is_some_and(|p| p < ex.accounts[id].cash && p <= ex.reference(a) * 6 / 5)
            {
                quotes += 1;
                if rng.gen_ratio(1, quotes) {
                    choice = Some(a);
                }
            }
        }
        choice
    } else {
        None
    };
    let asset = if let Some(a) = listed {
        a
    } else if cfg.recipe() == Recipe::FiveLevelTiers {
        Asset::Gear(cfg.recipe().base(kind))
    } else if !cfg.beast_loot && rng.gen_ratio(1, 9) {
        Asset::Material(kind)
    } else if rng.gen_ratio(1, 5) {
        Asset::Gear(Gear {
            kind,
            level: rng.gen_range(0..=1),
            durability: rng.gen_range(1..=DURABILITY),
        })
    } else {
        Asset::Gear(Gear::new(kind))
    };
    let limit = ex.reference(asset) * rng.gen_range(90..=120) / 100;
    let price = ex
        .best(asset, Side::Sell)
        .filter(|&p| p <= limit)
        .unwrap_or(limit);
    ex.quote(id, tick, asset, Side::Buy, price.max(1), 1);
}
