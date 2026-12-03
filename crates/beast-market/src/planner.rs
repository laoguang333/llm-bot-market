use crate::{exchange::fee, model::*, use_value::Prices};
use bot_api::Side;
use market::book::StockMarket;
use std::collections::BTreeMap;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Craft {
    Forge(Kind),
    Upgrade(Gear, Option<Gear>),
}

struct Market<'a> {
    account: &'a Account,
    books: &'a BTreeMap<Asset, StockMarket>,
    prices: &'a Prices,
}

impl Market<'_> {
    // Keeping inputs preserves the option to sell them. Credit only external
    // bid quantity actually on the book above the mark, after fees.
    fn keep_value(&self, asset: Asset, qty: i64) -> i64 {
        if qty == 0 {
            return 0;
        }
        let mark = self.prices.mark(asset);
        let mut value = mark * qty;
        let Some(book) = self.books.get(&asset) else {
            return value;
        };
        if book
            .best(Side::Buy)
            .is_none_or(|price| price - fee(price) <= mark)
        {
            return value;
        }
        let own_bid = self
            .account
            .orders
            .get(&asset)
            .filter(|o| o.side == Side::Buy);
        let mut left = qty;
        for (price, depth, _) in book.price_levels(Side::Buy).rev() {
            let premium = price - fee(price) - mark;
            if premium <= 0 {
                break;
            }
            let own = own_bid.filter(|o| o.price == price).map_or(0, |o| o.qty);
            let take = left.min(depth - own);
            value += take * premium;
            left -= take;
            if left == 0 {
                break;
            }
        }
        value
    }
}

struct Piece {
    gear: Gear,
    count: i64,
    keep: i64,
    play: f64,
}

// The ordinary bot applies for a seat with probability 1/4 per idle tick.
fn chance_to_play(ready: u32, last_open: u32) -> f64 {
    if ready > last_open {
        return 0.;
    }
    let attempts = (last_open - ready).min(16) + 1;
    1. - 0.75_f64.powi(attempts as i32)
}

pub fn choose(
    a: &Account,
    books: &BTreeMap<Asset, StockMarket>,
    prices: &Prices,
    cfg: &Config,
    tick: u32,
) -> Option<Craft> {
    let charge = cfg.upgrade_fee_cents;
    if a.cash < charge {
        return None;
    }
    let market = Market {
        account: a,
        books,
        prices,
    };
    let last_open = cfg.ticks - cfg.lock_ticks;
    let use_upgrade = chance_to_play(tick + 1, last_open);
    let use_forge = chance_to_play(tick + cfg.purchase_delay_ticks.max(1), last_open);
    let mut ready: Vec<_> = a
        .bag
        .keys()
        .filter_map(|&asset| {
            let Asset::Gear(gear) = asset else {
                return None;
            };
            let count = a.ready_gear(gear);
            if count == 0 {
                return None;
            }
            let keep = market.keep_value(asset, 1);
            Some(Piece {
                gear,
                count,
                keep,
                play: prices.play_premium(gear, keep, a, cfg),
            })
        })
        .collect();
    // After spending up to two pieces, the first surviving option is the best alternative.
    ready.sort_by(|x, y| y.play.total_cmp(&x.play));
    let before = ready.first().map_or(0., |p| p.play);
    let mut best_gain = 0.;
    let mut best = None;
    let mut consider = |craft, gain| {
        if gain > best_gain {
            best_gain = gain;
            best = Some(craft);
        }
    };
    if cfg.allow_forging {
        for k in KINDS {
            let gear = Gear::new(k);
            let material = Asset::Material(k);
            if a.qty(material) < gear.points() {
                continue;
            }
            let output = prices.mark(Asset::Gear(gear));
            let cost = market.keep_value(material, gear.points()) + charge;
            let play_gain = (prices.play_premium(gear, output, a, cfg) - before).max(0.);
            consider(
                Craft::Forge(k),
                (output - cost) as f64 + use_forge * play_gain,
            );
        }
    }
    for main in &ready {
        let g = main.gear;
        let upgraded = Gear {
            level: g.level + 1,
            ..g
        };
        let material = Asset::Material(g.kind);
        let output = prices.mark(Asset::Gear(upgraded));
        let new_play = prices.play_premium(upgraded, output, a, cfg);
        if cfg.beast_loot {
            let fee = cfg.upgrade_charge(g);
            if fee > a.cash || !a.can_feed_copies(g, cfg.recipe()) {
                continue;
            }
            let base = Gear::new(g.kind);
            let copies = cfg.recipe().copies(g);
            let consumed = |gear| i64::from(gear == g) + i64::from(gear == base) * copies;
            let inputs = if g == base {
                market.keep_value(Asset::Gear(base), copies + 1)
            } else {
                main.keep + market.keep_value(Asset::Gear(base), copies)
            };
            let remaining = ready
                .iter()
                .find(|p| p.count > consumed(p.gear))
                .map_or(0., |p| p.play);
            consider(
                Craft::Upgrade(g, None),
                (output - inputs - fee) as f64 + use_upgrade * (remaining.max(new_play) - before),
            );
            continue;
        }
        let evaluate = |feed: Option<&Piece>| {
            let loose = g.points() - feed.map_or(0, |s| s.gear.points());
            if loose > a.qty(material) {
                return None;
            }
            // Negative loose means the recipe returns change. Value proceeds at the
            // observed mark and inputs at the better of their mark and external bids.
            let material_cost = if loose < 0 {
                loose * prices.mark(material)
            } else {
                market.keep_value(material, loose)
            };
            let pieces_cost = match feed {
                Some(s) if s.gear == g => market.keep_value(Asset::Gear(g), 2),
                Some(s) => main.keep + s.keep,
                None => main.keep,
            };
            let cost = pieces_cost + material_cost + charge;
            let remaining = ready
                .iter()
                .find(|p| {
                    let spent =
                        i64::from(p.gear == g) + i64::from(feed.is_some_and(|s| s.gear == p.gear));
                    p.count > spent
                })
                .map_or(0., |p| p.play);
            let play_gain = remaining.max(new_play) - before;
            Some((output - cost) as f64 + use_upgrade * play_gain)
        };
        if let Some(gain) = evaluate(None) {
            consider(Craft::Upgrade(g, None), gain);
        }
        for feed in ready
            .iter()
            .filter(|s| s.gear.kind == g.kind && (s.gear != g || s.count >= 2))
        {
            if let Some(gain) = evaluate(Some(feed)) {
                consider(Craft::Upgrade(g, Some(feed.gear)), gain);
            }
        }
    }
    best
}
