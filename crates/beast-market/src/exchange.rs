use super::model::*;
use crate::adaptive::{AskFill, DropHistory, QuoteStats, RaisedFill};
use bot_api::Side;
use market::book::{Resting, StockMarket};
use std::collections::BTreeMap;
use std::io::{self, Write};

#[derive(Default)]
struct QuoteFlow {
    buy_units: i64,
    sell_units: i64,
    bought_on_arrival: i64,
    sold_on_arrival: i64,
    block_requests: u32,
    block_depth: u32,
    block_marketable: u32,
    block_got20: u32,
    immediate_requests: u32,
    immediate_got20: u32,
    exact20_requests: u32,
    exact20_fills: u32,
}

pub fn fee(notional: i64) -> i64 {
    notional / 5000 + i64::from(notional % 5000 != 0)
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Intent {
    Quote(Side),
    Upgrade,
    ImmediateUpgrade(i64),
    Probe,
}

#[derive(serde::Serialize)]
pub struct ImmediateReceipt {
    tick: u32,
    asset: String,
    buyer: usize,
    cost_with_fees_cents: i64,
    legs: Vec<ExecutionLeg>,
}

#[derive(serde::Serialize)]
struct ExecutionLeg {
    seller: u32,
    price_cents: i64,
    qty: i64,
}

pub struct Exchange {
    pub fight_history: crate::cashout::Calibration,
    pub baskets: Option<crate::baskets::BasketStudy>,
    pub two_sided: bool,
    pub observe_blocks: bool,
    pub last_sweep20: Option<ImmediateReceipt>,
    pub competitors: usize,
    pub recipe: Recipe,
    pub base_prices: [i64; 5],
    pub trace_routes: bool,
    pub record_flow: bool,
    pub trades: usize,
    pub project_seller_receipts: [i64; 5],
    pub binding_fees: i64,
    binding_expiries: BTreeMap<u32, Vec<(usize, Gear)>>,
    pub mean_stake: i64,
    pub accounts: Vec<Account>,
    pub books: BTreeMap<Asset, StockMarket>,
    pub treasury: i64,
    pub fees: i64,
    pub upgrade_fees: i64,
    pub upgrade_waste: [i64; 5],
    pub forge_fees: i64,
    pub adaptive: bool,
    pub drop_history: DropHistory,
    pub harvest_history: crate::adaptive::HarvestHistory,
    pub quote_stats: QuoteStats,
    next_order: u64,
    purchase_delay_ticks: u32,
    flow: BTreeMap<Asset, QuoteFlow>,
}
impl Exchange {
    pub fn new(accounts: Vec<Account>, treasury: i64, purchase_delay_ticks: u32) -> Self {
        Self {
            two_sided: false,
            observe_blocks: false,
            last_sweep20: None,
            competitors: accounts.len(),
            baskets: None,
            recipe: Recipe::Doubling,
            base_prices: default_base_prices(),
            trace_routes: false,
            record_flow: true,
            trades: 0,
            project_seller_receipts: [0; 5],
            binding_fees: 0,
            binding_expiries: BTreeMap::new(),
            mean_stake: 0,
            fight_history: Default::default(),
            accounts,
            books: BTreeMap::new(),
            treasury,
            fees: 0,
            upgrade_fees: 0,
            upgrade_waste: [0; 5],
            forge_fees: 0,
            adaptive: false,
            drop_history: DropHistory::default(),
            harvest_history: Default::default(),
            quote_stats: QuoteStats::default(),
            next_order: 0,
            purchase_delay_ticks,
            flow: BTreeMap::new(),
        }
    }
    pub fn reference(&self, asset: Asset) -> i64 {
        self.recipe.reference(asset, &self.base_prices)
    }
    pub fn best(&self, asset: Asset, side: Side) -> Option<i64> {
        self.books.get(&asset)?.best(side)
    }
    #[cfg(test)]
    pub(crate) fn cancel(&mut self, id: usize, asset: Asset, tick: u32) {
        for side in [Side::Buy, Side::Sell] {
            self.cancel_side(id, asset, side, tick);
        }
    }
    pub(crate) fn cancel_side(&mut self, id: usize, asset: Asset, side: Side, tick: u32) {
        let Some(o) = self.accounts[id].orders.remove(&(asset, side)) else {
            return;
        };
        let qty = self.books.get_mut(&asset).unwrap().cancel(o.id);
        if let Some(i) = o.basket {
            self.baskets.as_mut().unwrap().cancel(i, tick);
        }
        assert_eq!(qty, o.qty);
        if o.raised_after_fill {
            self.quote_stats.raised_units_cancelled += qty;
        }
        match o.side {
            Side::Buy => self.accounts[id].cash += (o.price + fee(o.price)) * qty,
            Side::Sell => self.accounts[id].add(asset, qty),
        }
    }
    pub fn cancel_all(&mut self, id: usize, tick: u32) {
        let assets: Vec<_> = self.accounts[id].orders.keys().copied().collect();
        for (asset, side) in assets {
            self.cancel_side(id, asset, side, tick);
        }
    }
    // Each side reserves its own inventory or cash before matching.
    pub fn quote(
        &mut self,
        id: usize,
        tick: u32,
        asset: Asset,
        side: Side,
        price: i64,
        qty: i64,
    ) -> bool {
        self.submit(id, tick, asset, Intent::Quote(side), price, qty)
    }
    pub fn probe(&mut self, id: usize, tick: u32, asset: Asset, price: i64) -> bool {
        self.submit(id, tick, asset, Intent::Probe, price, 1)
    }
    pub fn buy_for_upgrade(
        &mut self,
        id: usize,
        tick: u32,
        gear: Gear,
        price: i64,
        qty: i64,
    ) -> bool {
        self.submit(id, tick, Asset::Gear(gear), Intent::Upgrade, price, qty)
    }
    // Immediate-or-cancel with an all-in cash budget and a protective limit.
    // i64::MAX for the limit accepts any price the total budget can cover.
    pub fn buy_now(
        &mut self,
        id: usize,
        tick: u32,
        gear: Gear,
        price: i64,
        qty: i64,
        budget: i64,
    ) -> bool {
        self.submit(
            id,
            tick,
            Asset::Gear(gear),
            Intent::ImmediateUpgrade(budget),
            price,
            qty,
        )
    }
    fn submit(
        &mut self,
        id: usize,
        tick: u32,
        asset: Asset,
        intent: Intent,
        price: i64,
        qty: i64,
    ) -> bool {
        let side = match intent {
            Intent::Quote(s) => s,
            Intent::Probe => Side::Sell,
            Intent::Upgrade | Intent::ImmediateUpgrade(_) => Side::Buy,
        };
        let budget = match intent {
            Intent::ImmediateUpgrade(cash) => Some(cash),
            _ => None,
        };
        let for_upgrade = intent == Intent::Upgrade || budget.is_some();
        let a = &self.accounts[id];
        if !self.recipe.tradable(asset) || tick < a.unlock || price <= 0 || qty <= 0 {
            return false;
        }
        let Some(unit) = (if budget.is_some() {
            Some(0)
        } else {
            price.checked_add(fee(price))
        }) else {
            return false;
        };
        let Some(reserve) = unit.checked_mul(qty) else {
            return false;
        };
        let old = a.orders.get(&(asset, side));
        let available = match side {
            Side::Buy => a.cash + old.map_or(0, |o| (o.price + fee(o.price)) * o.qty),
            Side::Sell => a.qty(asset) + old.map_or(0, |o| o.qty),
        };
        let needed = if side == Side::Buy { reserve } else { qty };
        if available < needed || budget.is_some_and(|b| b.min(available) <= 0) {
            return false;
        }
        if budget.is_none()
            && self.adaptive
            && old.is_some_and(|o| (o.price, o.qty) == (price, qty))
        {
            if for_upgrade {
                let o = self.accounts[id].orders.get_mut(&(asset, side)).unwrap();
                if !o.for_upgrade {
                    if let (Some(study), Asset::Gear(gear)) = (&mut self.baskets, asset) {
                        o.basket = study.post(o.id, id, gear, tick, qty, price);
                    }
                    o.for_upgrade = true;
                }
            }
            return true; // Keep the original time priority and the actual waiting time.
        }
        let opposite = side.opposite();
        // Cancel our own crossing quote before take() visits the FIFO. A failed
        // affordability check above leaves both existing quotes intact.
        if !self.two_sided
            || a.orders
                .get(&(asset, opposite))
                .is_some_and(|o| match side {
                    Side::Buy => o.price <= price,
                    Side::Sell => o.price >= price,
                })
        {
            self.cancel_side(id, asset, opposite, tick);
        }
        self.cancel_side(id, asset, side, tick);
        if intent == Intent::Probe {
            self.quote_stats.volume_probes += 1;
            self.accounts[id].last_probe[asset.kind() as usize] = Some(tick);
        }
        match side {
            Side::Buy => self.accounts[id].cash -= reserve,
            Side::Sell => self.accounts[id].add(asset, -qty),
        }
        let book = self.books.entry(asset).or_insert_with(|| {
            let price = self.recipe.reference(asset, &self.base_prices);
            if self.adaptive {
                StockMarket::with_range_depth(price, 1)
            } else {
                StockMarket::new(price, 1)
            }
        });
        let block = self.observe_blocks && id < self.competitors && side == Side::Buy && qty >= 20;
        if block && self.record_flow {
            let flow = self.flow.entry(asset).or_default();
            flow.block_requests += 1;
            // Exclude any non-crossing own offer still on the book.
            let own = self.accounts[id].orders.get(&(asset, Side::Sell));
            let mut depth = 0;
            for (p, n, _) in book.price_levels(Side::Sell) {
                depth += n - own.filter(|o| o.price == p).map_or(0, |o| o.qty);
                if depth >= 20 {
                    break;
                }
            }
            flow.block_depth += u32::from(depth >= 20);
            flow.block_marketable += u32::from(book.best(Side::Sell).is_some_and(|p| p <= price));
            flow.immediate_requests += u32::from(budget.is_some());
            flow.exact20_requests += u32::from(budget.is_some() && qty == 20);
        }
        let mut spending = budget.map(|b| b.min(available));
        let fills = book.take(side, Some(price), qty, id as u32, tick, &mut |p, n| {
            let Some(cash) = &mut spending else {
                return n;
            };
            // fee(gross) = ceil(gross/5000), charged separately on each match.
            let affordable = (i128::from(*cash) * 5000 / 5001 / i128::from(p)) as i64;
            let take = n.min(affordable);
            *cash -= take * p + fee(take * p);
            take
        });
        if block
            && qty == 20
            && budget.is_some()
            && fills.len() > 1
            && fills.iter().map(|f| f.qty).sum::<i64>() == 20
        {
            self.last_sweep20 = Some(ImmediateReceipt {
                tick,
                asset: asset.label(),
                buyer: id,
                cost_with_fees_cents: fills
                    .iter()
                    .map(|f| f.price * f.qty + fee(f.price * f.qty))
                    .sum(),
                legs: fills
                    .iter()
                    .map(|f| ExecutionLeg {
                        seller: f.account,
                        price_cents: f.price,
                        qty: f.qty,
                    })
                    .collect(),
            });
        }
        self.trades += fills.len();
        let mut left = qty;
        for f in fills {
            let maker = f.account as usize;
            let maker_account = &mut self.accounts[maker];
            let maker_order = maker_account.orders.get_mut(&(asset, opposite)).unwrap();
            if let (Some(i), Asset::Gear(g)) = (maker_order.basket, asset) {
                let study = self.baskets.as_mut().unwrap();
                if study.fill(i, &mut maker_order.basket_retained, f.qty, tick)
                    && maker_account.basket_sample.is_none()
                {
                    maker_account.basket_sample =
                        Some(study.sample(i, maker_order.basket_retained, g));
                }
            }
            let upgrade_fill = for_upgrade
                || (self.recipe == Recipe::FiveLevelTiers
                    && side == Side::Sell
                    && maker_order.for_upgrade);
            if self.recipe == Recipe::FiveLevelTiers
                && side == Side::Sell
                && maker_order.for_upgrade
            {
                self.quote_stats.passive_project_units += f.qty;
                if let Some(study) = &mut self.baskets {
                    study.passive_fill(maker, asset.kind(), maker_order.id, f.qty, tick);
                }
            }
            if maker_account.unlock > tick {
                self.quote_stats.locked_maker_units += f.qty;
            }
            if intent == Intent::Probe || maker_order.volume_probe {
                self.quote_stats.volume_probe_fills += 1;
                self.quote_stats.volume_probe_fills_within_two +=
                    u64::from(intent == Intent::Probe || tick - maker_order.posted <= 2);
            }
            if self.adaptive && side == Side::Buy {
                let delay = tick - maker_order.posted;
                if maker_order.volume_probe
                    && maker_order.posted >= 60
                    && self.quote_stats.volume_probe_example.is_none()
                {
                    let previous = maker_account.last_ask_fill[&asset];
                    self.quote_stats.volume_probe_example = Some(RaisedFill {
                        seller: maker,
                        asset: asset.label(),
                        previous_ask_tick: previous.tick - previous.delay,
                        previous_fill_tick: previous.tick,
                        previous_cents: previous.price,
                        next_ask_tick: maker_order.posted,
                        next_fill_tick: tick,
                        next_cents: f.price,
                    });
                }
                self.quote_stats.fast_ask_units += if delay <= 1 { f.qty } else { 0 };
                if maker_order.raised_after_fill {
                    self.quote_stats.raised_units_filled += f.qty;
                    if self.quote_stats.gear_examples.len() < 5 && matches!(asset, Asset::Gear(_)) {
                        let previous = maker_account.last_ask_fill[&asset];
                        if previous.price < f.price {
                            self.quote_stats.gear_examples.push(RaisedFill {
                                seller: maker,
                                asset: asset.label(),
                                previous_ask_tick: previous.tick - previous.delay,
                                previous_fill_tick: previous.tick,
                                previous_cents: previous.price,
                                next_ask_tick: maker_order.posted,
                                next_fill_tick: tick,
                                next_cents: f.price,
                            });
                        }
                    }
                }
                let sale = AskFill {
                    tick,
                    delay,
                    price: f.price,
                };
                maker_account.last_ask_fill.insert(asset, sale);
            }
            maker_order.qty -= f.qty;
            if maker_order.qty == 0 {
                maker_account.orders.remove(&(asset, opposite));
            }
            let (buyer, seller, bid_reserve) = match side {
                Side::Buy => (id, maker, unit),
                Side::Sell => (maker, id, f.reserve_per_share),
            };
            let amount = f.price * f.qty;
            let charge = fee(amount);
            self.accounts[buyer].cash += bid_reserve * f.qty - amount - charge;
            self.accounts[buyer].add(asset, f.qty);
            if let Asset::Gear(g) = asset {
                let a = &mut self.accounts[seller];
                if a.match_purchase.is_some_and(|(bought, _, _)| bought == g)
                    && a.owned_gear(g) == 0
                {
                    a.match_purchase = None;
                }
            }
            if self.purchase_delay_ticks > 0 {
                if let Asset::Gear(g) = asset {
                    self.accounts[seller].record_sale(g, f.qty);
                    self.accounts[buyer].record_purchase(
                        g,
                        tick + self.purchase_delay_ticks,
                        f.qty,
                    );
                }
            }
            if let Asset::Gear(g) = asset {
                if upgrade_fill {
                    self.project_seller_receipts[g.kind as usize] += amount - charge;
                }
                if self.trace_routes {
                    for r in self.accounts[seller].material_routes() {
                        r.sold(g, f.qty);
                    }
                    if buyer < self.competitors
                        && (side == Side::Buy || upgrade_fill)
                        && g == self.recipe.base(g.kind)
                        && amount + charge <= (self.base_prices[g.kind as usize] / 2) * f.qty
                    {
                        let a = &mut self.accounts[buyer];
                        let origin = crate::routes::Origin::purchase(
                            tick,
                            f.price,
                            crate::routes::newly_tried(a.fielded_kinds, g.kind),
                        );
                        a.routes[0].bought(g, f.qty, origin);
                        if upgrade_fill {
                            a.routes[1].bought(g, f.qty, origin);
                        }
                    }
                }
            }
            self.accounts[seller].cash += amount - charge;
            self.accounts[buyer].stats.buys += f.qty;
            self.accounts[seller].stats.sells += f.qty;
            self.treasury += charge * 2;
            self.fees += charge * 2;
            left -= f.qty;
        }
        if left > 0 && budget.is_none() {
            self.next_order += 1;
            let raised_after_fill = self.adaptive
                && side == Side::Sell
                && self.accounts[id]
                    .last_ask_fill
                    .get(&asset)
                    .is_some_and(|s| s.recent_fast(tick) && price > s.price);
            if raised_after_fill {
                self.quote_stats.raised_orders += 1;
                self.quote_stats.raised_units_offered += left;
            }
            let order = Order {
                basket: match (&mut self.baskets, asset) {
                    (Some(study), Asset::Gear(g)) if for_upgrade => {
                        study.post(self.next_order, id, g, tick, left, price)
                    }
                    _ => None,
                },
                basket_retained: 0,
                posted: tick,
                raised_after_fill,
                volume_probe: intent == Intent::Probe,
                for_upgrade,
                id: self.next_order,
                qty: left,
                price,
                side,
            };
            book.add(Resting {
                id: order.id,
                account: id as u32,
                side,
                qty: left,
                price,
                reserve_per_share: if side == Side::Buy { unit } else { 0 },
            });
            self.accounts[id].orders.insert((asset, side), order);
        }
        if !self.record_flow {
            return budget.is_none() || left < qty;
        }
        let flow = self.flow.entry(asset).or_default();
        if block && qty - left >= 20 {
            flow.block_got20 += 1;
            flow.immediate_got20 += u32::from(budget.is_some());
            flow.exact20_fills += u32::from(budget.is_some() && qty == 20);
        }
        match side {
            Side::Buy => {
                flow.buy_units += qty;
                flow.bought_on_arrival += qty - left;
            }
            Side::Sell => {
                flow.sell_units += qty;
                flow.sold_on_arrival += qty - left;
            }
        }
        budget.is_none() || left < qty
    }

    pub fn record_books(&mut self, tick: u32, out: &mut impl Write) -> io::Result<()> {
        for (&asset, book) in &self.books {
            let f = self.flow.remove(&asset).unwrap_or_default();
            let depth = |side| {
                book.price_levels(side)
                    .fold((0_i64, 0_usize), |(units, orders), (_, n, count)| {
                        (units + n, orders + count)
                    })
            };
            let (bid_qty, bid_orders) = depth(Side::Buy);
            let (ask_qty, ask_orders) = depth(Side::Sell);
            write!(
                out,
                "{tick},{},{},{},{},{},{},{},{},{}",
                asset.label(),
                book.best(Side::Buy).unwrap_or(0),
                book.best(Side::Sell).unwrap_or(0),
                bid_qty,
                ask_qty,
                f.buy_units,
                f.sell_units,
                f.bought_on_arrival,
                f.sold_on_arrival
            )?;
            if self.adaptive {
                write!(out, ",{bid_orders},{ask_orders}")?;
            }
            if self.recipe == Recipe::FiveLevelTiers {
                let mut left = 20;
                let mut cost = 0_i128;
                for (price, qty, _) in book.price_levels(Side::Sell) {
                    let take = left.min(qty);
                    cost += i128::from(take) * i128::from(price + fee(price));
                    left -= take;
                    if left == 0 {
                        break;
                    }
                }
                write!(out, ",")?;
                if left == 0 {
                    write!(out, "{cost}")?;
                }
            }
            if self.observe_blocks {
                let best_qty = book
                    .price_levels(Side::Sell)
                    .next()
                    .map_or(0, |(_, n, _)| n);
                write!(
                    out,
                    ",{best_qty},{},{},{},{},{},{},{},{}",
                    f.block_requests,
                    f.block_depth,
                    f.block_marketable,
                    f.block_got20,
                    f.immediate_requests,
                    f.immediate_got20,
                    f.exact20_requests,
                    f.exact20_fills
                )?;
            }
            writeln!(out)?;
        }
        Ok(())
    }

    pub fn forge(&mut self, id: usize, tick: u32, kind: Kind, cfg: &Config) -> bool {
        let a = &mut self.accounts[id];
        let g = Gear::new(kind);
        let mat = Asset::Material(kind);
        if !cfg.allow_forging
            || a.unlock > tick
            || a.cash < cfg.upgrade_fee_cents
            || a.qty(mat) < g.points()
        {
            return false;
        }
        a.add(mat, -g.points());
        a.add(Asset::Gear(g), 1);
        if self.purchase_delay_ticks > 0 {
            a.record_purchase(g, tick + self.purchase_delay_ticks, 1);
        }
        a.cash -= cfg.upgrade_fee_cents;
        self.treasury += cfg.upgrade_fee_cents;
        self.forge_fees += cfg.upgrade_fee_cents;
        a.stats.forges += 1;
        true
    }

    pub fn upgrade_with_copies(&mut self, id: usize, tick: u32, main: Gear, cfg: &Config) -> bool {
        let a = &mut self.accounts[id];
        let charge = cfg.upgrade_charge(main);
        if a.unlock > tick || a.cash < charge || !a.can_feed_copies(main, cfg.recipe()) {
            return false;
        }
        let base = cfg.recipe().base(main.kind);
        let recipe = cfg.recipe();
        let product = recipe.at_level(main, main.level + 1);
        if self.trace_routes {
            let owned_main = a.owned_gear(main);
            let owned_base = a.owned_gear(base);
            for r in a.material_routes() {
                r.upgrade(recipe, main, product, owned_main, owned_base, tick);
            }
        }
        a.add(Asset::Gear(base), -cfg.recipe().copies(main));
        self.upgrade_waste[main.kind as usize] += recipe.points(Asset::Gear(main))
            + recipe.copies(main) * recipe.points(Asset::Gear(base))
            - recipe.points(Asset::Gear(product));
        self.finish_upgrade(id, main, product, charge);
        true
    }

    pub fn bind(&mut self, id: usize, tick: u32, gear: Gear, cfg: &Config) -> bool {
        let Some(rules) = cfg.championship else {
            return false;
        };
        let a = &mut self.accounts[id];
        let fee = rules.bind_fee(gear);
        if !a.may_bind
            || a.unlock > tick
            || a.cash < fee
            || a.ready_gear(gear) == 0
            || a.permanent
                .keys()
                .any(|g| g.kind == gear.kind && g.level == gear.level)
        {
            return false;
        }
        a.add(Asset::Gear(gear), -1);
        if a.match_purchase.is_some_and(|(g, _, _)| g == gear) {
            a.match_purchase = None;
        }
        if self.trace_routes {
            let owned = a.owned_gear(gear) + 1;
            for r in a.material_routes() {
                r.bind(gear, owned);
            }
        }
        let expires_at = rules.equipment_lifetime_ticks.map(|life| tick + life);
        a.permanent.insert(
            gear,
            BoundRecord {
                expires_at,
                ..BoundRecord::default()
            },
        );
        if let Some(end) = expires_at {
            self.binding_expiries
                .entry(end)
                .or_default()
                .push((id, gear));
        }
        a.cash -= fee;
        a.stats.bind_fees += fee;
        self.binding_fees += fee;
        self.treasury += fee;
        true
    }

    pub fn expire_bindings(&mut self, tick: u32) -> Vec<(usize, Gear, BoundRecord)> {
        self.binding_expiries
            .remove(&tick)
            .unwrap_or_default()
            .into_iter()
            .map(|(id, gear)| {
                let account = &mut self.accounts[id];
                let record = account.permanent.remove(&gear).expect("scheduled binding");
                if self.trace_routes {
                    for route in account.material_routes() {
                        route.expire_binding(gear);
                    }
                }
                (id, gear, record)
            })
            .collect()
    }

    // Same-kind fodder can be loose material, a spare piece, or both.
    pub fn upgrade(
        &mut self,
        id: usize,
        tick: u32,
        main: Gear,
        spare: Option<Gear>,
        charge: i64,
    ) -> bool {
        let a = &mut self.accounts[id];
        let material = Asset::Material(main.kind);
        if tick < a.unlock || a.cash < charge || a.ready_gear(main) == 0 {
            return false;
        }
        let mut supplied = a.qty(material);
        if let Some(g) = spare {
            if g.kind != main.kind || a.ready_gear(g) <= i64::from(g == main) {
                return false;
            }
            supplied += g.points();
        }
        if supplied < main.points() {
            return false;
        }
        if let Some(g) = spare {
            a.add(Asset::Gear(g), -1);
        }
        a.add(material, supplied - main.points() - a.qty(material));
        let product = Recipe::Doubling.at_level(main, main.level + 1);
        self.finish_upgrade(id, main, product, charge);
        true
    }

    fn finish_upgrade(&mut self, id: usize, main: Gear, product: Gear, charge: i64) {
        let a = &mut self.accounts[id];
        a.add(Asset::Gear(main), -1);
        if a.match_purchase.is_some_and(|(g, _, _)| g == main) {
            a.match_purchase = None;
        }
        a.add(Asset::Gear(product), 1);
        a.cash -= charge;
        self.treasury += charge;
        self.upgrade_fees += charge;
        a.stats.upgrades += 1;
    }
}
