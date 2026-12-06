use crate::championship::{Championship, Entry};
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
use std::sync::{Arc, OnceLock};

// One process shares the CPU budget across the public estimates. The caller
// is included, and the engine commits orders and draws randomness in sequence.
fn workers() -> usize {
    static COUNT: OnceLock<usize> = OnceLock::new();
    *COUNT.get_or_init(|| {
        let available = std::thread::available_parallelism().map_or(1, usize::from);
        let budget = if cfg!(windows) {
            (available / 2).max(1)
        } else {
            available
        };
        std::env::var("BEAST_THREADS")
            .ok()
            .and_then(|v| v.parse::<usize>().ok())
            .unwrap_or(4)
            .clamp(1, budget.min(4))
    })
}

mod equipment;

pub type Appearances = BTreeMap<Option<(Kind, u32)>, u64>;

#[derive(Clone, Copy)]
pub(crate) struct Forecast {
    pub raw: f64,
    pub rounds: [f64; 3],
}

// Durability and ownership affect costs, but never the duel odds.
fn fighter_index(fighter: Loadout) -> usize {
    match fighter {
        Loadout::Unarmed => 0,
        Loadout::Equipped(g) => 1 + g.level as usize * KINDS.len() + g.kind as usize,
    }
}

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
            fight_history: ex.fight_history,
            tick,
            purse: cfg.purse_at(tick),
            field,
            bonus,
            rules: cfg.arena_rules,
            beast_loot: cfg.beast_loot,
            championship: cfg.championship,
            wind: cfg.championship.map_or(Kind::Leopard, |c| c.wind(tick)),
            mean_stake: ex.mean_stake,
            drop_lots: cfg
                .championship
                .map(|c| c.drops(tick, cfg.ticks))
                .unwrap_or_default(),
            stake_odds: Vec::new(),
            opening: None,
            routes: Default::default(),
            planning_odds: Vec::new(),
            plan_equipment: cfg.equipment_planner_percent > 0,
            supplies: equipment::supplies(ex, cfg.equipment_planner_percent > 0, tick),
            finished_offers: if cfg.procurement_percent > 0 {
                ex.books
                    .iter()
                    .filter_map(|(asset, book)| match *asset {
                        Asset::Gear(g) if g.level > 0 && book.best(Side::Sell).is_some() => Some(g),
                        _ => None,
                    })
                    .collect()
            } else {
                Vec::new()
            },
            unarmed_base: cfg.unarmed_win_chance,
            unarmed: None,
            cache: Vec::new(),
            resale: MarketMarks::new(ex, cfg, tick),
            drops: {
                let bids = drop_bids(ex);
                if cfg.championship.is_some() {
                    ex.drop_history.values(crate::adaptive::cargo_prices(ex))
                } else if cfg.beast_loot {
                    [ex.harvest_history
                        .value_per_duel(crate::adaptive::cargo_prices(ex)); 2]
                } else if cfg.adaptive_market {
                    ex.drop_history.values(bids)
                } else {
                    [bids.iter().sum::<i64>() as f64 / 5.; 2]
                }
            },
        };
        estimates.cache_opening();
        estimates.fill_cache(last_level.saturating_add(if estimates.plan_equipment {
            6
        } else {
            2
        }));
        if cfg.procurement_percent > 0
            && tick <= cfg.ticks - cfg.lock_ticks
            && ex.competitors >= 512
            && workers() > 1
        {
            estimates.routes = estimates.plan_routes(&ex.accounts[..ex.competitors], cfg);
        }
        estimates
    }
}
impl Prices {
    fn cache_opening(&mut self) {
        self.opening = self.championship.and_then(|c| {
            let rules = c.cashout?;
            Some(c.wagers_cents.map(|stake| {
                crate::cashout::Opening::new(rules, self.purse, self.mean_stake as f64, stake)
            }))
        });
    }
    fn fill_cache(&mut self, max_level: u32) {
        if let Some(c) = self.championship {
            let neutral = Championship {
                wind_bonus: 0.,
                ..c
            };
            if self.plan_equipment
                && self.planning_odds.is_empty()
                && workers() > 1
                && self.field.len() >= 16
            {
                (self.stake_odds, self.planning_odds) = std::thread::scope(|scope| {
                    let planning = scope.spawn(|| self.forecasts(neutral, max_level));
                    (self.forecasts(c, max_level), planning.join().unwrap())
                });
            } else {
                self.stake_odds = self.forecasts(c, max_level);
                // Delivery can change wind and prizes, never the neutral matchup.
                if self.plan_equipment && self.planning_odds.is_empty() {
                    self.planning_odds = self.forecasts(neutral, max_level);
                }
            }
        }
        self.cache = (0..=max_level)
            .map(|level| {
                KINDS.map(|k| {
                    self.compute(Loadout::Equipped(Gear {
                        level,
                        ..Gear::new(k)
                    }))
                })
            })
            .collect();
        if self.rules == ArenaRules::Open {
            self.unarmed = Some(self.compute(Loadout::Unarmed));
        }
    }
    pub fn at_delivery(&self, tick: u32, cfg: &Config) -> Option<Self> {
        let c = self.championship?;
        let ready = tick.saturating_add(cfg.purchase_delay_ticks.max(1));
        if ready > cfg.ticks - cfg.lock_ticks {
            return None;
        }
        let wind = c.wind(ready);
        let lots = c.drops(ready, cfg.ticks);
        let purse = cfg.purse_at(ready);
        if wind == self.wind && lots == self.drop_lots && purse == self.purse {
            return None;
        }
        let mut future = self.clone();
        // Routes are valid only at the opening of the current entry phase.
        future.routes = Arc::default();
        future.purse = purse;
        if purse != self.purse {
            future.cache_opening();
        }
        future.wind = wind;
        future.drop_lots = lots;
        if wind != self.wind || lots != self.drop_lots {
            let max_level = self.cache.len() as u32 - 1;
            future.fill_cache(max_level);
        }
        Some(future)
    }
}
#[derive(Clone, Copy)]
struct Outlook {
    win: f64,
    prize_share: f64,
    wear: f64,
    reward_weight: f64,
}
#[derive(Clone)]
pub struct Prices {
    fight_history: crate::cashout::Calibration,
    tick: u32,
    purse: i64,
    championship: Option<Championship>,
    wind: Kind,
    mean_stake: i64,
    drop_lots: crate::championship::Awards,
    opening: Option<[crate::cashout::Opening; 8]>,
    routes: Arc<Vec<Option<Routes>>>,
    stake_odds: Vec<[Forecast; 8]>,
    planning_odds: Vec<[Forecast; 8]>,
    plan_equipment: bool,
    supplies: [equipment::Supply; 5],
    finished_offers: Vec<Gear>,
    field: Vec<(Loadout, f64)>,
    rules: ArenaRules,
    beast_loot: bool,
    unarmed_base: f64,
    unarmed: Option<Outlook>,
    bonus: f64,
    cache: Vec<[Outlook; 5]>,
    resale: MarketMarks,
    drops: [f64; 2],
}
#[derive(Default)]
struct TradeValues {
    baseline: std::cell::OnceCell<f64>,
    demand: [std::cell::OnceCell<(f64, bool)>; 5],
}

