use super::*;

enum EntryPlan {
    Upgrade(Gear),
    BuyMaterials {
        base: Gear,
        limit: i64,
        qty: i64,
        partial: bool,
        immediate_budget: Option<i64>,
    },
    BuyFinished {
        gear: Gear,
        ask: i64,
    },
}

impl Prices {
    pub(super) fn restock_price(&self, asset: Asset, last_ask: i64) -> i64 {
        let (mark, _, method) = self.resale.estimate(asset);
        if method == "discounted_material" {
            last_ask
        } else {
            last_ask.max(mark)
        }
    }

    // Only the independent route search reads the opening snapshot. A resting
    // order may fill before this account acts, invalidating all of its routes.
    // Always price the final offer against the live book in application order.
    pub(in crate::use_value) fn plan_routes(
        &self,
        accounts: &[Account],
        cfg: &Config,
    ) -> Arc<Vec<Option<Routes>>> {
        let mut routes: Vec<_> = accounts.iter().map(|_| None).collect();
        let size = accounts.len().div_ceil(workers());
        let plan = |accounts: &[Account], slots: &mut [Option<Routes>]| {
            for (a, slot) in accounts.iter().zip(slots) {
                if a.unlock <= self.tick
                    && a.procurement
                    && a.equipment_planner
                    && a.match_purchase.is_none()
                {
                    let common = RouteValues::default();
                    *slot = Some(Routes {
                        buys: a.stats.buys,
                        sells: a.stats.sells,
                        projects: KINDS.map(|k| {
                            self.equipment_route(a, k, cfg, self.championship.unwrap(), &common)
                        }),
                    });
                }
            }
        };
        std::thread::scope(|scope| {
            let mut chunks = accounts.chunks(size).zip(routes.chunks_mut(size));
            let (first, slots) = chunks.next().unwrap();
            for (accounts, slots) in chunks {
                scope.spawn(move || plan(accounts, slots));
            }
            plan(first, slots);
        });
        Arc::new(routes)
    }

    fn workshop_offer(
        &self,
        a: &Account,
        ex: &Exchange,
        cfg: &Config,
        project: (Kind, UpgradeProject),
        entry_value: f64,
        purchase_wait_cost: Option<f64>,
    ) -> Option<(EntryPlan, f64)> {
        let (kind, p) = project;
        if let Some(main) = p.main.filter(|g| a.can_feed_copies(*g, cfg.recipe())) {
            if purchase_wait_cost.is_some() || p.missing == 0 {
                return Some((
                    EntryPlan::Upgrade(main),
                    p.net_gain? - entry_value / f64::from(cfg.lock_ticks),
                ));
            }
        }
        let wait_cost = purchase_wait_cost?;
        if p.missing <= 0 {
            return None;
        }
        let base = cfg.recipe().base(kind);
        let asset = Asset::Gear(base);
        let bid = a.orders.get(&(asset, Side::Buy));
        let ask = a.orders.get(&(asset, Side::Sell));
        if cfg.recipe() == Recipe::FiveLevelTiers {
            let supply = &self.supplies[kind as usize];
            let usual = supply
                .wait_price(p.missing, cfg.lock_ticks)
                .or_else(|| ex.best(asset, Side::Sell))
                .unwrap_or_else(|| self.mark(asset))
                .max(1);
            let cash = a.cash
                + bid
                    .filter(|o| o.side == Side::Buy)
                    .map_or(0, |o| (o.price + fee(o.price)) * o.qty)
                - p.reserve_fee;
            let main = p.main.unwrap_or(base);
            let next = cfg.recipe().at_level(main, main.level + 1);
            let next_play = self
                .wager_with(Loadout::Equipped(next), Some(0.), a, cfg, a.cash, false)
                .1;
            let one_table = (next_play - entry_value).max(0.) as i64;
            let limit = (p.unit_budget.floor() as i64).min(usual).max(0);
            if limit < 1 || cash < limit + fee(limit) {
                return None;
            }
            let qty = p.missing.min(cash / (limit + fee(limit)));
            // Pay a premium only if it buys an earlier playable grade. Test the entire
            // premium over a patient bid, not the value of every future tournament.
            let next_missing = (cfg.recipe().copies(main)
                + i64::from(p.main.is_none() || main == base)
                - a.owned_gear(base))
            .max(0);
            let book = ex.books.get(&asset);
            let immediate = if next_missing > 0 && next_missing <= qty {
                book.and_then(|b| {
                    acquisition(
                        b.price_levels(Side::Sell).map(|(p, n, _)| (p, n)),
                        next_missing,
                        ask,
                    )
                })
                .filter(|&(cost, worst)| {
                    cost <= next_missing * (limit + fee(limit)) + one_table
                        && cost <= (p.unit_budget * next_missing as f64) as i64
                        && worst + fee(worst) <= cash / next_missing
                })
            } else {
                None
            };
            let (price, order_qty) =
                immediate.map_or((limit, qty), |(_, price)| (price, next_missing));
            let expected = immediate.map_or(0, |(cost, _)| cost)
                + (p.missing - if immediate.is_some() { next_missing } else { 0 })
                    * (limit + fee(limit));
            let forgone = liquidation(supply.bids.iter().copied(), p.copies - p.missing, bid);
            let gain = p.unit_budget * p.copies as f64 - (expected + forgone) as f64 - wait_cost;
            return Some((
                EntryPlan::BuyMaterials {
                    base,
                    limit: price,
                    qty: order_qty,
                    partial: order_qty < p.missing,
                    immediate_budget: immediate.map(|(cost, _)| cost),
                },
                gain,
            ));
        }
        let book = ex.books.get(&asset)?;
        let (spend, limit, qty) = sweep(
            book.price_levels(Side::Sell).map(|(p, n, _)| (p, n)),
            p.missing,
            ask,
        )?;
        if qty == 0 {
            return None;
        }
        let pending = p.missing - qty;
        let rest = if pending > 0 {
            self.restock_price(asset, limit)
        } else {
            0
        };
        let expected = spend + pending * (rest + fee(rest));
        let cash = a.cash - p.reserve_fee;
        if expected > cash {
            return None;
        }
        let forgone = liquidation(
            book.price_levels(Side::Buy).rev().map(|(p, n, _)| (p, n)),
            p.copies - p.missing,
            bid,
        );
        let gain = p.unit_budget * p.copies as f64
            - (expected + forgone) as f64
            - wait_cost * if pending > 0 { 2. } else { 1. };
        // When the worst-price escrow is too large, take the cheapest affordable lot first.
        let (limit, qty) = if qty <= cash / (limit + fee(limit)) {
            (limit, qty)
        } else {
            book.price_levels(Side::Sell)
                .find_map(|(price, depth, _)| {
                    let own_qty = ask
                        .filter(|o| o.side == Side::Sell && o.price == price)
                        .map_or(0, |o| o.qty);
                    let n = (depth - own_qty).min(qty).min(cash / (price + fee(price)));
                    (n > 0).then_some((price, n))
                })?
        };
        Some((
            EntryPlan::BuyMaterials {
                base,
                limit,
                qty,
                partial: qty < p.missing,
                immediate_budget: None,
            },
            gain,
        ))
    }

