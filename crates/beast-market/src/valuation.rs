use crate::{
    exchange::{fee, Exchange},
    model::*,
};
use bot_api::Side;
use std::collections::BTreeMap;

#[derive(Clone, Copy, Default)]
struct Prints {
    price: Option<i64>,
    volume: i64,
}
fn prints(ex: &Exchange, asset: Asset, tick: u32, window: u32, minimum: i64) -> Prints {
    let mut prices = Vec::new();
    if let Some(book) = ex.books.get(&asset) {
        prices.extend(
            book.tape
                .iter()
                .rev()
                .skip_while(|t| t.tick >= tick)
                .take_while(|t| t.tick >= tick.saturating_sub(window))
                .map(|t| (t.price, t.qty)),
        );
    }
    let volume = prices.iter().map(|(_, n)| n).sum();
    let price = if volume >= minimum {
        weighted_price(&mut prices, volume / 2 + volume % 2)
    } else {
        None
    };
    Prints { price, volume }
}
// Find the first price crossing the target volume. Partition by the median
// print so each pass discards at least half the rows, even with equal prices.
fn weighted_price(mut rows: &mut [(i64, i64)], mut target: i64) -> Option<i64> {
    while !rows.is_empty() {
        let (left, pivot, right) = rows.select_nth_unstable_by_key(rows.len() / 2, |r| r.0);
        let before = left.iter().map(|r| r.1).sum::<i64>();
        if target <= before {
            rows = left;
        } else if target <= before + pivot.1 {
            return Some(pivot.0);
        } else {
            target -= before + pivot.1;
            rows = right;
        }
    }
    None
}

#[test]
fn weighted_selection_matches_sorted_volume_with_ties_and_blocks() {
    let mut rows = [(9, 2), (1, 1), (7, 12), (3, 6), (9, 5), (7, 1), (4, 3)];
    let mut sorted = rows;
    sorted.sort_unstable();
    let mut target = 0;
    for (price, qty) in sorted {
        for _ in 0..qty {
            target += 1;
            rows.rotate_left(1);
            assert_eq!(weighted_price(&mut rows, target), Some(price));
        }
    }
}