struct Routes {
    buys: i64,
    sells: i64,
    projects: [Option<UpgradeProject>; 5],
}

#[derive(Clone, Copy)]
struct UpgradeProject {
    main: Option<Gear>,
    missing: i64,
    copies: i64,
    unit_budget: f64,
    reserve_fee: i64,
    target: u32,
    net_gain: Option<f64>,
}
pub enum Preparation {
    Enter,
    Recheck,
    Wait,
    Upgrade(Gear),
}
impl Prices {
    /// Shared pre-table estimate for bots. Only public field observations and
    /// completed duels are included. The three rounds use separate calibration.
    pub(crate) fn entry_forecast(&self, entry: Entry) -> Forecast {
        let rules = self.championship.unwrap();
        let index = rules.wagers_cents.binary_search(&entry.stake);
        if let (Ok(i), Some(odds)) = (index, self.stake_odds.get(fighter_index(entry.gear))) {
            return odds[i];
        }
        self.forecast(entry.gear, entry.stake, rules)
    }
    pub fn opening_forecast(&self, entry: Entry) -> f64 {
        self.entry_forecast(entry).raw
    }
    fn win_probability(&self, fighter: Loadout, stake: i64) -> f64 {
        self.field_probability(fighter, stake, self.championship)
    }
    fn field_probability(
        &self,
        fighter: Loadout,
        stake: i64,
        championship: Option<Championship>,
    ) -> f64 {
        let total: f64 = self.field.iter().map(|(_, n)| n).sum();
        self.field
            .iter()
            .map(|&(op, n)| match championship {
                Some(c) => {
                    c.odds(
                        Entry {
                            stake,
                            ..fighter.into()
                        },
                        Entry {
                            stake: self.mean_stake,
                            ..op.into()
                        },
                        self.wind,
                        self.unarmed_base,
                    ) * n
                }
                None => bout_probability(fighter, op, self.bonus, self.unarmed_base) * n,
            })
            .sum::<f64>()
            / total
    }
    fn forecast(&self, fighter: Loadout, stake: i64, c: Championship) -> Forecast {
        let raw = self.field_probability(fighter, stake, Some(c));
        let rounds = self.fight_history.chances(raw, c.duel_win_bounds());
        Forecast { raw, rounds }
    }
    fn forecasts(&self, c: Championship, max_level: u32) -> Vec<[Forecast; 8]> {
        let row = |gear| {
            c.field_odds(
                gear,
                &self.field,
                self.mean_stake,
                self.wind,
                self.unarmed_base,
            )
            .map(|raw| Forecast {
                raw,
                rounds: self.fight_history.chances(raw, c.duel_win_bounds()),
            })
        };
        let mut rows = Vec::with_capacity(1 + (max_level as usize + 1) * KINDS.len());
        rows.push(row(Loadout::Unarmed));
        for level in 0..=max_level {
            for k in KINDS {
                rows.push(row(Loadout::Equipped(Gear {
                    level,
                    ..Gear::new(k)
                })));
            }
        }
        rows
    }
    fn compute(&self, fighter: Loadout) -> Outlook {
        let p = self
            .stake_odds
            .get(fighter_index(fighter))
            .map_or_else(|| self.win_probability(fighter, 0), |row| row[0].raw);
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
            reward_weight: if self.championship.is_some() {
                self.drop_lots.expected_value(p, p.powi(3), 1.)
            } else if self.beast_loot {
                7. * p.powi(3)
            } else {
                top_three
            },
        }
    }
    fn outlook(&self, g: Gear) -> Outlook {
        let mut o = self
            .cache
            .get(g.level as usize)
            .map(|row| row[g.kind as usize])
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
                (equipped.prize_share - bare.prize_share) * self.purse as f64
                    + (equipped.reward_weight - bare.reward_weight) * drop_bid
            }
            None => self.purse as f64 * equipped.prize_share - cfg.entry_fee_cents as f64,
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
            o.prize_share * self.purse as f64 + o.reward_weight * drop_bid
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
            let score = self.purse as f64 * o.prize_share - cfg.entry_fee_cents as f64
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

    fn best_wager(
        &self,
        gear: Loadout,
        permanent: bool,
        exit: f64,
        a: &Account,
        cfg: &Config,
    ) -> (Entry, f64) {
        let mut value = exit;
        if !permanent && a.plans_cashout {
            if let Loadout::Equipped(g) = gear {
                let recipe = cfg.recipe();
                let base = recipe.base(g.kind);
                let unit = self.mark(Asset::Gear(base)) as f64;
                value = value.max(
                    unit * recipe.invested(g.level) as f64 * f64::from(g.durability)
                        / f64::from(recipe.at_level(base, g.level).durability),
                );
            }
        }
        self.wager_with(gear, (!permanent).then_some(value), a, cfg, a.cash, false)
    }
    fn wager_with(
        &self,
        gear: Loadout,
        resale: Option<f64>,
        a: &Account,
        cfg: &Config,
        cash: i64,
        neutral: bool,
    ) -> (Entry, f64) {
        let key = fighter_index(gear);
        let cached = if neutral {
            &self.planning_odds
        } else {
            &self.stake_odds
        }
        .get(key);
        let drop_value = expected_drop(self.drops, a.patience);
        let other = self.mean_stake as f64;
        let crown_value = a.title_value(cash, self.tick, cfg);
        let terms = self.opening.as_ref().filter(|_| a.plans_cashout);
        let durability = crate::cashout::durability(gear);
        let wear_per_point = resale.unwrap_or(0.) / f64::from(durability.max(1));
        let extra = crown_value + f64::from(self.drop_lots.champion_extra) * drop_value;
        let drops = f64::from(self.drop_lots.top_four) * drop_value;
        let mut best = (Entry::from(gear), f64::NEG_INFINITY);
        let championship = self.championship.as_ref().expect("wagering rules");
        for (idx, &stake) in championship.wagers_cents.iter().enumerate() {
            if stake > cash {
                break;
            }
            let forecast = cached.map_or_else(
                || {
                    let mut c = *championship;
                    if neutral {
                        c.wind_bonus = 0.;
                    }
                    self.forecast(gear, stake, c)
                },
                |odds| odds[idx],
            );
            if let Some(terms) = terms {
                let score =
                    terms[idx].value(forecast.rounds, extra, drops, durability, wear_per_point);
                if score > best.1 {
                    best = (
                        Entry {
                            gear,
                            permanent: resale.is_none(),
                            stake,
                        },
                        score,
                    );
                }
                continue;
            }
            let p = forecast.raw;
            let crown = p * p * p;
            let pot = self.purse as f64 + 7. * other + stake as f64;
            let lesser_share = 0.25 * p * p * (1. - p) + 0.15 * p * (1. - p);
            let payout =
                crown * (stake as f64 + 0.45 * (pot - stake as f64)) + lesser_share * (pot - other);
            let wear = match (gear, resale) {
                (Loadout::Equipped(g), Some(exit)) => {
                    let amount = match g.durability {
                        1 => 1.,
                        2 => 2.,
                        3 => 2. + p,
                        _ => (2. - p) * (1. + p + p * p),
                    };
                    exit * amount / f64::from(g.durability)
                }
                _ => 0.,
            };
            let score = payout - stake as f64
                + crown * crown_value
                + self.drop_lots.expected_value(p, crown, drop_value)
                - wear;
            if score > best.1 {
                best = (
                    Entry {
                        gear,
                        permanent: resale.is_none(),
                        stake,
                    },
                    score,
                );
            }
        }
        best
    }
    fn permanent_option(&self, a: &Account, cfg: &Config) -> (Entry, f64) {
        let mut best = self.best_wager(Loadout::Unarmed, false, 0., a, cfg);
        for (&g, record) in &a.permanent {
            if !a.can_equip(g.kind) || !record.lasts_through(self.tick + cfg.lock_ticks) {
                continue;
            }
            let choice = self.best_wager(Loadout::Equipped(g), true, 0., a, cfg);
            if choice.1 > best.1 {
                best = choice;
            }
        }
        best
    }
    pub fn championship_entry(
        &self,
        a: &Account,
        ex: &Exchange,
        cfg: &Config,
        rng: &mut impl Rng,
        entry_value: &mut Option<f64>,
    ) -> Option<Entry> {
        let bought_ready = a
            .match_purchase
            .is_some_and(|(g, _, _)| a.ready_gear(g) > 0);
        // The purchase has matured. Seek the advertised match while its wind is still available.
        // Crown-focused players also spend less idle time between tables.
        let interval = if cfg.active_campaign && bought_ready {
            1
        } else if cfg.active_campaign && a.equipment_planner && a.crown_value > 0. {
            2
        } else {
            4
        };
        let usual_turn = rng.gen_ratio(1, interval);
        if !a.plans_cashout && !usual_turn {
            return None;
        }
        // Resting orders can fill while competing. Leave time to list surplus
        // rewards, and let the procurement planner handle due projects first.
        if !usual_turn {
            if a.workshop.is_some() || a.cash < cfg.opening_cash_cents / 4 {
                return None;
            }
            let needs_market = KINDS.into_iter().any(|kind| {
                let asset = Asset::Gear(cfg.recipe().base(kind));
                !a.can_equip(kind)
                    && a.qty(asset) > 0
                    && !a.orders.contains_key(&(asset, Side::Sell))
            });
            if needs_market && !rng.gen_ratio(1, 3) {
                return None;
            }
        }
        let (entry, value) = self.owned_entry(a, ex, cfg);
        *entry_value = Some(value);
        if !a.plans_cashout {
            return Some(entry);
        }
        // On an optional outing require at least half an equal seat's
        // share of the subsidy to justify giving up the next market turns.
        let threshold = if usual_turn {
            0.
        } else {
            self.purse as f64 / 16.
        };
        (value > threshold).then_some(entry)
    }
    fn owned_entry(&self, a: &Account, ex: &Exchange, cfg: &Config) -> (Entry, f64) {
        self.owned_entry_except(a, ex, cfg, None)
    }
    pub fn owned_entry_except(
        &self,
        a: &Account,
        ex: &Exchange,
        cfg: &Config,
        reserve: Option<Kind>,
    ) -> (Entry, f64) {
        let mut best = self.permanent_option(a, cfg);
        let main = reserve.and_then(|k| self.owned_main(a, k));
        for &asset in a.bag.keys() {
            let Asset::Gear(g) = asset else { continue };
            if !a.can_equip(g.kind) || a.ready_gear(g) == 0 {
                continue;
            }
            if Some(g) == main && a.ready_gear(g) == 1
                || reserve == Some(g.kind) && g == cfg.recipe().base(g.kind)
            {
                continue;
            }
            let exit = if a.equipment_planner {
                self.equipment_exit(a, ex, g)
            } else {
                self.mark(asset).max(ex.best(asset, Side::Buy).unwrap_or(0))
            };
            let choice = self.best_wager(Loadout::Equipped(g), false, exit as f64, a, cfg);
            if choice.1 > best.1 {
                best = choice;
            }
        }
        best
    }
    pub fn binding_choice(
        &self,
        a: &Account,
        ex: &Exchange,
        tick: u32,
        cfg: &Config,
    ) -> Option<Gear> {
        let c = cfg.championship?;
        let horizon = cfg.ticks.saturating_sub(tick + 1) / cfg.lock_ticks;
        if horizon == 0 || !a.may_bind {
            return None;
        }
        let timed = c.equipment_lifetime_ticks.is_some();
        let baseline = if timed {
            self.bound_baseline(a, cfg, |gear| {
                self.wager_with(gear, None, a, cfg, a.cash, true).1
            })
        } else {
            self.permanent_option(a, cfg).1
        };
        let mut best_gain = 0.;
        let mut best = None;
        for &asset in a.bag.keys() {
            let Asset::Gear(g) = asset else { continue };
            if !a.can_equip(g.kind)
                || a.ready_gear(g) == 0
                || c.bind_fee(g) > a.cash
                || a.permanent.keys().any(|b| {
                    b.kind == g.kind && (b.level == g.level || !timed && b.level > g.level)
                })
            {
                continue;
            }
            if a.match_purchase.is_some_and(|(bought, _, _)| bought == g) {
                continue;
            }
            let sell = self.mark(asset).max(ex.best(asset, Side::Buy).unwrap_or(0));
            let value_bound = |gear| {
                self.wager_with(Loadout::Equipped(gear), None, a, cfg, a.cash, timed)
                    .1
            };
            let bound = value_bound(g);
            let normal = || {
                self.best_wager(Loadout::Equipped(g), false, sell as f64, a, cfg)
                    .1
            };
            // Discount repeated use for changing wind and better equipment in future rounds.
            let usual_uses = if c.plan_progression {
                self.future_uses(a, cfg, 0)
            } else {
                f64::from(horizon.min(12)) * (0.45 + 0.30 * a.patience)
            };
            let uses = self.bound_uses(a, cfg, usual_uses);
            let keep_value = if c.plan_progression {
                let lifetime = (f64::from(g.durability) / self.outlook(g).wear).max(1.);
                (sell as f64).max((bound - baseline).max(0.) * usual_uses.min(lifetime))
            } else {
                sell as f64 + (normal() - baseline).max(0.) * uses
            };
            let gain = (bound - baseline) * uses - keep_value - c.bind_fee(g) as f64;
            // Keep the option to upgrade this particular piece before locking its grade.
            let base = Asset::Gear(cfg.recipe().base(g.kind));
            let missing = (cfg.recipe().copies(g) + i64::from(asset == base)
                - a.owned_gear(cfg.recipe().base(g.kind)))
            .max(0);
            if gain > best_gain
                && (a.can_feed_copies(g, cfg.recipe())
                    || c.plan_progression && (missing == 0 || ex.best(base, Side::Sell).is_some()))
            {
                let next = cfg.recipe().at_level(g, g.level + 1);
                let extra_fee = cfg.upgrade_charge(g) + c.bind_fee(next);
                if extra_fee <= a.cash {
                    let base = Asset::Gear(cfg.recipe().base(g.kind));
                    let higher = value_bound(next);
                    let later = if c.plan_progression {
                        let unit = ex.best(base, Side::Sell).map_or(0, |p| p + fee(p));
                        let held = cfg.recipe().copies(g) - missing;
                        let inputs = held
                            * self.mark(base).max(ex.best(base, Side::Buy).unwrap_or(0))
                            + missing * unit;
                        if extra_fee + missing * unit > a.cash {
                            f64::NEG_INFINITY
                        } else {
                            (higher - baseline)
                                * self.bound_uses(a, cfg, self.future_uses(a, cfg, 1))
                                - keep_value
                                - (extra_fee + inputs) as f64
                        }
                    } else {
                        let fodder = cfg.recipe().copies(g)
                            * self.mark(base).max(ex.best(base, Side::Buy).unwrap_or(0));
                        (higher - baseline.max(normal())) * (uses - 1.).max(0.)
                            - (extra_fee + sell + fodder) as f64
                    };
                    if later > gain {
                        continue;
                    }
                }
            }
            if gain > best_gain {
                if a.equipment_planner
                    && self
                        .upgrade_project(a, g.kind, cfg)
                        .is_some_and(|p| p.main == Some(g) && p.target > g.level)
                {
                    continue;
                }
                best_gain = gain;
                best = Some(g);
            }
        }
        best
    }

    /// Expected incremental value of the next entry over fighting unarmed,
    /// including the fraction of the piece's value at risk through wear.
    pub(crate) fn play_premium(&self, g: Gear, exit: i64, a: &Account, cfg: &Config) -> f64 {
        self.premium_over(g, exit, a, cfg, &Default::default())
    }
    fn premium_over(
        &self,
        g: Gear,
        exit: i64,
        a: &Account,
        cfg: &Config,
        baseline: &std::cell::OnceCell<f64>,
    ) -> f64 {
        if !a.can_equip(g.kind) {
            return 0.;
        }
        if self.championship.is_some() {
            let value = self
                .best_wager(Loadout::Equipped(g), false, exit as f64, a, cfg)
                .1;
            return (value - *baseline.get_or_init(|| self.permanent_option(a, cfg).1)).max(0.);
        }
        let bare = self.unarmed.expect("planners compete in open tournaments");
        let o = self.outlook(g);
        let extra = (o.prize_share - bare.prize_share) * self.purse as f64
            + (o.reward_weight - bare.reward_weight) * expected_drop(self.drops, a.patience);
        (extra - exit as f64 * (o.wear / f64::from(g.durability)).min(1.)).max(0.)
    }

    pub fn forge_ok(&self, kind: Kind, tick: u32, cfg: &Config) -> bool {
        if !cfg.adaptive_market
            || tick + cfg.purchase_delay_ticks.max(1) <= cfg.ticks - cfg.lock_ticks
        {
            return true;
        }
        let base = cfg.recipe().base(kind);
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
                value(cfg.recipe().at_level(main, main.level + 1)),
                value(main) + cfg.recipe().copies(main) * value(cfg.recipe().base(main.kind)),
                cfg.upgrade_charge(main),
            );
        }
        let material = self.resale.estimate(Asset::Material(main.kind)).0;
        let loose = main.points() - feed.map_or(0, Gear::points);
        worth_processing(
            value(cfg.recipe().at_level(main, main.level + 1)),
            value(main) + feed.map_or(0, value) + loose * material,
            cfg.upgrade_fee_cents,
        )
    }

    fn base_demand(
        &self,
        a: &Account,
        kind: Kind,
        cfg: &Config,
        drop_bid: f64,
        baseline: &std::cell::OnceCell<f64>,
    ) -> (f64, bool) {
        let base = cfg.recipe().base(kind);
        let play = self.account_use(a, base, cfg, drop_bid, baseline);
        if !cfg.beast_loot {
            return (play, false);
        }
        let ready = a.ready_gear(base);
        let premium = |g, exit| self.premium_over(g, exit, a, cfg, baseline);
        let upgrade_value = a
            .bag
            .keys()
            .filter_map(|asset| {
                let Asset::Gear(g) = *asset else { return None };
                if g.kind != kind
                    || a.ready_gear(g) == 0
                    || ready < cfg.recipe().copies(g) - 1 + i64::from(g == base)
                {
                    return None;
                }
                let new = cfg.recipe().at_level(g, g.level + 1);
                let extra_play =
                    premium(new, self.mark(Asset::Gear(new))) - premium(g, self.mark(*asset));
                Some(
                    (extra_play
                        + (self.mark(Asset::Gear(new)) - self.mark(*asset) - cfg.upgrade_charge(g))
                            as f64)
                        / cfg.recipe().copies(g) as f64,
                )
            })
            .fold(play, f64::max);
        match self.upgrade_project(a, kind, cfg) {
            Some(p) if p.missing > 0 => (upgrade_value.max(p.unit_budget), true),
            _ => (upgrade_value, false),
        }
    }

    // A locked piece cannot be the main of the next recipe. Price the entire
    // chain from a separate ordinary piece, including a fresh main if needed.
    fn upgrade_project(&self, a: &Account, kind: Kind, cfg: &Config) -> Option<UpgradeProject> {
        let c = self.championship?;
        if a.equipment_planner {
            return self.equipment_route(a, kind, cfg, c, &Default::default());
        }
        if c.plan_progression {
            return self.progression(a, kind, cfg, c);
        }
        let bound = a
            .permanent
            .keys()
            .filter(|g| g.kind == kind)
            .map(|g| g.level)
            .max()?;
        let target = bound + 1;
        let main = a
            .bag
            .keys()
            .filter_map(|s| match s {
                Asset::Gear(g) if g.kind == kind && a.ready_gear(*g) > 0 => Some(*g),
                _ => None,
            })
            .max_by_key(|g| (g.level, std::cmp::Reverse(g.durability)));
        let base = cfg.recipe().base(kind);
        let start = main.unwrap_or(base);
        if start.level >= target {
            return None;
        }
        let goal = cfg.recipe().at_level(start, target);
        let upgrades = i64::from(target - start.level);
        let horizon = cfg.ticks.saturating_sub(self.tick) / cfg.lock_ticks;
        let uses =
            (f64::from(horizon.min(12)) - upgrades as f64).max(0.) * (0.45 + 0.30 * a.patience);
        if uses == 0. {
            return None;
        }
        let fees = (start.level..target)
            .map(|level| cfg.upgrade_charge(Gear { level, ..start }))
            .sum::<i64>()
            + c.bind_fee(goal);
        if a.cash < fees {
            return None;
        }
        let copies = cfg.recipe().invested(goal.level) - cfg.recipe().invested(start.level)
            + i64::from(main.is_none());
        let missing = copies + i64::from(main == Some(base)) - a.owned_gear(base);
        let gain = self.best_wager(Loadout::Equipped(goal), true, 0., a, cfg).1
            - self.permanent_option(a, cfg).1;
        let main_cost = main.map_or(0, |g| self.mark(Asset::Gear(g)));
        let surplus = gain * uses - (fees + main_cost) as f64;
        (surplus > 0.).then_some(UpgradeProject {
            main,
            copies,
            missing,
            unit_budget: surplus / copies as f64,
            reserve_fee: fees,
            target,
            net_gain: None,
        })
    }
    // Estimate future entries from this bot's own participation. Rotating winds,
    // competing species and later upgrades shorten the useful life of a purchase.
    fn future_uses(&self, a: &Account, cfg: &Config, steps: u32) -> f64 {
        let lock = f64::from(cfg.lock_ticks);
        let rate = self.entry_rate(a, cfg);
        let idle = (1. - rate * lock).clamp(0.12, 1.);
        let ticks = f64::from(
            cfg.ticks
                .saturating_sub(self.tick)
                .saturating_sub(cfg.lock_ticks),
        );
        let delay = 9. * f64::from(steps) / idle;
        let games = (ticks - delay).max(0.) * rate;
        let useful_life = 18. + 24. * a.patience;
        -useful_life * (-games / useful_life).exp_m1() * (-delay * rate / useful_life).exp()
    }
    fn entry_rate(&self, a: &Account, cfg: &Config) -> f64 {
        (f64::from(a.stats.starts) + 4.)
            / (f64::from(self.tick) + 4. * (f64::from(cfg.lock_ticks) + 4.))
    }
    fn bound_uses(&self, a: &Account, cfg: &Config, games: f64) -> f64 {
        cfg.championship
            .and_then(|c| c.equipment_lifetime_ticks)
            .map_or(games, |life| {
                games
                    .min(f64::from(life / cfg.lock_ticks))
                    .min(1. + f64::from(life - cfg.lock_ticks) * self.entry_rate(a, cfg))
            })
    }
    // A current binding only competes for the part of a new binding's term it can still play.
    fn bound_baseline(&self, a: &Account, cfg: &Config, value: impl Fn(Loadout) -> f64) -> f64 {
        let bare = value(Loadout::Unarmed);
        let life = cfg.championship.and_then(|c| c.equipment_lifetime_ticks);
        let starts = |end: u32| {
            end.min(cfg.ticks)
                .saturating_add(1)
                .saturating_sub(self.tick + cfg.lock_ticks)
        };
        let horizon = life.map_or(1, |n| starts(self.tick + n).max(1));
        a.permanent
            .iter()
            .filter(|(g, _)| a.can_equip(g.kind))
            .map(|(&g, record)| {
                let overlap = record.expires_at.map_or(1., |end| {
                    f64::from(starts(end).min(horizon)) / f64::from(horizon)
                });
                bare + (value(Loadout::Equipped(g)) - bare) * overlap
            })
            .fold(bare, f64::max)
    }
    fn owned_main(&self, a: &Account, kind: Kind) -> Option<Gear> {
        a.bag
            .keys()
            .filter_map(|s| match *s {
                Asset::Gear(g) if g.kind == kind && a.ready_gear(g) > 0 => Some(g),
                _ => None,
            })
            .max_by_key(|g| (g.level, g.durability))
    }
    fn progression(
        &self,
        a: &Account,
        kind: Kind,
        cfg: &Config,
        c: Championship,
    ) -> Option<UpgradeProject> {
        if !a.can_equip(kind) {
            return None;
        }
        let base = cfg.recipe().base(kind);
        let main = self.owned_main(a, kind);
        let start = main.unwrap_or(base);
        let bound_level = a
            .permanent
            .keys()
            .filter(|g| g.kind == kind)
            .map(|g| g.level)
            .max();
        let target = if c.equipment_lifetime_ticks.is_some() {
            start.level + 1
        } else {
            (start.level + 1).max(bound_level.map_or(1, |l| l + 1))
        };
        let steps = target - start.level;
        let uses = self.future_uses(a, cfg, steps);
        if uses < 0.5 {
            return None;
        }
        let goal = cfg.recipe().at_level(start, target);
        let copies = cfg.recipe().invested(target) - cfg.recipe().invested(start.level)
            + i64::from(main.is_none());
        let missing = (copies + i64::from(main == Some(base)) - a.owned_gear(base)).max(0);
        let fees = (start.level..target)
            .map(|level| cfg.upgrade_charge(Gear { level, ..start }))
            .sum::<i64>();
        if fees > a.cash {
            return None;
        }
        let baseline = self.permanent_option(a, cfg).1;
        let value = |g| self.best_wager(Loadout::Equipped(g), true, 0., a, cfg).1;
        let lifespan = |g: Gear| (f64::from(g.durability) / self.outlook(g).wear).max(1.);
        let main_cost = main.map_or(0., |g| {
            let advantage = (value(g) - baseline).max(0.);
            let mut keep =
                (self.mark(Asset::Gear(g)) as f64).max(advantage * uses.min(lifespan(g)));
            if a.may_bind && c.bind_fee(g) <= a.cash && bound_level.is_none_or(|l| g.level > l) {
                keep = keep.max(
                    advantage * self.bound_uses(a, cfg, self.future_uses(a, cfg, 0))
                        - c.bind_fee(g) as f64,
                );
            }
            keep
        });
        let gain = value(goal) - baseline;
        let budget = |games: f64, fees: i64| {
            let value = (gain * games - main_cost - fees as f64) / copies as f64;
            if missing > 0 {
                value.min((a.cash - fees) as f64 / missing as f64)
            } else {
                value
            }
        };
        let mut reserve_fee = fees;
        let mut unit_budget = budget(uses.min(lifespan(goal)), fees);
        let binding = fees + c.bind_fee(goal);
        if a.may_bind && a.cash >= binding {
            let repeat = budget(self.bound_uses(a, cfg, uses), binding);
            if repeat > unit_budget {
                unit_budget = repeat;
                reserve_fee = binding;
            }
        }
        (unit_budget > 0.).then_some(UpgradeProject {
            main,
            copies,
            missing,
            unit_budget,
            reserve_fee,
            target,
            net_gain: None,
        })
    }
    pub(crate) fn source_upgrade(
        &self,
        id: usize,
        ex: &mut Exchange,
        cfg: &Config,
        tick: u32,
    ) -> bool {
        if ex.accounts[id].workshop.is_some()
            || if ex.accounts[id].equipment_planner {
                tick.saturating_add(cfg.purchase_delay_ticks.max(1)) > cfg.ticks - cfg.lock_ticks
            } else {
                tick + cfg.purchase_delay_ticks >= cfg.ticks - cfg.lock_ticks
            }
        {
            return false;
        }
        let a = &ex.accounts[id];
        let best = KINDS
            .into_iter()
            .filter_map(|kind| {
                let gear = cfg.recipe().base(kind);
                let asset = Asset::Gear(gear);
                let book = ex.books.get(&asset)?;
                let own = a.orders.get(&(asset, Side::Sell));
                let (ask, depth) = book.price_levels(Side::Sell).find_map(|(price, qty, _)| {
                    let outside = qty
                        - own
                            .filter(|o| o.side == Side::Sell && o.price == price)
                            .map_or(0, |o| o.qty);
                    (outside > 0).then_some((price, outside))
                })?;
                let p = self.upgrade_project(a, kind, cfg)?;
                let cost = ask + fee(ask);
                if p.missing <= 0 || (!a.equipment_planner && p.unit_budget < cost as f64) {
                    return None;
                }
                if a.equipment_planner {
                    let (limit, qty, gain) = equipment::material_order(
                        &p,
                        book,
                        a.orders.get(&(asset, Side::Buy)),
                        own,
                        a.cash,
                        ask,
                        depth,
                    )?;
                    return Some((gear, limit, qty, gain));
                }
                // Value all inputs, including stock we could sell or feed elsewhere.
                let held_cost = self.mark(asset).max(ex.best(asset, Side::Buy).unwrap_or(0));
                let surplus = p.unit_budget * p.copies as f64
                    - cost as f64 * p.missing as f64
                    - held_cost as f64 * (p.copies - p.missing) as f64;
                let qty = p.missing.min(depth).min((a.cash - p.reserve_fee) / cost);
                (surplus > 0. && qty > 0).then_some((gear, ask, qty, surplus))
            })
            .max_by(|a, b| a.3.total_cmp(&b.3));
        if a.equipment_planner
            && self.buy_match_gear(id, ex, cfg, tick, best.as_ref().map_or(0., |x| x.3))
        {
            return true;
        }
        if let Some((g, ask, qty, _)) = best {
            if ex.buy_for_upgrade(id, tick, g, ask, qty) {
                ex.accounts[id].workshop = Some((g.kind, tick + cfg.purchase_delay_ticks.max(1)));
                return true;
            }
        }
        false
    }
    fn valued_upgrade(
        &self,
        a: &Account,
        ex: &Exchange,
        cfg: &Config,
        kind: Kind,
    ) -> Option<(Gear, f64)> {
        let project = self.upgrade_project(a, kind, cfg)?;
        let main = project.main?;
        if !a.can_feed_copies(main, cfg.recipe()) {
            return None;
        }
        let base = Asset::Gear(cfg.recipe().base(kind));
        if let Some(gain) = project.net_gain {
            return Some((main, gain));
        }
        let opportunity = self.mark(base).max(ex.best(base, Side::Buy).unwrap_or(0));
        let gain = (project.unit_budget - opportunity as f64) * project.copies as f64;
        (gain > 0.).then_some((main, gain))
    }
    pub fn workshop_upgrade(
        &self,
        a: &Account,
        ex: &Exchange,
        cfg: &Config,
        kind: Kind,
    ) -> Option<Gear> {
        self.valued_upgrade(a, ex, cfg, kind).map(|p| p.0)
    }
    pub fn project_upgrade(&self, a: &Account, ex: &Exchange, cfg: &Config) -> Option<Gear> {
        KINDS
            .into_iter()
            .filter_map(|kind| self.valued_upgrade(a, ex, cfg, kind))
            .max_by(|a, b| a.1.total_cmp(&b.1))
            .map(|(g, _)| g)
    }
    fn account_use(
        &self,
        a: &Account,
        g: Gear,
        cfg: &Config,
        drop_bid: f64,
        baseline: &std::cell::OnceCell<f64>,
    ) -> f64 {
        if self.championship.is_none() {
            return self.use_value(g, cfg, drop_bid);
        }
        let gross = self.best_wager(Loadout::Equipped(g), true, 0., a, cfg).1;
        (gross - *baseline.get_or_init(|| self.permanent_option(a, cfg).1)).max(0.)
            * f64::from(g.durability)
            / self.outlook(g).wear
    }

    pub fn cancel_stale_at_close(&self, ex: &mut Exchange, eligible: &[bool]) {
        for (id, &active) in eligible.iter().enumerate() {
            if !active || ex.accounts[id].unlock > self.tick {
                continue;
            }
            let stale: Vec<_> = ex.accounts[id]
                .orders
                .iter()
                .filter_map(|(&(asset, side), o)| {
                    let mark = self.resale.estimate(asset).0;
                    let bad = match o.side {
                        Side::Buy => o.price + fee(o.price) > mark,
                        Side::Sell => o.price - fee(o.price) < mark,
                    };
                    bad.then_some((asset, side))
                })
                .collect();
            for (asset, side) in stale {
                ex.cancel_side(id, asset, side, self.tick);
            }
        }
    }

    // Compare executable prices across the five base pieces. Use the regular
    // inventory-aware reservation to set the actual limit after selecting one.
    fn market_opportunity(
        &self,
        delivery: &Self,
        a: &Account,
        ex: &Exchange,
        tick: u32,
        cfg: &Config,
        demand: impl Fn(&Self, Kind) -> (f64, bool),
    ) -> Option<(Asset, Side)> {
        let can_use = tick + cfg.purchase_delay_ticks.max(1) <= cfg.ticks - cfg.lock_ticks;
        KINDS
            .into_iter()
            .filter_map(|kind| {
                let gear = cfg.recipe().base(kind);
                let asset = Asset::Gear(gear);
                if [Side::Buy, Side::Sell]
                    .iter()
                    .any(|&s| a.orders.contains_key(&(asset, s)))
                {
                    return None;
                }
                let owned = a.qty(asset);
                let resale = self.mark(asset) as f64;
                let (useful, needs_inputs) = if a.can_equip(kind) {
                    demand(if owned == 0 { delivery } else { self }, kind)
                } else {
                    (resale * 0.9, false)
                };
                let value = (useful * 0.75 + resale * 0.25) / (0.9 + 0.15 * owned as f64);
                let ask = ex.best(asset, Side::Sell);
                // The scan has just priced the same upgrade route. Re-evaluate
                // only across a delivery change or for a different planner.
                let wants_more = owned > 0
                    && if a.equipment_planner && !a.can_equip(kind) {
                        false
                    } else if a.can_equip(kind) && cfg.beast_loot && std::ptr::eq(self, delivery) {
                        needs_inputs
                    } else {
                        delivery
                            .upgrade_project(a, kind, cfg)
                            .is_some_and(|p| p.missing > 0)
                    };
                if (owned == 0 || wants_more) && can_use {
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

    pub fn trade(
        &self,
        delivery: &Self,
        id: usize,
        tick: u32,
        ex: &mut Exchange,
        cfg: &Config,
        rng: &mut impl Rng,
    ) {
        let k = KINDS[rng.gen_range(0..KINDS.len())];
        let scan = cfg.adaptive_market && tick < cfg.ticks - cfg.lock_ticks && rng.gen_ratio(1, 3);
        if scan
            && !ex.accounts[id].procurement
            && cfg.championship.is_some_and(|c| c.plan_progression)
            && delivery.source_upgrade(id, ex, cfg, tick)
        {
            return;
        }
        let a = &ex.accounts[id];
        let drop_bid = expected_drop(self.drops, a.patience);
        // One immutable decision only. The scan and the chosen quote often
        // ask the same question. A wind/purse change requires a separate row.
        let values: [TradeValues; 2] = Default::default();
        let demand = |prices: &Self, kind: Kind| {
            let row = &values[usize::from(!std::ptr::eq(prices, self))];
            *row.demand[kind as usize]
                .get_or_init(|| prices.base_demand(a, kind, cfg, drop_bid, &row.baseline))
        };
        let opportunity = if scan {
            self.market_opportunity(delivery, a, ex, tick, cfg, demand)
        } else {
            None
        };
        let asset = opportunity.map_or_else(
            || {
                if cfg.recipe() == Recipe::FiveLevelTiers {
                    Asset::Gear(cfg.recipe().base(k))
                } else {
                    pick_asset(k, a, ex, cfg, rng)
                }
            },
            |(asset, _)| asset,
        );
        if cfg.recipe() == Recipe::FiveLevelTiers
            && [Side::Buy, Side::Sell]
                .into_iter()
                .filter_map(|side| a.orders.get(&(asset, side)))
                .any(|o| {
                    (o.for_upgrade && tick - o.posted < cfg.lock_ticks)
                        || (o.volume_probe && tick - o.posted < 2)
                })
        {
            return;
        }
        let k = asset.kind();
        let owned = a.qty(asset) + a.orders.get(&(asset, Side::Sell)).map_or(0, |o| o.qty);
        let kind_gears: i64 = a
            .bag
            .iter()
            .filter(|(s, _)| matches!(s,Asset::Gear(g) if g.kind==k))
            .map(|(_, n)| n)
            .sum::<i64>()
            + a.orders
                .iter()
                .filter(|((s, _), o)| {
                    o.side == Side::Sell && matches!(s,Asset::Gear(g) if g.kind==k)
                })
                .map(|(_, o)| o.qty)
                .sum::<i64>();
        let lot = match asset {
            Asset::Gear(_) => 1,
            Asset::Material(_) => cfg.recipe().base(k).points(),
        };
        let lots = owned as f64 / lot as f64;
        let sell = opportunity.map_or_else(
            || owned > 0 && rng.gen_bool((0.40 + 0.16 * lots).min(0.92)),
            |(_, side)| side == Side::Sell,
        );
        let play_prices = if sell { self } else { delivery };
        let use_price = if !a.can_equip(k) {
            self.mark(asset) as f64 * if sell { 0.95 } else { 0.80 }
        } else if cfg.beast_loot && asset == Asset::Gear(cfg.recipe().base(k)) {
            demand(play_prices, k).0
        } else if let Asset::Gear(g) = asset {
            play_prices.account_use(a, g, cfg, drop_bid, &Default::default())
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
            if a.procurement
                && a.workshop.is_some_and(|(kind, _)| asset.kind() == kind)
                && (asset == Asset::Gear(cfg.recipe().base(k))
                    || self
                        .owned_main(a, k)
                        .is_some_and(|g| asset == Asset::Gear(g) && a.owned_gear(g) == 1))
            {
                return;
            }
            // Each partial execution can be one unit and incur a whole cent in fees.
            if a.match_purchase
                .is_some_and(|(g, _, _)| asset == Asset::Gear(g) && a.owned_gear(g) == 1)
            {
                return;
            }
            let net = reservation.max(1);
            let ask = gross_ask(net);
            if cfg
                .championship
                .is_some_and(|c| c.base_market && c.volume_probing)
                && owned > 1
            {
                if let Some(price) = a
                    .last_ask_fill
                    .get(&asset)
                    .filter(|f| {
                        f.recent_fast(tick) && a.last_probe[k as usize].is_none_or(|t| f.tick > t)
                    })
                    .and_then(|f| {
                        self.supplies[k as usize].probe_price(
                            ex.books.get(&asset)?,
                            a.orders.get(&(asset, Side::Buy)),
                            a.orders.get(&(asset, Side::Sell)),
                            *f,
                            ask,
                        )
                    })
                {
                    ex.probe(id, tick, asset, price);
                    return;
                }
            }
            let price = if let Some(view) = &view {
                view.ask(a, asset, tick, ask, cfg.purse_cents / 2)
            } else {
                ex.best(asset, Side::Buy)
                    .filter(|&p| p - fee(p) >= net)
                    .unwrap_or(ask)
            };
            (
                Side::Sell,
                price,
                if cfg.recipe() == Recipe::FiveLevelTiers {
                    (1 + owned / 4).min(20).min(owned)
                } else {
                    owned.min(lot)
                },
            )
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
    let base = Asset::Gear(cfg.recipe().base(k));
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
