mod procurement;

// These two inputs are identical across all candidate species for one account.
#[derive(Default)]
pub(super) struct RouteValues {
    baseline: std::cell::OnceCell<f64>,
    remaining: std::cell::OnceCell<f64>,
}

use super::*;

#[derive(Clone, Default)]
pub(super) struct Supply {
    asks: Vec<(i64, i64)>,
    bids: Vec<(i64, i64)>,
    // Cumulative traded quantities by price, from the eight previous completed ticks.
    prints: Vec<(i64, i64)>,
    lifted: Vec<(i64, i64)>,
}

fn cumulative(prices: BTreeMap<i64, i64>) -> Vec<(i64, i64)> {
    let mut volume = 0;
    prices
        .into_iter()
        .map(|(price, qty)| {
            volume += qty;
            (price, volume)
        })
        .collect()
}

impl Supply {
    fn restock_ticks(&self, qty: i64, limit: i64) -> u32 {
        let end = self.prints.partition_point(|&(price, _)| price <= limit);
        let units = end.checked_sub(1).map_or(0, |i| self.prints[i].1);
        if units == 0 {
            return u32::MAX;
        }
        u32::try_from((qty * 8 + units - 1) / units).unwrap_or(u32::MAX)
    }
    pub(super) fn wait_price(&self, qty: i64, wait: u32) -> Option<i64> {
        let volume = self.prints.last()?.1;
        // Target the price at which enough volume normally trades within the waiting window.
        let needed = (qty * 8 / i64::from(wait.max(1))).clamp((volume / 4).max(1), volume);
        Some(self.prints[self.prints.partition_point(|&(_, n)| n < needed)].0)
    }

    pub(super) fn probe_price(
        &self,
        book: &market::book::StockMarket,
        bid: Option<&Order>,
        ask: Option<&Order>,
        last_fill: crate::adaptive::AskFill,
        floor: i64,
    ) -> Option<i64> {
        let volume = self.lifted.last()?.1;
        // Try one unit. A fivefold step at four cents is only sixteen additional cents.
        let candidate = last_fill
            .price
            .saturating_add(
                last_fill
                    .price
                    .saturating_mul(4)
                    .min(16)
                    .max(last_fill.price / 12)
                    .max(1),
            )
            .max(floor)
            .max(outside(book, Side::Buy, bid).unwrap_or(0).saturating_add(1));
        let low = self.lifted.partition_point(|&(p, _)| p < candidate);
        let paid_above = volume - low.checked_sub(1).map_or(0, |i| self.lifted[i].1);
        let ahead: i64 = book
            .price_levels(Side::Sell)
            .take_while(|&(p, _, _)| p <= candidate)
            .map(|(p, n, _)| {
                n - ask
                    .filter(|o| o.side == Side::Sell && o.price == p)
                    .map_or(0, |o| o.qty)
            })
            .sum();
        let at_last = self.lifted.partition_point(|&(p, _)| p < last_fill.price);
        let recently_bought = volume - at_last.checked_sub(1).map_or(0, |i| self.lifted[i].1);
        // A busy low-priced book can discover a new price even before the first
        // higher print. Require both turnover and still-funded demand near the last sale.
        let bids: i64 = book
            .price_levels(Side::Buy)
            .rev()
            .take_while(|&(p, _, _)| p >= last_fill.price)
            .map(|(p, n, _)| {
                n - bid
                    .filter(|o| o.side == Side::Buy && o.price == p)
                    .map_or(0, |o| o.qty)
            })
            .sum();
        (paid_above >= 4 * (ahead + 1) || (recently_bought >= 8 * (ahead + 1) && bids > ahead))
            .then_some(candidate)
    }
}