    fn finished_offer(
        &self,
        a: &Account,
        ex: &Exchange,
        cfg: &Config,
        wait_cost: f64,
        current: Option<f64>,
    ) -> Option<(EntryPlan, f64)> {
        if self.finished_offers.is_empty() {
            return None;
        }
        let last_start = cfg.ticks - cfg.lock_ticks;
        let ready = self.tick + cfg.purchase_delay_ticks;
        let remaining = (1. + f64::from(last_start - ready) / f64::from(cfg.lock_ticks))
            .min(self.future_uses(a, cfg, 0).max(1.));
        let current = current.unwrap_or_else(|| self.owned_entry(a, ex, cfg).1);
        let neutral = self.neutral_alternative(a, ex, cfg);
        self.finished_offers
            .iter()
            .filter_map(|&g| {
                if !a.can_equip(g.kind) || a.owned_gear(g) > 0 {
                    return None;
                }
                let asset = Asset::Gear(g);
                let ask = outside(
                    &ex.books[&asset],
                    Side::Sell,
                    a.orders.get(&(asset, Side::Sell)),
                )?;
                let cost = ask + fee(ask);
                if cost > a.cash {
                    return None;
                }
                let gear = Loadout::Equipped(g);
                let cash = a.cash - cost;
                let first = self.wager_with(gear, Some(0.), a, cfg, cash, false).1 - current;
                let later = self.wager_with(gear, Some(0.), a, cfg, cash, true).1 - neutral;
                let uses = (f64::from(g.durability) / self.outlook(g).wear)
                    .max(1.)
                    .min(remaining);
                let gain = first + (uses - 1.) * later.max(0.) - cost as f64 - wait_cost;
                Some((EntryPlan::BuyFinished { gear: g, ask }, gain))
            })
            .max_by(|x, y| x.1.total_cmp(&y.1))
    }

    fn stocked_for_next_step(&self, a: &Account, kind: Kind, cfg: &Config) -> bool {
        let base = cfg.recipe().base(kind);
        let main = self.owned_main(a, kind).unwrap_or(base);
        a.owned_gear(base) >= cfg.recipe().copies(main) + i64::from(main == base)
    }