/// Public marks use only trades from completed ticks.
#[derive(Clone)]
pub struct MarketMarks {
    observed: BTreeMap<Asset, (Prints, &'static str)>,
    recipe: Recipe,
    base_prices: [i64; 5],
}
impl MarketMarks {
    pub fn new(ex: &Exchange, cfg: &Config, tick: u32) -> Self {
        let observed = ex
            .books
            .keys()
            .map(|&asset| {
                let short = prints(
                    ex,
                    asset,
                    tick,
                    cfg.valuation_ticks,
                    cfg.valuation_min_units,
                );
                let result =
                    if short.price.is_none() && cfg.valuation_history_ticks > cfg.valuation_ticks {
                        let long = prints(
                            ex,
                            asset,
                            tick,
                            cfg.valuation_history_ticks,
                            cfg.valuation_min_units,
                        );
                        if long.price.is_some() {
                            (long, "history_median")
                        } else {
                            (short, "discounted_material")
                        }
                    } else {
                        (short, "volume_weighted_median")
                    };
                (asset, result)
            })
            .collect();
        Self {
            observed,
            recipe: cfg.recipe(),
            base_prices: cfg.base_prices_cents,
        }
    }
    pub fn estimate(&self, asset: Asset) -> (i64, i64, &'static str) {
        if !self.recipe.tradable(asset) {
            return (0, 0, "personal_equipment");
        }
        let (sample, method) = self.observed.get(&asset).copied().unwrap_or_default();
        if let Some(price) = sample.price {
            return (price, sample.volume, method);
        }
        let base = self.recipe.base(asset.kind());
        let reference = self
            .observed
            .get(&Asset::Gear(base))
            .and_then(|(s, _)| s.price)
            .unwrap_or(self.base_prices[asset.kind() as usize]);
        (
            reference * self.recipe.points(asset) * 3 / (self.recipe.points(Asset::Gear(base)) * 4),
            sample.volume,
            "discounted_material",
        )
    }
}

// Share one market-wide volume budget among all owners of an exact SKU.
// Closing bids are captured while still funded. They cover only excess stock.
#[derive(Default)]
pub struct ClosingMark {
    pub stock: i64,
    pub recent_units: i64,
    pub recent_price: i64,
    pub history_units: i64,
    pub history_price: i64,
    pub method: &'static str,
    pub bid_units: i64,
    pub bid_proceeds: i64,
    history_value: i128,
    own_bid_discount: BTreeMap<usize, i64>,
}
impl ClosingMark {
    fn pooled_value(&self) -> i128 {
        self.history_value + i128::from(self.bid_proceeds)
    }
    pub fn unit(&self) -> i64 {
        (self.pooled_value() / i128::from(self.stock.max(1))) as i64
    }
    pub fn holding(&self, id: usize, qty: i64) -> i64 {
        let external =
            self.pooled_value() - i128::from(*self.own_bid_discount.get(&id).unwrap_or(&0));
        (external * i128::from(qty) / i128::from(self.stock.max(1))) as i64
    }
}
pub fn closing_marks(ex: &Exchange, cfg: &Config) -> BTreeMap<Asset, ClosingMark> {
    let mut marks: BTreeMap<Asset, ClosingMark> = ex
        .books
        .keys()
        .map(|&k| (k, ClosingMark::default()))
        .collect();
    let mut bids: BTreeMap<Asset, Vec<_>> = BTreeMap::new();
    for (id, a) in ex.accounts.iter().enumerate() {
        for (&asset, &qty) in &a.bag {
            marks.entry(asset).or_default().stock += qty;
        }
        for (&(asset, _), o) in &a.orders {
            match o.side {
                Side::Buy => bids.entry(asset).or_default().push((
                    std::cmp::Reverse(o.price),
                    o.id,
                    id,
                    o.qty,
                )),
                Side::Sell => marks.entry(asset).or_default().stock += o.qty,
            }
        }
    }
    for (&asset, mark) in &mut marks {
        if !cfg.recipe().tradable(asset) {
            mark.method = "personal_equipment";
            continue;
        }
        let long = prints(
            ex,
            asset,
            cfg.ticks,
            cfg.valuation_history_ticks,
            cfg.valuation_min_units,
        );
        let short = prints(
            ex,
            asset,
            cfg.ticks,
            cfg.valuation_ticks,
            cfg.valuation_min_units,
        );
        let price = short.price.or(long.price);
        mark.recent_units = short.volume;
        mark.recent_price = short.price.unwrap_or(0);
        mark.history_price = long.price.unwrap_or(0);
        mark.history_units = long.volume;
        let covered = if price.is_some() {
            long.volume.min(mark.stock)
        } else {
            0
        };
        // A small burst of higher trades only reprices the quantity it supported.
        let recent_qty = if short.price.is_some() {
            covered.min(short.volume)
        } else {
            0
        };
        let older_price = mark.history_price.min(price.unwrap_or(0));
        mark.history_value = i128::from(recent_qty)
            * i128::from(mark.recent_price - fee(mark.recent_price))
            + i128::from(covered - recent_qty) * i128::from(older_price - fee(older_price));
        let mut left = mark.stock - covered;
        if let Some(orders) = bids.get_mut(&asset) {
            orders.sort_unstable();
            let mut covered_by_bid = BTreeMap::new();
            for &(std::cmp::Reverse(bid), _, id, qty) in orders.iter() {
                if left == 0 {
                    break;
                }
                let take = left.min(qty);
                let gross = price.map_or(bid, |p| p.min(bid));
                let proceeds = (gross - fee(gross)) * take;
                mark.bid_units += take;
                mark.bid_proceeds += proceeds;
                *mark.own_bid_discount.entry(id).or_default() += proceeds;
                covered_by_bid.insert(id, take);
                left -= take;
            }
            // Everyone receives their stock fraction of the *external* ladder.
            // A holder's own top bid can be replaced by the next funded outside order.
            if left == 0 && mark.bid_units > 0 {
                let mut beyond = mark.bid_units;
                let rest: Vec<_> = orders
                    .iter()
                    .filter_map(|&(std::cmp::Reverse(bid), _, id, qty)| {
                        let skip = qty.min(beyond);
                        beyond -= skip;
                        let gross = price.map_or(bid, |p| p.min(bid));
                        (qty > skip).then_some((id, qty - skip, gross - fee(gross)))
                    })
                    .collect();
                for (owner, discount) in &mut mark.own_bid_discount {
                    let mut missing = covered_by_bid[owner];
                    for &(id, qty, net) in &rest {
                        if missing == 0 {
                            break;
                        }
                        if id != *owner {
                            let take = missing.min(qty);
                            *discount -= take * net;
                            missing -= take;
                        }
                    }
                }
            }
        }
        mark.method = if short.price.is_some() {
            "recent_median_depth"
        } else if long.price.is_some() {
            "history_median_depth"
        } else if mark.bid_units > 0 {
            "bid_depth_only"
        } else {
            "no_supported_exit"
        };
    }
    marks
}
