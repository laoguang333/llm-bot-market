use crate::{
    adaptive::{drop_bids, expected_drop, gross_ask, worth_processing, View},
    arena::bout_probability,
    exchange::{fee, Exchange},
    model::*,
    valuation::MarketMarks,
};
use bot_api::Side;
use rand::{seq::IteratorRandom, Rng};
use std::collections::{BTreeMap, VecDeque};

pub type Appearances = BTreeMap<Option<(Kind, u8)>, u64>;

// All accounts share the same estimates, built once from the last 20 public ticks.
#[derive(Default)]
pub struct History {
    snapshots: VecDeque<Appearances>,
}
impl History {
    pub fn prices(&mut self, seen: &Appearances, tick: u32, cfg: &Config, ex: &Exchange) -> Prices {
        let prev = (self.snapshots.len() == 20).then(|| self.snapshots.pop_front().unwrap());
        let mut field: Vec<_> = KINDS
            .into_iter()
            .map(|k| (Loadout::Equipped(Gear::new(k)), 1.))
            .collect();
        if cfg.arena_rules == ArenaRules::Open {
            field.push((Loadout::Unarmed, 1.));
        }
        for (&key, &n) in seen {
            let recent = n - prev
                .as_ref()
                .and_then(|m| m.get(&key))
                .copied()
                .unwrap_or(0);
            if recent > 0 {
                let fighter = key.map_or(Loadout::Unarmed, |(kind, level)| {
                    Loadout::Equipped(Gear {
                        level,
                        ..Gear::new(kind)
                    })
                });
                field.push((fighter, recent as f64));
            }
        }
        self.snapshots.push_back(seen.clone());
        let bonus = if cfg.leopard_event(tick) {
            cfg.featured_level_bonus
        } else {
            0.
        };
        let last_level = field
            .iter()
            .filter_map(|(s, _)| match s {
                Loadout::Equipped(g) => Some(g.level),
                Loadout::Unarmed => None,
            })
            .max()
            .unwrap_or(0);
        let mut estimates = Prices {
            field,
            bonus,
            rules: cfg.arena_rules,
            beast_loot: cfg.beast_loot,
            unarmed_base: cfg.unarmed_win_chance,
            unarmed: None,
            cache: BTreeMap::new(),
            resale: MarketMarks::new(ex, cfg, tick),
            drops: {
                let bids = drop_bids(ex);
                if cfg.beast_loot {
                    [ex.harvest_history
                        .value_per_duel(crate::adaptive::cargo_prices(ex)); 2]
                } else if cfg.adaptive_market {
                    ex.drop_history.values(bids)
                } else {
                    [bids.iter().sum::<i64>() as f64 / 5.; 2]
                }
            },
        };
        for k in KINDS {
            for level in 0..=last_level.saturating_add(2) {
                let g = Gear {
                    level,
                    ..Gear::new(k)
                };
                estimates
                    .cache
                    .insert((k, level), estimates.compute(Loadout::Equipped(g)));
            }
        }
        if cfg.arena_rules == ArenaRules::Open {
            estimates.unarmed = Some(estimates.compute(Loadout::Unarmed));
        }
        estimates
    }
}
#[derive(Clone, Copy)]
struct Outlook {
    win: f64,
    prize_share: f64,
    wear: f64,
    reward_weight: f64,
}
pub struct Prices {
    field: Vec<(Loadout, f64)>,
    rules: ArenaRules,
    beast_loot: bool,
    unarmed_base: f64,
    unarmed: Option<Outlook>,
    bonus: f64,
    cache: BTreeMap<(Kind, u8), Outlook>,
    resale: MarketMarks,
    drops: [f64; 2],
}
impl Prices {
    fn compute(&self, fighter: Loadout) -> Outlook {
        let total: f64 = self.field.iter().map(|(_, n)| n).sum();
        let p = self
            .field
            .iter()
            .map(|&(op, n)| bout_probability(fighter, op, self.bonus, self.unarmed_base) * n)
            .sum::<f64>()
            / total;
        let final_prob = p * p;
        let top_three = final_prob + 0.5 * p * (1. - p);
        let w = self.rules.shares();
        let opening_loss = (w[4] + w[5] + w[6] + w[7]) as f64 / 400.;
        let semi_loss = (w[2] + w[3]) as f64 / 200.;
        let prize_share = opening_loss * (1. - p)
            + semi_loss * p * (1. - p)
            + final_prob * (w[1] as f64 / 100. + (w[0] - w[1]) as f64 / 100. * p);
        Outlook {
            win: p,
            prize_share,
            wear: (2. - p) * (1. + p + final_prob),
            // A played-through bracket has seven defeated opponents' drops in the final bag.
            reward_weight: if self.beast_loot {
                7. * p.powi(3)
            } else {
                top_three
            },
        }
    }
    fn outlook(&self, g: Gear) -> Outlook {
        let mut o = self
            .cache
            .get(&(g.kind, g.level))
            .copied()
            .unwrap_or_else(|| self.compute(Loadout::Equipped(g)));
        if self.beast_loot {
            let p = o.win;
            o.wear = match g.durability {
                1 => 1.,
                2 => 2.,
                3 => 2. + p,
                _ => o.wear,
            };
        } else if self.rules == ArenaRules::Open {
            let w = self.rules.shares();
            let p = o.win;
            // After the last usable win, a broken piece normally retires next round.
            match g.durability {
                1 => {
                    o.prize_share = p * w[3] as f64 / 100.;
                    o.reward_weight = 0.;
                    o.wear = 1.;
                }
                2 => {
                    o.prize_share =
                        p * (1. - p) * (w[2] + w[3]) as f64 / 200. + p * p * w[1] as f64 / 100.;
                    o.wear = 2.;
                }
                3 => {
                    o.wear -= p * p * (1. - p);
                }
                _ => {}
            }
        }
        o
    }
    fn use_value(&self, g: Gear, cfg: &Config, drop_bid: f64) -> f64 {
        let equipped = self.outlook(g);
        let incremental = match self.unarmed {
            Some(bare) => {
                (equipped.prize_share - bare.prize_share) * cfg.purse_cents as f64
                    + (equipped.reward_weight - bare.reward_weight) * drop_bid
            }
            None => cfg.purse_cents as f64 * equipped.prize_share - cfg.entry_fee_cents as f64,
        };
        incremental.max(0.) * f64::from(g.durability) / equipped.wear
    }
    fn value(&self, asset: Asset, cfg: &Config, drop_bid: f64) -> f64 {
        match asset {
            Asset::Gear(g) => self.use_value(g, cfg, drop_bid),
            Asset::Material(k) => {
                let base = Gear::new(k);
                let gain = self.use_value(Gear { level: 1, ..base }, cfg, drop_bid)
                    - self.use_value(base, cfg, drop_bid);
                let use_case = if cfg.allow_forging {
                    gain.max(self.use_value(base, cfg, drop_bid))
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
    ) -> Option<Loadout> {
        if a.cash < cfg.entry_fee_cents || !rng.gen_ratio(1, 4) {
            return None;
        }
        let drop_bid = expected_drop(self.drops, a.patience);
        let mut best = self.unarmed.map_or(0., |o| {
            o.prize_share * cfg.purse_cents as f64 + o.reward_weight * drop_bid
        });
        let mut choice = self.unarmed.map(|_| Loadout::Unarmed);
        for &asset in a.bag.keys() {
            let Asset::Gear(g) = asset else { continue };
            if !a.can_equip(g.kind) || a.ready_gear(g) == 0 {
                continue;
            }
            let o = self.outlook(g);
            let bid = ex.best(asset, Side::Buy);
            let exit = if self.rules == ArenaRules::Open {
                let mark = self.resale.estimate(asset).0;
                // Keep the option to replace the last copy at an executable ask.
                // Surplus copies can be sold to a standing bid or retained at their mark.
                let replacement = if a.owned_gear(g) == 1 {
                    ex.best(asset, Side::Sell)
                } else {
                    None
                };
                bid.unwrap_or(0).max(mark).max(replacement.unwrap_or(0)) as f64
            } else {
                bid.map_or_else(
                    || self.use_value(g, cfg, drop_bid) * 0.65,
                    |price| price as f64,
                )
            };
            let score = cfg.purse_cents as f64 * o.prize_share - cfg.entry_fee_cents as f64
                + o.reward_weight * drop_bid
                - exit * (o.wear / f64::from(g.durability)).min(1.);
            if score > best {
                best = score;
                choice = Some(Loadout::Equipped(g));
            }
        }
        choice
    }
    pub(crate) fn mark(&self, asset: Asset) -> i64 {
        self.resale.estimate(asset).0
    }

    /// Expected incremental value of the next entry over fighting unarmed,
    /// including the fraction of the piece's value at risk through wear.
    pub(crate) fn play_premium(&self, g: Gear, exit: i64, a: &Account, cfg: &Config) -> f64 {
        if !a.can_equip(g.kind) {
            return 0.;
        }
        let bare = self.unarmed.expect("planners compete in open tournaments");
        let o = self.outlook(g);
        let extra = (o.prize_share - bare.prize_share) * cfg.purse_cents as f64
            + (o.reward_weight - bare.reward_weight) * expected_drop(self.drops, a.patience);
        (extra - exit as f64 * (o.wear / f64::from(g.durability)).min(1.)).max(0.)
    }

    pub fn forge_ok(&self, kind: Kind, tick: u32, cfg: &Config) -> bool {
        if !cfg.adaptive_market
            || tick + cfg.purchase_delay_ticks.max(1) <= cfg.ticks - cfg.lock_ticks
        {
            return true;
        }
        let base = Gear::new(kind);
        worth_processing(
            self.resale.estimate(Asset::Gear(base)).0,
            base.points() * self.resale.estimate(Asset::Material(kind)).0,
            cfg.upgrade_fee_cents,
        )
    }
    pub fn upgrade_ok(&self, main: Gear, feed: Option<Gear>, tick: u32, cfg: &Config) -> bool {
        if !cfg.adaptive_market || tick < cfg.ticks - cfg.lock_ticks {
            return true;
        }
        let value = |g| self.resale.estimate(Asset::Gear(g)).0;
        if cfg.beast_loot {
            return worth_processing(
                value(Gear {
                    level: main.level + 1,
                    ..main
                }),
                value(main) + main.upgrade_copies() * value(Gear::new(main.kind)),
                cfg.upgrade_charge(main),
            );
        }
        let material = self.resale.estimate(Asset::Material(main.kind)).0;
        let loose = main.points() - feed.map_or(0, Gear::points);
        worth_processing(
            value(Gear {
                level: main.level + 1,
                ..main
            }),
            value(main) + feed.map_or(0, value) + loose * material,
            cfg.upgrade_fee_cents,
        )
    }

    fn base_demand(&self, a: &Account, kind: Kind, cfg: &Config, drop_bid: f64) -> f64 {
        let base = Gear::new(kind);
        let play = self.use_value(base, cfg, drop_bid);
        if !cfg.beast_loot {
            return play;
        }
        let ready = a.ready_gear(base);
        a.bag
            .keys()
            .filter_map(|asset| {
                let Asset::Gear(g) = *asset else { return None };
                if g.kind != kind
                    || a.ready_gear(g) == 0
                    || ready < g.upgrade_copies() - 1 + i64::from(g == base)
                {
                    return None;
                }
                let new = Gear {
                    level: g.level + 1,
                    ..g
                };
                let extra_play = self.play_premium(new, self.mark(Asset::Gear(new)), a, cfg)
                    - self.play_premium(g, self.mark(*asset), a, cfg);
                Some(
                    (extra_play
                        + (self.mark(Asset::Gear(new)) - self.mark(*asset) - cfg.upgrade_charge(g))
                            as f64)
                        / g.upgrade_copies() as f64,
                )
            })
            .fold(play, f64::max)
    }

    pub fn cancel_stale_at_close(&self, ex: &mut Exchange, eligible: &[bool]) {
        for (id, &active) in eligible.iter().enumerate() {
            if !active {
                continue;
            }
            let stale: Vec<_> = ex.accounts[id]
                .orders
                .iter()
                .filter_map(|(&asset, o)| {
                    let mark = self.resale.estimate(asset).0;
                    let bad = match o.side {
                        Side::Buy => o.price + fee(o.price) > mark,
                        Side::Sell => o.price - fee(o.price) < mark,
                    };
                    bad.then_some(asset)
                })
                .collect();
            for asset in stale {
                ex.cancel(id, asset);
            }
        }
    }

    // Compare executable prices across the five base pieces. Use the regular
    // inventory-aware reservation to set the actual limit after selecting one.
    fn market_opportunity(
        &self,
        a: &Account,
        ex: &Exchange,
        tick: u32,
        cfg: &Config,
        drop_bid: f64,
    ) -> Option<(Asset, Side)> {
        let can_use = tick + cfg.purchase_delay_ticks.max(1) <= cfg.ticks - cfg.lock_ticks;
        KINDS
            .into_iter()
            .filter_map(|kind| {
                let gear = Gear::new(kind);
                let asset = Asset::Gear(gear);
                if a.orders.contains_key(&asset) {
                    return None;
                }
                let owned = a.qty(asset);
                let resale = self.mark(asset) as f64;
                let useful = if a.can_equip(kind) {
                    self.base_demand(a, kind, cfg, drop_bid)
                } else {
                    resale * 0.9
                };
                let value = (useful * 0.75 + resale * 0.25) / (0.9 + 0.15 * owned as f64);
                let ask = ex.best(asset, Side::Sell);
                if owned == 0 && can_use {
                    let ask = ask?;
                    let cost = ask + fee(ask);
                    let advantage = value / cost as f64;
                    return (a.cash >= cost && advantage >= 1.08).then_some((
                        asset,
                        Side::Buy,
                        advantage,
                    ));
                }
                let bid = ex.best(asset, Side::Buy)?;
                if owned == 0 || ask.is_some_and(|p| p <= bid + bid / 12 + 1) {
                    return None;
                }
                let advantage = bid as f64 / value.max(1.);
                (advantage >= 0.88).then_some((asset, Side::Sell, advantage))
            })
            .max_by(|l, r| l.2.total_cmp(&r.2))
            .map(|(asset, side, _)| (asset, side))
    }

    pub fn trade(&self, id: usize, tick: u32, ex: &mut Exchange, cfg: &Config, rng: &mut impl Rng) {
        let k = KINDS[rng.gen_range(0..KINDS.len())];
        let a = &ex.accounts[id];
        let drop_bid = expected_drop(self.drops, a.patience);
        let opportunity =
            if cfg.adaptive_market && tick < cfg.ticks - cfg.lock_ticks && rng.gen_ratio(1, 3) {
                self.market_opportunity(a, ex, tick, cfg, drop_bid)
            } else {
                None
            };
        let asset = opportunity.map_or_else(|| pick_asset(k, a, ex, cfg, rng), |(asset, _)| asset);
        let k = asset.kind();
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
        let sell = opportunity.map_or_else(
            || owned > 0 && rng.gen_bool((0.40 + 0.16 * lots).min(0.92)),
            |(_, side)| side == Side::Sell,
        );
        let use_price = if !a.can_equip(k) {
            self.mark(asset) as f64 * if sell { 0.95 } else { 0.80 }
        } else if cfg.beast_loot && asset == Asset::Gear(Gear::new(k)) {
            self.base_demand(a, k, cfg, drop_bid)
        } else {
            self.value(asset, cfg, drop_bid)
        };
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
        let view = cfg
            .adaptive_market
            .then(|| View::read(ex, id, asset, reservation.max(1)));
        let (side, limit, qty) = if sell {
            // Each partial execution can be one unit and incur a whole cent in fees.
            let net = reservation.max(1);
            let ask = gross_ask(net);
            let price = if let Some(view) = &view {
                view.ask(a, asset, tick, ask, cfg.purse_cents / 2)
            } else {
                ex.best(asset, Side::Buy)
                    .filter(|&p| p - fee(p) >= net)
                    .unwrap_or(ask)
            };
            (Side::Sell, price, owned.min(lot))
        } else {
            let reservation = if let Some(view) = &view {
                let adjustment = 0.06 * (1. - a.patience) * use_weight * view.pressure();
                (reservation as f64 * (1. + adjustment)).round() as i64
            } else {
                reservation
            };
            let limit = reservation - fee(reservation);
            let best_ask = view
                .as_ref()
                .map_or_else(|| ex.best(asset, Side::Sell), |v| v.asks.best);
            let price = best_ask.filter(|&p| p <= limit).unwrap_or(limit);
            (Side::Buy, price, lot.min(4))
        };
        if limit > 0 {
            ex.quote(id, tick, asset, side, limit, qty);
        }
    }
}

fn pick_asset(k: Kind, a: &Account, ex: &Exchange, cfg: &Config, rng: &mut impl Rng) -> Asset {
    let held: Vec<_> = a
        .bag
        .keys()
        .filter_map(|&asset| match asset {
            Asset::Gear(g) if g.kind == k => Some(g),
            _ => None,
        })
        .collect();
    let base = Asset::Gear(Gear::new(k));
    if !cfg.beast_loot && rng.gen_ratio(1, 4) {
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