    /// Rank all alternatives in cents, including the player's value of a title.
    pub fn prepare_entry(
        &self,
        delivery: &Self,
        id: usize,
        ex: &mut Exchange,
        cfg: &Config,
        market_access: bool,
        entry_value: Option<f64>,
    ) -> Preparation {
        let a = &ex.accounts[id];
        let tick = self.tick;
        if let Some((g, _, _)) = a.match_purchase.filter(|(g, _, _)| a.owned_gear(*g) > 0) {
            return if a.ready_gear(g) == 0 {
                Preparation::Wait
            } else {
                Preparation::Enter
            };
        }
        if a.workshop
            .is_some_and(|(kind, due)| tick < due && self.stocked_for_next_step(a, kind, cfg))
        {
            return Preparation::Wait;
        }

        let lock = cfg.lock_ticks;
        let last_start = cfg.ticks - lock;
        let delay = cfg.purchase_delay_ticks;
        let can_buy = market_access && tick.saturating_add(delay) <= last_start;
        let current = entry_value.unwrap_or_else(|| self.owned_entry(a, ex, cfg).1);
        let now = current.max(0.);
        let rate =
            (f64::from(a.stats.starts) + 4.) / (f64::from(tick) + 4. * (f64::from(lock) + 4.));
        // If both choices still fit the last table, waiting uses no additional seat.
        let wait_cost = if last_start - tick < lock {
            0.
        } else {
            now * f64::from(delay) * rate.min(1. / f64::from(lock))
        };
        let cached = self
            .routes
            .get(id)
            .and_then(Option::as_ref)
            .filter(|r| r.buys == a.stats.buys && r.sells == a.stats.sells);
        let common = RouteValues::default();
        let projects = KINDS.into_iter().filter_map(|kind| {
            let project = match cached {
                Some(r) => r.projects[kind as usize],
                None if a.equipment_planner => {
                    self.equipment_route(a, kind, cfg, self.championship?, &common)
                }
                None => self.upgrade_project(a, kind, cfg),
            }?;
            self.workshop_offer(
                a,
                ex,
                cfg,
                (kind, project),
                now,
                can_buy.then_some(wait_cost),
            )
        });
        let finished = can_buy
            .then(|| {
                delivery.finished_offer(
                    a,
                    ex,
                    cfg,
                    wait_cost,
                    std::ptr::eq(self, delivery).then_some(current),
                )
            })
            .flatten();
        let best = projects
            .chain(finished)
            .filter(|(_, gain)| *gain > 0.)
            .max_by(|x, y| x.1.total_cmp(&y.1));
        match best.map(|(plan, _)| plan) {
            Some(EntryPlan::Upgrade(main)) => Preparation::Upgrade(main),
            Some(EntryPlan::BuyFinished { gear, ask })
                if ex.quote(id, tick, Asset::Gear(gear), Side::Buy, ask, 1) =>
            {
                let a = &mut ex.accounts[id];
                a.match_buys += 1;
                a.match_purchase = Some((
                    gear,
                    ask + fee(ask),
                    tick.saturating_add(delay)
                        .saturating_add(lock.saturating_mul(2)),
                ));
                a.workshop = None;
                if delay == 0 {
                    Preparation::Recheck
                } else {
                    Preparation::Wait
                }
            }
            Some(EntryPlan::BuyMaterials {
                base,
                limit,
                qty,
                partial,
                immediate_budget,
            }) if match immediate_budget {
                Some(cash) if cfg.two_sided_quotes => ex.buy_now(id, tick, base, limit, qty, cash),
                _ => ex.buy_for_upgrade(id, tick, base, limit, qty),
            } =>
            {
                let a = &mut ex.accounts[id];
                a.partial_purchases += u32::from(partial);
                a.workshop = Some((base.kind, tick + delay.max(1)));
                if self.stocked_for_next_step(a, base.kind, cfg) {
                    Preparation::Wait
                } else {
                    Preparation::Recheck
                }
            }
            Some(_) => Preparation::Recheck,
            None => Preparation::Enter,
        }
    }

    fn neutral_alternative(&self, a: &Account, ex: &Exchange, cfg: &Config) -> f64 {
        let value = |gear, resale| self.wager_with(gear, resale, a, cfg, a.cash, true).1;
        let mut best = value(Loadout::Unarmed, Some(0.));
        for (&g, record) in &a.permanent {
            if record.lasts_through(self.tick + cfg.lock_ticks) {
                best = best.max(value(Loadout::Equipped(g), None));
            }
        }
        for &asset in a.bag.keys() {
            if let Asset::Gear(g) = asset {
                if a.can_equip(g.kind) && a.ready_gear(g) > 0 {
                    best = best.max(value(
                        Loadout::Equipped(g),
                        Some(self.equipment_exit(a, ex, g) as f64),
                    ));
                }
            }
        }
        best
    }
}