pub(super) fn supplies(ex: &Exchange, enabled: bool, tick: u32) -> [Supply; 5] {
    KINDS.map(|kind| {
        if enabled {
            if let Some(book) = ex.books.get(&Asset::Gear(ex.recipe.base(kind))) {
                let mut prints = BTreeMap::new();
                let mut lifted = BTreeMap::new();
                if ex.recipe == Recipe::FiveLevelTiers {
                    for trade in book
                        .tape
                        .iter()
                        .rev()
                        .take_while(|t| t.tick >= tick.saturating_sub(8))
                        .filter(|t| t.tick < tick)
                    {
                        *prints.entry(trade.price).or_default() += trade.qty;
                        if trade.aggressor == Side::Buy {
                            *lifted.entry(trade.price).or_default() += trade.qty;
                        }
                    }
                }
                return Supply {
                    prints: cumulative(prints),
                    lifted: cumulative(lifted),
                    asks: book
                        .price_levels(Side::Sell)
                        .map(|(p, n, _)| (p, n))
                        .collect(),
                    bids: book
                        .price_levels(Side::Buy)
                        .rev()
                        .map(|(p, n, _)| (p, n))
                        .collect(),
                };
            }
        }
        Supply::default()
    })
}

// Include fees on every possible partial fill and exclude the buyer's own offer.
pub(super) fn acquisition(
    levels: impl Iterator<Item = (i64, i64)>,
    missing: i64,
    own: Option<&Order>,
) -> Option<(i64, i64)> {
    let (cost, limit, filled) = sweep(levels, missing, own)?;
    (filled == missing).then_some((cost, limit))
}

fn sweep(
    levels: impl Iterator<Item = (i64, i64)>,
    wanted: i64,
    own: Option<&Order>,
) -> Option<(i64, i64, i64)> {
    let mut missing = wanted;
    let mut cost = 0i64;
    let mut limit = 0;
    for (price, qty) in levels {
        if missing == 0 {
            break;
        }
        let own = own.filter(|o| o.side == Side::Sell && o.price == price);
        let take = missing.min((qty - own.map_or(0, |o| o.qty)).max(0));
        if take > 0 {
            cost = cost.checked_add(take.checked_mul(price.checked_add(fee(price))?)?)?;
            limit = price;
            missing -= take;
        }
    }
    Some((cost, limit, wanted - missing))
}
// Inventory committed to a recipe forgoes only proceeds backed by external bids.
fn liquidation(
    levels: impl Iterator<Item = (i64, i64)>,
    mut left: i64,
    own: Option<&Order>,
) -> i64 {
    let mut proceeds = 0;
    for (price, qty) in levels {
        if left == 0 {
            break;
        }
        let own = own.filter(|o| o.side == Side::Buy && o.price == price);
        let take = left.min((qty - own.map_or(0, |o| o.qty)).max(0));
        proceeds += (price - fee(price)) * take;
        left -= take;
    }
    proceeds
}

pub(super) fn material_order(
    p: &UpgradeProject,
    book: &market::book::StockMarket,
    bid: Option<&Order>,
    ask_order: Option<&Order>,
    cash: i64,
    ask: i64,
    depth: i64,
) -> Option<(i64, i64, f64)> {
    let (spend, limit) = acquisition(
        book.price_levels(Side::Sell).map(|(p, n, _)| (p, n)),
        p.missing,
        ask_order,
    )?;
    let forgone = liquidation(
        book.price_levels(Side::Buy).rev().map(|(p, n, _)| (p, n)),
        p.copies - p.missing,
        bid,
    );
    let gain = p.unit_budget * p.copies as f64 - spend as f64 - forgone as f64;
    let budget = cash - p.reserve_fee;
    if gain <= 0. || spend > budget {
        return None;
    }
    // Matching reserves the whole order at its limit before refunding improvement.
    if p.missing <= budget / (limit + fee(limit)) {
        return Some((limit, p.missing, gain));
    }
    let qty = p.missing.min(depth).min(budget / (ask + fee(ask)));
    (qty > 0).then_some((ask, qty, gain))
}

fn outside(book: &market::book::StockMarket, side: Side, own: Option<&Order>) -> Option<i64> {
    let best = book.best(side)?;
    let Some(own) = own.filter(|o| o.side == side && o.price == best) else {
        return Some(best);
    };
    let mut levels = book.price_levels(side);
    let mut next = || {
        if side == Side::Sell {
            levels.next()
        } else {
            levels.next_back()
        }
    };
    if next()?.1 > own.qty {
        Some(best)
    } else {
        next().map(|l| l.0)
    }
}

