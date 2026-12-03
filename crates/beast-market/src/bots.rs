use crate::{arena::probability, exchange::Exchange, model::*};
use bot_api::Side;
use rand::{seq::SliceRandom, Rng};

// Benchmark players observe their own free inventory, public prints/book, and published bouts.
fn mark(ex: &Exchange, asset: Asset) -> i64 {
    ex.books
        .get(&asset)
        .filter(|b| !b.tape.is_empty())
        .map_or(asset.reference(), |b| b.last)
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
    if tick < a.unlock || (id < cfg.dealers && id != 0) || id % 13 == 12 {
        return None;
    }
    if !rng.gen_ratio(1, if id < cfg.dealers { 12 } else { 4 }) {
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
        let p: f64 = KINDS
            .into_iter()
            .zip(field)
            .map(|(k, &n)| probability(g, Gear::new(k), bonus) * (f64::from(n) + 1.) / total)
            .sum();
        let expected_cash = cfg.purse_cents as f64 * (0.04 + 0.36 * p.powi(3) + 0.18 * p);
        let wear = mark(ex, *asset) as f64 / f64::from(g.durability);
        let score = expected_cash - wear * (0.8 + (id % 5) as f64 * 0.22);
        if score > best_score {
            best_score = score;
            choice = Some(g);
        }
    }
    choice
}

pub fn withdraw(
    id: usize,
    g: Gear,
    field: &[Gear],
    bonus: f64,
    purse: i64,
    pool: &[i64; 5],
    ex: &Exchange,
) -> bool {
    if g.durability == 0 {
        return true;
    }
    let win = (field
        .iter()
        .map(|&other| probability(g, other, bonus))
        .sum::<f64>()
        - 0.5)
        / (field.len() - 1) as f64;
    let loot_value: i64 = KINDS
        .into_iter()
        .zip(pool)
        .map(|(k, &n)| n * mark(ex, Asset::Material(k)))
        .sum();
    // Expected final payout share above the rank secured by withdrawing now.
    let final_share = 0.24 + 0.16 * win;
    let gain = match field.len() {
        4 => win * final_share + (1. - win) * 0.12 - 0.08,
        3 => (1. / 3. + 2. * win / 3.) * (final_share - 0.16),
        _ => 0.16 * win,
    };
    let benefit = gain * (purse + loot_value) as f64;
    let exposure = mark(ex, Asset::Gear(g)) as f64 / f64::from(g.durability) * (2. - win);
    benefit < exposure * (0.45 + (id % 7) as f64 * 0.23)
}

pub fn upgrade_choice(id: usize, ex: &Exchange) -> Option<(Gear, Option<Gear>)> {
    let a = &ex.accounts[id];
    let gear: Vec<_> = a
        .bag
        .keys()
        .filter_map(|asset| match asset {
            Asset::Gear(g) => Some(*g),
            _ => None,
        })
        .collect();
    for &main in gear.iter().rev() {
        let loose = a.qty(Asset::Material(main.kind));
        if loose >= main.points() {
            return Some((main, None));
        }
        let spare = gear.iter().copied().find(|&s| {
            s.kind == main.kind
                && s.level <= main.level
                && (s != main || a.qty(Asset::Gear(s)) >= 2)
                && loose + s.points() >= main.points()
        });
        if spare.is_some() {
            return Some((main, spare));
        }
    }
    None
}

pub fn trade(id: usize, tick: u32, ex: &mut Exchange, cfg: &Config, rng: &mut impl Rng) {
    if id < cfg.dealers {
        // Post supply in each base item. Other dealers periodically bid for returned equipment.
        for (j, k) in KINDS.into_iter().enumerate() {
            let asset = Asset::Gear(Gear::new(k));
            let price =
                k.base_price() * (93 + ((tick / 7 + id as u32 * 3 + j as u32) % 15) as i64) / 100;
            let free = ex.accounts[id].qty(asset);
            if (id + j + tick as usize / 9).is_multiple_of(4) {
                ex.quote(id, tick, asset, Side::Buy, price * 9 / 10, 32);
            } else if free > 0 {
                ex.quote(id, tick, asset, Side::Sell, price, free.min(180));
            }
        }
        let k = *KINDS.choose(rng).unwrap();
        let asset = if rng.gen_bool(0.5) {
            Asset::Material(k)
        } else {
            Asset::Gear(Gear {
                kind: k,
                level: 0,
                durability: rng.gen_range(1..DURABILITY),
            })
        };
        let mid = asset.reference();
        if ex.accounts[id].qty(asset) > 5 {
            ex.quote(id, tick, asset, Side::Sell, mid, 5);
        } else {
            ex.quote(id, tick, asset, Side::Buy, (mid * 4 / 5).max(1), 8);
        }
        return;
    }
    let a = &ex.accounts[id];
    if !a.bag.is_empty() && rng.gen_ratio(1, if id % 13 == 12 { 2 } else { 4 }) {
        let (asset, qty) = a
            .bag
            .iter()
            .nth(rng.gen_range(0..a.bag.len()))
            .map(|(&k, &n)| (k, n))
            .unwrap();
        let floor = asset.reference() * if id % 13 == 12 { 96 } else { 77 } / 100;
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
    let kind = if rng.gen_ratio(1, 3) {
        KINDS[id % KINDS.len()]
    } else {
        *KINDS.choose(rng).unwrap()
    };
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
                .is_some_and(|p| p < ex.accounts[id].cash && p <= a.reference() * 6 / 5)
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
    } else if rng.gen_ratio(1, 9) {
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
    let limit = asset.reference() * rng.gen_range(90..=120) / 100;
    let price = ex
        .best(asset, Side::Sell)
        .filter(|&p| p <= limit)
        .unwrap_or(limit);
    ex.quote(id, tick, asset, Side::Buy, price.max(1), 1);
}
