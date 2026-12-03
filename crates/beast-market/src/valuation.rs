use crate::{exchange::Exchange, model::*};
use std::collections::BTreeMap;

/// Marks from the tape available at observation time, including volume for thin items.
#[derive(Clone)]
pub struct MarketMarks(BTreeMap<Asset, (Option<i64>, i64)>, Recipe);

impl MarketMarks {
    pub fn new(ex: &Exchange, cfg: &Config, tick: u32) -> Self {
        Self(
            ex.books
                .keys()
                .map(|&asset| (asset, recent(asset, ex, cfg, tick)))
                .collect(),
            cfg.recipe(),
        )
    }

    pub fn estimate(&self, asset: Asset) -> (i64, i64, &'static str) {
        let (price, volume) = self.0.get(&asset).copied().unwrap_or_default();
        if let Some(price) = price {
            return (price, volume, "volume_weighted_median");
        }
        let base = Gear::new(asset.kind());
        let reference = self
            .0
            .get(&Asset::Gear(base))
            .and_then(|(price, _)| *price)
            .unwrap_or(asset.kind().base_price());
        (
            reference * self.1.points(asset) * 3 / (base.points() * 4),
            volume,
            "discounted_material",
        )
    }
}
fn recent(asset: Asset, ex: &Exchange, cfg: &Config, tick: u32) -> (Option<i64>, i64) {
    let mut prices = Vec::new();
    if let Some(b) = ex.books.get(&asset) {
        let start = tick.saturating_sub(cfg.valuation_ticks);
        for t in b
            .tape
            .iter()
            .rev()
            .skip_while(|t| t.tick >= tick)
            .take_while(|t| t.tick >= start)
        {
            prices.push((t.price, t.qty));
        }
    }
    let n: i64 = prices.iter().map(|v| v.1).sum();
    if n < cfg.valuation_min_units {
        return (None, n);
    }
    prices.sort_unstable();
    let mut seen = 0;
    (
        prices
            .into_iter()
            .find(|(_, q)| {
                seen += q;
                seen >= n.div_euclid(2) + n % 2
            })
            .map(|(p, _)| p),
        n,
    )
}