impl Prices {
    // Replacement and resale are priced from observations available to this player.
    // An illiquid grade's opening material reference cannot be cashed out.
    pub(super) fn equipment_exit(&self, a: &Account, ex: &Exchange, g: Gear) -> i64 {
        let asset = Asset::Gear(g);
        let receipt = a
            .match_purchase
            .filter(|(bought, _, _)| *bought == g)
            .map(|(_, cost, _)| cost);
        let Some(book) = ex.books.get(&asset) else {
            return receipt.unwrap_or(0);
        };
        let bid_order = a.orders.get(&(asset, Side::Buy));
        let ask_order = a.orders.get(&(asset, Side::Sell));
        let bid = outside(book, Side::Buy, bid_order).unwrap_or(0);
        let (mark, _, method) = self.resale.estimate(asset);
        let observed = receipt.or_else(|| (method != "discounted_material").then_some(mark));
        let replace = outside(book, Side::Sell, ask_order);
        let wear = observed
            .map(|v| replace.map_or(v, |r| v.min(r)))
            .unwrap_or(0);
        (bid - fee(bid)).max(wear)
    }

    pub(super) fn buy_match_gear(
        &self,
        id: usize,
        ex: &mut Exchange,
        cfg: &Config,
        tick: u32,
        project_gain: f64,
    ) -> bool {
        let a = &ex.accounts[id];
        if a.match_purchase.is_some() {
            return false;
        }
        let baseline = self.owned_entry(a, ex, cfg).1;
        let mut best = None;
        let mut best_gain = project_gain;
        for (&asset, book) in &ex.books {
            let Asset::Gear(g) = asset else { continue };
            if g.level == 0 || !a.can_equip(g.kind) || a.owned_gear(g) != 0 {
                continue;
            }
            let Some(ask) = outside(book, Side::Sell, a.orders.get(&(asset, Side::Sell))) else {
                continue;
            };
            let cost = ask + fee(ask);
            if cost > a.cash {
                continue;
            }
            // Charge the entire purchase to one game. Even a one-durability piece
            // can play the complete bracket. Re-evaluate with the cash left for a wager.
            let (_, play) =
                self.wager_with(Loadout::Equipped(g), Some(0.), a, cfg, a.cash - cost, false);
            let gain = play - baseline - cost as f64;
            if gain > best_gain {
                best_gain = gain;
                best = Some((g, ask, cost));
            }
        }
        let Some((g, ask, cost)) = best else {
            return false;
        };
        if !ex.quote(id, tick, Asset::Gear(g), Side::Buy, ask, 1) {
            return false;
        }
        let a = &mut ex.accounts[id];
        a.match_buys += 1;
        a.match_purchase = Some((
            g,
            cost,
            tick.saturating_add(cfg.purchase_delay_ticks)
                .saturating_add(cfg.lock_ticks.saturating_mul(2)),
        ));
        true
    }

