use crate::{
    arena::probability,
    exchange::{fee, Exchange},
    model::*,
    valuation::MarketMarks,
};
use bot_api::Side;
use rand::{seq::IteratorRandom, Rng};
use std::collections::{BTreeMap, VecDeque};

pub type Appearances = BTreeMap<(Kind, u8), u64>;

// All accounts share the same estimates, built once from the last 20 public ticks.
#[derive(Default)]
pub struct History {
    snapshots: VecDeque<Appearances>,
}
impl History {
    pub fn prices(&mut self, seen: &Appearances, tick: u32, cfg: &Config, ex: &Exchange) -> Prices {
        let prev = (self.snapshots.len() == 20).then(|| self.snapshots.pop_front().unwrap());
        let mut field: Vec<_> = KINDS.into_iter().map(|k| (Gear::new(k), 1.)).collect();
        for (&(kind, level), &n) in seen {
            let recent = n - prev
                .as_ref()
                .and_then(|m| m.get(&(kind, level)))
                .copied()
                .unwrap_or(0);
            if recent > 0 {
                field.push((
                    Gear {
                        kind,
                        level,
                        ..Gear::new(kind)
                    },
                    recent as f64,
                ));
            }
        }
        self.snapshots.push_back(seen.clone());
        let bonus = if cfg.leopard_event(tick) {
            cfg.featured_level_bonus
        } else {
            0.
        };
        let last_level = field.iter().map(|(g, _)| g.level).max().unwrap_or(0);
        let mut estimates = Prices {
            field,
            bonus,
            cache: BTreeMap::new(),
            resale: MarketMarks::new(ex, cfg, tick),
            drop_bid: KINDS
                .iter()
                .map(|&k| ex.best(Asset::Gear(Gear::new(k)), Side::Buy).unwrap_or(0))
                .sum::<i64>() as f64
                / 5.,
        };
        for k in KINDS {
            for level in 0..=last_level.saturating_add(2) {
                let g = Gear {
                    level,
                    ..Gear::new(k)
                };
                estimates.cache.insert((k, level), estimates.compute(g));
            }
        }
        estimates
    }
}
#[derive(Clone, Copy)]
struct Outlook {
    prize_share: f64,
    wear: f64,
    top_three: f64,
}
pub struct Prices {
    field: Vec<(Gear, f64)>,
    bonus: f64,
    cache: BTreeMap<(Kind, u8), Outlook>,
    resale: MarketMarks,
    drop_bid: f64,
}
impl Prices {
    fn compute(&self, g: Gear) -> Outlook {
        let total: f64 = self.field.iter().map(|(_, n)| n).sum();
        let p = self
            .field
            .iter()
            .map(|&(op, n)| probability(g, op, self.bonus) * n)
            .sum::<f64>()
            / total;
        let final_prob = p * p;
        let top_three = final_prob + 0.5 * p * (1. - p);
        let prize_share = 0.03 * (1. - p) + 0.12 * p * (1. - p) + final_prob * (0.24 + 0.16 * p);
        Outlook {
            prize_share,
            wear: (2. - p) * (1. + p + final_prob),
            top_three,
        }
    }
    fn outlook(&self, g: Gear) -> Outlook {
        self.cache
            .get(&(g.kind, g.level))
            .copied()
            .unwrap_or_else(|| self.compute(g))
    }
    fn net_purse(&self, g: Gear, cfg: &Config) -> f64 {
        let o = self.outlook(g);
        cfg.purse_cents as f64 * o.prize_share - cfg.entry_fee_cents as f64
    }
    fn use_value(&self, g: Gear, cfg: &Config) -> f64 {
        self.net_purse(g, cfg).max(0.) * f64::from(g.durability) / self.outlook(g).wear
    }
    fn value(&self, asset: Asset, cfg: &Config) -> f64 {
        match asset {
            Asset::Gear(g) => self.use_value(g, cfg),
            Asset::Material(k) => {
                let base = Gear::new(k);
                let gain =
                    self.use_value(Gear { level: 1, ..base }, cfg) - self.use_value(base, cfg);
                let use_case = if cfg.allow_forging {
                    gain.max(self.use_value(base, cfg))
                } else {
                    gain
                };
                (use_case - cfg.upgrade_fee_cents as f64).max(0.) / base.points() as f64
            }
        }
    }
    pub fn entry(
        &self,
        a: &Account,
        ex: &Exchange,
        cfg: &Config,
        rng: &mut impl Rng,
    ) -> Option<Gear> {
        if a.cash < cfg.entry_fee_cents || !rng.gen_ratio(1, 4) {
            return None;
        }
        let mut best = 0.;
        let mut choice = None;
        for &asset in a.bag.keys() {
            let Asset::Gear(g) = asset else { continue };
            if a.ready_gear(g) == 0 {
                continue;
            }
            let o = self.outlook(g);
            let exit = ex
                .best(asset, Side::Buy)
                .map_or_else(|| self.use_value(g, cfg) * 0.65, |bid| bid as f64);
            let score = self.net_purse(g, cfg) + o.top_three * self.drop_bid
                - exit * (o.wear / f64::from(g.durability)).min(1.);
            if score > best {
                best = score;
                choice = Some(g);
            }
        }
        choice
    }
    pub fn trade(&self, id: usize, tick: u32, ex: &mut Exchange, cfg: &Config, rng: &mut impl Rng) {
        let k = KINDS[rng.gen_range(0..KINDS.len())];
        let a = &ex.accounts[id];
        let asset = pick_asset(k, a, ex, rng);
        let owned = a.qty(asset)
            + a.orders
                .get(&asset)
                .filter(|o| o.side == Side::Sell)
                .map_or(0, |o| o.qty);
        let kind_gears: i64 = a
            .bag
            .iter()
            .filter(|(s, _)| matches!(s,Asset::Gear(g) if g.kind==k))
            .map(|(_, n)| n)
            .sum::<i64>()
            + a.orders
                .iter()
                .filter(|(s, o)| o.side == Side::Sell && matches!(s,Asset::Gear(g) if g.kind==k))
                .map(|(_, o)| o.qty)
                .sum::<i64>();
        let lot = match asset {
            Asset::Gear(_) => 1,
            Asset::Material(_) => Gear::new(k).points(),
        };
        let lots = owned as f64 / lot as f64;
        let sell = owned > 0 && rng.gen_bool((0.40 + 0.16 * lots).min(0.92));
        let use_price = self.value(asset, cfg);
        // A position can only enter a table that still has time to settle.
        // Resale uses completed ticks; a single print cannot reprice its own tick.
        let resale = self.resale.estimate(asset).0;
        let wait = if sell || matches!(asset, Asset::Material(_)) {
            1
        } else {
            cfg.purchase_delay_ticks.max(1)
        };
        let playable_ticks = cfg
            .ticks
            .saturating_sub(cfg.lock_ticks)
            .saturating_sub(tick.saturating_add(wait - 1));
        let use_weight = 0.75 * (f64::from(playable_ticks) / f64::from(cfg.lock_ticks)).min(1.);
        let stock = 0.75 + 0.13 * kind_gears as f64 + 0.17 * lots;
        let use_bid = use_price * rng.gen_range(0.9..=1.1) / stock;
        let reservation = (use_weight * use_bid + (1. - use_weight) * resale as f64).round() as i64;
        let (side, limit, qty) = if sell {
            // Each partial execution can be one unit and incur a whole cent in fees.
            let net = reservation.max(1);
            let gross = net + fee(net);
            let ask = gross + i64::from(gross - fee(gross) < net);
            let price = ex
                .best(asset, Side::Buy)
                .filter(|&p| p - fee(p) >= net)
                .unwrap_or(ask);
            (Side::Sell, price, owned.min(lot))
        } else {
            let limit = reservation - fee(reservation);
            let price = ex
                .best(asset, Side::Sell)
                .filter(|&p| p <= limit)
                .unwrap_or(limit);
            (Side::Buy, price, lot.min(4))
        };
        if limit > 0 {
            ex.quote(id, tick, asset, side, limit, qty);
        }
    }
}

fn pick_asset(k: Kind, a: &Account, ex: &Exchange, rng: &mut impl Rng) -> Asset {
    let held: Vec<_> = a
        .bag
        .keys()
        .filter_map(|&asset| match asset {
            Asset::Gear(g) if g.kind == k => Some(g),
            _ => None,
        })
        .collect();
    let base = Asset::Gear(Gear::new(k));
    if rng.gen_ratio(1, 4) {
        Asset::Material(k)
    } else if !held.is_empty() && rng.gen_bool(0.5) {
        Asset::Gear(held[rng.gen_range(0..held.len())])
    } else if rng.gen_ratio(1, 4) {
        ex.books
            .range(
                Asset::Gear(Gear {
                    kind: k,
                    level: 0,
                    durability: 1,
                })..,
            )
            .take_while(|(s, _)| matches!(s,Asset::Gear(g) if g.kind==k))
            .filter(|(_, b)| b.best(Side::Sell).is_some())
            .map(|(&s, _)| s)
            .choose(rng)
            .unwrap_or(base)
    } else {
        base
    }
}
