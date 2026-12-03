use crate::{
    exchange::{fee, Exchange},
    model::*,
};
use bot_api::Side;
use serde::{Deserialize, Serialize};

#[derive(Clone, Copy, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Settings {
    pub per_kind: u8,
    pub lot: i64,
    pub inventory: i64,
    pub cash_cents: i64,
    #[serde(default = "initial_half_spread")]
    pub min_half_spread_bps: u16,
}

fn initial_half_spread() -> u16 {
    250
}

impl Settings {
    pub fn endow(self, cfg: &Config, accounts: &mut Vec<Account>, mass: &mut [i64; 5]) {
        for kind in KINDS {
            let asset = Asset::Gear(cfg.recipe().base(kind));
            for _ in 0..self.per_kind {
                let mut account = Account::new(self.cash_cents);
                account.add(asset, self.inventory);
                account.opening +=
                    self.inventory * cfg.recipe().reference(asset, &cfg.base_prices_cents);
                accounts.push(account);
                mass[kind as usize] += self.inventory * cfg.recipe().points(asset);
            }
        }
    }

    pub fn quote(self, ex: &mut Exchange, tick: u32, phase: usize) {
        for kind in KINDS {
            let gear = ex.recipe.base(kind);
            let asset = Asset::Gear(gear);
            let anchor = ex
                .books
                .get(&asset)
                .filter(|b| !b.tape.is_empty())
                .map_or_else(|| ex.reference(asset), |b| b.mark.max(1));
            for offset in 0..usize::from(self.per_kind) {
                // Rotate the ties in scheduling. Existing quotes keep their FIFO position.
                let lane = (offset + tick as usize + phase) % usize::from(self.per_kind);
                let id = ex.competitors + kind as usize * usize::from(self.per_kind) + lane;
                let a = &ex.accounts[id];
                let stock = a.owned_gear(gear);
                let imbalance =
                    ((self.inventory - stock) as f64 / self.inventory as f64).clamp(-1., 1.);
                let center = anchor as f64 * (1. + 0.15 * imbalance);
                let half_spread = f64::from(self.min_half_spread_bps) / 10_000.
                    * (1. + lane as f64 / f64::from(self.per_kind));
                let mut bid = (center * (1. - half_spread)).floor() as i64;
                if let Some(ask) = ex.best(asset, Side::Sell) {
                    bid = bid.min(ask - 1);
                }
                let ask = ((center * (1. + half_spread)).ceil() as i64)
                    .max(ex.best(asset, Side::Buy).unwrap_or(0) + 1)
                    .max(bid + 2 * fee(bid.max(1)) + 1);
                let cash = a.cash
                    + a.orders
                        .get(&(asset, Side::Buy))
                        .map_or(0, |o| o.qty * (o.price + fee(o.price)));
                let buy_qty = (2 * self.inventory - stock)
                    .min(self.lot)
                    .min(cash / (bid + fee(bid)).max(1));
                for (side, price, qty) in [
                    (Side::Buy, bid, buy_qty),
                    (Side::Sell, ask, stock.min(self.lot)),
                ] {
                    if price > 0 && qty > 0 {
                        ex.quote(id, tick, asset, side, price, qty);
                    } else {
                        ex.cancel_side(id, asset, side, tick);
                    }
                }
            }
        }
    }
}