    // Compare complete routes, including the lower grades which can be
    // unattractive in isolation. A lasting upgrade is valued at neutral wind.
    pub(super) fn equipment_route(
        &self,
        a: &Account,
        kind: Kind,
        cfg: &Config,
        c: Championship,
        common: &RouteValues,
    ) -> Option<UpgradeProject> {
        if !a.can_equip(kind) {
            return None;
        }
        let base = cfg.recipe().base(kind);
        let main = self.owned_main(a, kind);
        if main.is_some() && a.match_purchase.is_some_and(|(g, _, _)| Some(g) == main) {
            return None;
        }
        let start = main.unwrap_or(base);
        let asset = Asset::Gear(base);
        let supply = &self.supplies[kind as usize];
        let bid_order = a.orders.get(&(asset, Side::Buy));
        let ask_order = a.orders.get(&(asset, Side::Sell));
        let held = a.owned_gear(base) - i64::from(main == Some(base));
        let budget = a.cash
            + bid_order
                .filter(|o| c.base_market && o.side == Side::Buy)
                .map_or(0, |o| (o.price + fee(o.price)) * o.qty);
        let bound = a
            .permanent
            .keys()
            .filter(|g| g.kind == kind)
            .map(|g| g.level)
            .max();
        let first = if c.equipment_lifetime_ticks.is_some() {
            start.level + 1
        } else {
            (start.level + 1).max(bound.map_or(1, |l| l + 1))
        };
        let value = |gear, cash| self.wager_with(gear, None, a, cfg, cash, true).1;
        let baseline = *common
            .baseline
            .get_or_init(|| self.bound_baseline(a, cfg, |gear| value(gear, a.cash)));
        let remaining = *common.remaining.get_or_init(|| self.future_uses(a, cfg, 0));
        let life = |g: Gear| (f64::from(g.durability) / self.outlook(g).wear).max(1.);
        // Another ordinary piece can be saved for later. Charge its displaced play
        // only for tables that both pieces would need within the remaining horizon.
        let alternative = if a.procurement {
            a.bag
                .keys()
                .filter_map(|asset| {
                    let Asset::Gear(g) = *asset else { return None };
                    if !a.can_equip(g.kind)
                        || a.ready_gear(g) <= i64::from(main == Some(g))
                        || g == base
                    {
                        return None;
                    }
                    let premium = (value(Loadout::Equipped(g), a.cash) - baseline).max(0.);
                    Some((premium, life(g).min(remaining)))
                })
                .max_by(|x, y| (x.0 * x.1).total_cmp(&(y.0 * y.1)))
        } else {
            None
        };
        let material_exit = |qty| liquidation(supply.bids.iter().copied(), qty, bid_order);
        let keep = main.map_or(0., |g| {
            let advantage = (value(Loadout::Equipped(g), a.cash) - baseline).max(0.);
            let (mark, _, method) = self.resale.estimate(Asset::Gear(g));
            let sale = if g == base {
                material_exit(1)
            } else if method == "discounted_material" {
                0
            } else {
                mark
            };
            let usual = (sale as f64).max(advantage * remaining.min(life(g)));
            if a.may_bind && bound.is_none_or(|l| g.level > l) && c.bind_fee(g) <= a.cash {
                usual.max(advantage * self.bound_uses(a, cfg, remaining) - c.bind_fee(g) as f64)
            } else {
                usual
            }
        });
        let mut best = None;
        let mut best_gain = 0.;
        let mut fees: i64 = (start.level..first)
            .map(|level| cfg.upgrade_charge(Gear { level, ..start }))
            .sum();
        let invested_start = cfg.recipe().invested(start.level);
        for target in first..=first + 5 {
            let goal = cfg.recipe().at_level(start, target);
            let copies = cfg.recipe().invested(target) - invested_start + i64::from(main.is_none());
            let missing = (copies - held).max(0);
            let patient_price = (cfg.recipe() == Recipe::FiveLevelTiers)
                .then(|| supply.wait_price(missing, cfg.lock_ticks))
                .flatten();
            let Some((mut procurement, last, filled)) = sweep(
                supply
                    .asks
                    .iter()
                    .copied()
                    .take_while(|&(p, _)| patient_price.is_none_or(|cap| p <= cap)),
                missing,
                ask_order,
            ) else {
                break;
            };
            if filled < missing {
                if !a.procurement || filled == 0 && patient_price.is_none() {
                    break;
                }
                // A partial basket is an estimate. Reprice the unfilled part each visit.
                let price = patient_price.unwrap_or_else(|| self.restock_price(asset, last));
                procurement += (missing - filled) * (price + fee(price));
            }
            if procurement > budget - fees {
                break;
            }
            let steps = target - start.level;
            let last_start = cfg.ticks - cfg.lock_ticks;
            let ready = self
                .tick
                .saturating_add(if missing > 0 {
                    cfg.purchase_delay_ticks
                } else {
                    0
                })
                .saturating_add(steps);
            let ready = if filled < missing {
                ready.saturating_add(
                    patient_price.map_or(cfg.purchase_delay_ticks.max(1), |limit| {
                        supply.restock_ticks(missing - filled, limit)
                    }),
                )
            } else {
                ready
            };
            if ready > last_start {
                break;
            }
            // Workshop continuation runs each free tick with all material on hand.
            let games =
                remaining.min(1. + f64::from(last_start - ready) / f64::from(cfg.lock_ticks));
            let invested = procurement as f64 + material_exit(copies - missing) as f64;
            let mut ordinary = None;
            for (reserve, uses) in [
                (fees, games.min(life(goal))),
                (fees + c.bind_fee(goal), self.bound_uses(a, cfg, games)),
            ] {
                if (reserve != fees && !a.may_bind) || procurement > budget - reserve {
                    continue;
                }
                // Binding only reduces available cash. If the optimal stake
                // still fits and a crown has the same value, it stays optimal.
                let cash = budget - reserve - procurement;
                let play = match ordinary {
                    Some((stake, score))
                        if stake <= cash
                            && (a.crown_value == 0.
                                || a.title_value(cash, self.tick, cfg)
                                    == a.title_value(
                                        budget - fees - procurement,
                                        self.tick,
                                        cfg,
                                    )) =>
                    {
                        score
                    }
                    _ => {
                        let (entry, score) =
                            self.wager_with(Loadout::Equipped(goal), None, a, cfg, cash, true);
                        let play = score - baseline;
                        ordinary = Some((entry.stake, play));
                        play
                    }
                };
                let displaced = alternative.map_or(0., |(premium, lifetime)| {
                    let overlap = (uses + lifetime - games).max(0.).min(uses.min(lifetime));
                    play.max(0.).min(premium) * overlap
                });
                let total = play * uses - keep - reserve as f64 - displaced;
                let gain = total - invested;
                if gain > best_gain {
                    best_gain = gain;
                    best = Some(UpgradeProject {
                        main,
                        copies,
                        missing,
                        reserve_fee: reserve,
                        unit_budget: total / copies as f64,
                        target,
                        net_gain: Some(gain),
                    });
                }
            }
            fees += cfg.upgrade_charge(goal);
        }
        best
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::arena::{Ledger, Table};

    #[test]
    fn shared_forecasts_match_direct_calculation_across_wind_and_cache_boundaries() {
        let cfg: Config = toml::from_str(include_str!("../../scenarios/v16.toml")).unwrap();
        let c = cfg.championship.unwrap();
        let mut ex = Exchange::new(vec![Account::new(100_000)], 0, 1);
        ex.fight_history.observe(0.55, 2, false);
        ex.fight_history.observe(0.75, 3, true);
        ex.mean_stake = 34_567;
        let tick = c.wind_ticks - 1;
        let prices = History::default().prices(&Appearances::new(), tick, &cfg, &ex);
        let delivery = prices.at_delivery(tick, &cfg).unwrap();
        assert_ne!(prices.wind, delivery.wind);
        for p in [&prices, &delivery] {
            for kind in KINDS {
                for level in [0, 6, 7] {
                    let gear = Loadout::Equipped(Gear {
                        kind,
                        level,
                        durability: 1,
                    });
                    for stake in c.wagers_cents.into_iter().chain([123]) {
                        let forecast = p.entry_forecast(Entry {
                            gear,
                            stake,
                            permanent: true,
                        });
                        let raw = p.field_probability(gear, stake, Some(c));
                        assert_eq!(forecast.raw, raw);
                        assert_eq!(
                            forecast.rounds,
                            ex.fight_history.chances(raw, c.duel_win_bounds())
                        );
                    }
                }
            }
        }
    }

    #[test]
    fn a_scheduled_purse_changes_delivery_value_inside_one_wind() {
        let (mut cfg, ex) = setup();
        cfg.purse_range_cents = Some([600_000, 1_000_000]);
        let tick = 1;
        let now = History::default().prices(&Appearances::new(), tick, &cfg, &ex);
        let future = now.at_delivery(tick, &cfg).unwrap();
        assert_eq!(now.wind, future.wind);
        assert_eq!(future.purse, cfg.purse_at(tick + cfg.purchase_delay_ticks));
        let value = |p: &Prices| {
            p.wager_with(Loadout::Unarmed, Some(0.), &ex.accounts[0], &cfg, 0, false)
                .1
        };
        assert!(value(&future) > value(&now));
    }

    #[test]
    fn probe_uses_completed_volume_and_funded_demand_beyond_the_last_price() {
        let base = Recipe::FiveLevelTiers.base(Kind::Mouse);
        let asset = Asset::Gear(base);
        let mut ex = Exchange::new((0..4).map(|_| Account::new(10000)).collect(), 0, 1);
        ex.recipe = Recipe::FiveLevelTiers;
        ex.adaptive = true;
        ex.accounts[0].add(asset, 20);
        assert!(ex.quote(0, 0, asset, Side::Sell, 4, 10));
        assert!(ex.quote(1, 0, asset, Side::Buy, 4, 10));
        assert!(ex.quote(2, 0, asset, Side::Buy, 4, 5));
        let previous = ex.accounts[0].last_ask_fill[&asset];
        let probe = |ex: &Exchange, tick| {
            supplies(ex, true, tick)[Kind::Mouse as usize].probe_price(
                &ex.books[&asset],
                None,
                None,
                previous,
                4,
            )
        };
        assert_eq!(probe(&ex, 0), None);
        assert_eq!(probe(&ex, 1), Some(20));
        assert!(ex.probe(0, 1, asset, 20));
        assert_eq!(probe(&ex, 2), None); // Even one unit ahead is too much for this flow.
        assert!(ex.quote(3, 3, asset, Side::Buy, 20, 1));
        assert_eq!(ex.quote_stats.volume_probes, 1);
        assert_eq!(ex.quote_stats.volume_probe_fills_within_two, 1);
        assert_eq!(probe(&ex, 12), None);
    }

    fn setup() -> (Config, Exchange) {
        let mut cfg: Config = toml::from_str(include_str!("../../scenarios/v11.toml")).unwrap();
        cfg.ticks = 2400;
        let mut ex = Exchange::new(
            (0..8)
                .map(|_| Account::new(cfg.opening_cash_cents))
                .collect(),
            0,
            5,
        );
        ex.recipe = cfg.recipe();
        ex.base_prices = cfg.base_prices_cents;
        ex.accounts[0].equipment_planner = true;
        (cfg, ex)
    }

    #[test]
    fn a_cheap_one_durability_finished_piece_can_be_bought_for_the_final_table() {
        let (cfg, mut ex) = setup();
        let gear = Gear {
            level: 6,
            durability: 1,
            kind: Kind::Leopard,
        };
        ex.accounts[1].add(Asset::Gear(gear), 1);
        let buy_tick = cfg.ticks - cfg.lock_ticks - 5;
        ex.quote(1, buy_tick, Asset::Gear(gear), Side::Sell, 7, 1);
        let p = History::default().prices(&Appearances::new(), buy_tick, &cfg, &ex);
        assert!(!p.source_upgrade(0, &mut ex, &cfg, buy_tick + 1));
        assert!(p.source_upgrade(0, &mut ex, &cfg, buy_tick));
        assert_eq!(ex.accounts[0].cash, cfg.opening_cash_cents - 8);
        assert_eq!(ex.accounts[0].ready_gear(gear), 0);
        ex.accounts[0].mature(buy_tick + 5);
        let choice = p.owned_entry(&ex.accounts[0], &ex, &cfg).0;
        assert_eq!(choice.gear, Loadout::Equipped(gear));
        assert!(!choice.permanent);
        let mut seats: Vec<_> = (0..8)
            .map(|id| (id, Entry::from(Loadout::Unarmed)))
            .collect();
        seats[0].1 = choice;
        Table::open(
            1,
            buy_tick + 5,
            &seats,
            &mut ex,
            &cfg,
            &mut Ledger::default(),
        );
        assert_eq!(
            (ex.accounts[0].match_buys, ex.accounts[0].match_uses),
            (1, 1)
        );
    }

    #[test]
    fn last_missing_copy_is_affordable_when_the_whole_project_pays() {
        let (_, mut ex) = setup();
        let g = Gear::new(Kind::Tiger);
        let asset = Asset::Gear(g);
        ex.accounts[1].add(asset, 1);
        assert!(ex.quote(1, 1, asset, Side::Sell, 50, 1));
        let project = UpgradeProject {
            main: Some(g),
            copies: 5,
            missing: 1,
            unit_budget: 20.,
            reserve_fee: 100,
            target: 4,
            net_gain: Some(49.),
        };
        assert_eq!(
            material_order(&project, &ex.books[&asset], None, None, 151, 50, 1),
            Some((50, 1, 49.))
        );
        assert!(material_order(&project, &ex.books[&asset], None, None, 150, 50, 1).is_none());
    }

    #[test]
    fn plan_can_cross_uncompetitive_grades_and_accounts_for_limited_depth() {
        let (cfg, mut ex) = setup();
        let base = Gear::new(Kind::Leopard);
        ex.accounts[0].add(Asset::Gear(base), 1);
        ex.accounts[0].permanent.insert(
            Gear {
                level: 3,
                ..Gear::new(Kind::Lion)
            },
            BoundRecord::default(),
        );
        ex.accounts[0].crown_value = (cfg.purse_cents * 2) as f64;
        ex.accounts[1].add(Asset::Gear(base), 40);
        ex.quote(1, 0, Asset::Gear(base), Side::Sell, 2, 40);
        let field = Appearances::from([(Some((Kind::Lion, 3)), 100)]);
        let p = History::default().prices(&field, 0, &cfg, &ex);
        let plan = p
            .upgrade_project(&ex.accounts[0], Kind::Leopard, &cfg)
            .unwrap();
        assert!(plan.target >= 5);
        assert_eq!(plan.missing, cfg.recipe().invested(plan.target) - 1);
        ex.cancel(1, Asset::Gear(base), 0);
        ex.quote(1, 0, Asset::Gear(base), Side::Sell, 2, 1);
        let p = History::default().prices(&field, 0, &cfg, &ex);
        assert!(p
            .upgrade_project(&ex.accounts[0], Kind::Leopard, &cfg)
            .is_none());
    }

    #[test]
    fn resting_fill_invalidates_a_cached_empty_upgrade_route() {
        let (mut cfg, initial) = setup();
        cfg.graded_durability = true;
        cfg.procurement_percent = 100;
        cfg.upgrade_fee_cents = 1;
        cfg.purchase_delay_ticks = 0;
        let mut ex = Exchange::new(initial.accounts, 0, 0);
        ex.recipe = cfg.recipe();
        ex.base_prices = cfg.base_prices_cents;
        let base = Gear::new(Kind::Leopard);
        let main = ex.recipe.at_level(base, 6);
        let qty = ex.recipe.copies(main);
        ex.accounts[0].procurement = true;
        ex.accounts[0].may_bind = false;
        ex.accounts[0].add(Asset::Gear(main), 1);
        ex.accounts[1].add(Asset::Gear(base), qty);
        assert!(ex.quote(0, 999, Asset::Gear(base), Side::Buy, 3, qty));
        let field = Appearances::from([(Some((Kind::Lion, 6)), 100)]);
        let mut p = History::default().prices(&field, 1000, &cfg, &ex);
        p.routes = p.plan_routes(&ex.accounts, &cfg);
        assert!(p.routes[0].as_ref().unwrap().projects[base.kind as usize].is_none());
        assert!(ex.quote(1, 1000, Asset::Gear(base), Side::Sell, 3, qty));
        assert!(matches!(
            p.prepare_entry(&p, 0, &mut ex, &cfg, true,None),
            Preparation::Upgrade(g) if g == main
        ));
    }

    #[test]
    fn partial_baskets_mature_before_the_main_can_be_upgraded() {
        let (mut cfg, mut ex) = setup();
        cfg.graded_durability = true;
        cfg.procurement_percent = 100;
        cfg.upgrade_fee_cents = 1;
        ex.recipe = cfg.recipe();
        let base = Gear::new(Kind::Leopard);
        let main = ex.recipe.at_level(base, 6);
        ex.accounts[0].equipment_planner = true;
        ex.accounts[0].procurement = true;
        ex.accounts[0].may_bind = false;
        ex.accounts[0].add(Asset::Gear(main), 1);
        ex.accounts[1].add(Asset::Gear(base), 16);
        let mut history = History::default();
        let field = Appearances::from([(Some((Kind::Lion, 6)), 100)]);
        for tick in [1000, 1005] {
            ex.accounts[0].mature(tick);
            assert!(ex.quote(1, tick, Asset::Gear(base), Side::Sell, 3, 8));
            let p = history.prices(&field, tick, &cfg, &ex);
            p.prepare_entry(&p, 0, &mut ex, &cfg, true, None);
            assert_eq!(
                ex.accounts[0].owned_gear(base),
                if tick == 1000 { 8 } else { 16 }
            );
            assert!(!ex.upgrade_with_copies(0, tick, main, &cfg));
        }
        assert!(ex.accounts[0].partial_purchases >= 1);
        ex.accounts[0].mature(1010);
        let p = history.prices(&field, 1010, &cfg, &ex);
        assert!(
            matches!(p.prepare_entry(&p, 0, &mut ex, &cfg, true,None), Preparation::Upgrade(g) if g == main)
        );
        assert!(ex.upgrade_with_copies(0, 1010, main, &cfg));
        assert_eq!(ex.accounts[0].ready_gear(ex.recipe.at_level(main, 7)), 1);
    }

    #[test]
    fn workshop_can_fund_a_bid_before_there_is_another_seller() {
        let cfg: Config = toml::from_str(include_str!("../../scenarios/v13.toml")).unwrap();
        let mut ex = Exchange::new(
            (0..8)
                .map(|_| Account::new(cfg.opening_cash_cents))
                .collect(),
            0,
            1,
        );
        ex.recipe = cfg.recipe();
        ex.adaptive = true;
        let base = ex.recipe.base(Kind::Leopard);
        let main = ex.recipe.at_level(base, 6);
        let asset = Asset::Gear(base);
        ex.accounts[0].procurement = true;
        ex.accounts[0].equipment_planner = true;
        ex.accounts[0].add(Asset::Gear(main), 1);
        ex.accounts[1].add(asset, 100);
        assert!(ex.quote(1, 999, asset, Side::Sell, 4, 100));
        assert!(ex.quote(2, 999, asset, Side::Buy, 4, 100));
        assert_eq!(ex.best(asset, Side::Sell), None);
        let field = Appearances::from([(Some((Kind::Lion, 6)), 100)]);
        let p = History::default().prices(&field, 1000, &cfg, &ex);
        p.prepare_entry(&p, 0, &mut ex, &cfg, true, None);
        let order = ex.accounts[0].orders[&(asset, Side::Buy)];
        assert!(order.for_upgrade && order.side == Side::Buy && order.price == 4);
        assert_eq!(ex.accounts[0].cash, cfg.opening_cash_cents - order.qty * 5);
        assert_eq!(ex.accounts[0].owned_gear(base), 0);
    }

    #[test]
    fn durable_finished_piece_can_pay_back_over_several_tables() {
        let (mut cfg, mut ex) = setup();
        cfg.graded_durability = true;
        cfg.procurement_percent = 100;
        ex.recipe = cfg.recipe();
        let g = ex.recipe.at_level(Gear::new(Kind::Tiger), 7);
        ex.accounts[0].cash = 100_000_000;
        ex.accounts[0].procurement = true;
        ex.accounts[1].add(Asset::Gear(g), 1);
        let tick = 1000;
        let field = Appearances::from([(Some((Kind::Lion, 4)), 100)]);
        let mut history = History::default();
        let p = history.prices(&field, tick, &cfg, &ex);
        let a = &ex.accounts[0];
        let first = p
            .wager_with(Loadout::Equipped(g), Some(0.), a, &cfg, a.cash, false)
            .1
            - p.owned_entry(a, &ex, &cfg).1;
        assert!(first > 0.);
        let ask = (first * 1.1).ceil() as i64;
        assert!(ex.quote(1, tick, Asset::Gear(g), Side::Sell, ask, 1));
        let p = history.prices(&field, tick, &cfg, &ex);
        assert!(!p.buy_match_gear(0, &mut ex, &cfg, tick, 0.));
        assert!(matches!(
            p.prepare_entry(&p, 0, &mut ex, &cfg, false, None),
            Preparation::Enter
        ));
        assert!(matches!(
            p.prepare_entry(&p, 0, &mut ex, &cfg, true, None),
            Preparation::Wait
        ));
        assert_eq!(ex.accounts[0].owned_gear(g), 1);
        assert_eq!(ex.accounts[0].ready_gear(g), 0);
    }
}
