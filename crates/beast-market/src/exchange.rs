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
}

pub fn fee(notional: i64) -> i64 {
    notional / 5000 + i64::from(notional % 5000 != 0)
}

pub struct Exchange {
    pub recipe: Recipe,
    pub base_prices: [i64; 5],
    pub trace_routes: bool,
    pub project_seller_receipts: [i64; 5],
    pub binding_fees: i64,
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
            recipe: Recipe::Doubling,
            base_prices: default_base_prices(),
            trace_routes: false,
            project_seller_receipts: [0; 5],
            binding_fees: 0,
            mean_stake: 0,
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
    pub(crate) fn cancel(&mut self, id: usize, asset: Asset) {
        let Some(o) = self.accounts[id].orders.remove(&asset) else {
            return;
        };
        let qty = self.books.get_mut(&asset).unwrap().cancel(o.id);
        assert_eq!(qty, o.qty);
        if o.raised_after_fill {
            self.quote_stats.raised_units_cancelled += qty;
        }
        match o.side {
            Side::Buy => self.accounts[id].cash += (o.price + fee(o.price)) * qty,
            Side::Sell => self.accounts[id].add(asset, qty),
        }
    }
    pub fn cancel_all(&mut self, id: usize) {
        let assets: Vec<_> = self.accounts[id].orders.keys().copied().collect();
        for a in assets {
            self.cancel(id, a);
        }
    }
    // One replaceable quote per account and exact SKU. Both sides reserve before matching.
    pub fn quote(
        &mut self,
        id: usize,
        tick: u32,
        asset: Asset,
        side: Side,
        price: i64,
        qty: i64,
    ) -> bool {
        self.submit(id, tick, asset, (side, false), price, qty)
    }
    pub fn buy_for_upgrade(
        &mut self,
        id: usize,
        tick: u32,
        gear: Gear,
        price: i64,
        qty: i64,
    ) -> bool {
        self.submit(id, tick, Asset::Gear(gear), (Side::Buy, true), price, qty)
    }
    fn submit(
        &mut self,
        id: usize,
        tick: u32,
        asset: Asset,
        intent: (Side, bool),
        price: i64,
        qty: i64,
    ) -> bool {
        let (side, for_upgrade) = intent;
        let a = &self.accounts[id];
        if tick < a.unlock || price <= 0 || qty <= 0 {
            return false;
        }
        let Some(unit) = price.checked_add(fee(price)) else {
            return false;
        };
        let Some(reserve) = unit.checked_mul(qty) else {
            return false;
        };
        let old = a.orders.get(&asset);
        let available = match side {
            Side::Buy => {
                a.cash
                    + old
                        .filter(|o| o.side == side)
                        .map_or(0, |o| (o.price + fee(o.price)) * o.qty)
            }
            Side::Sell => a.qty(asset) + old.filter(|o| o.side == side).map_or(0, |o| o.qty),
        };
        let needed = if side == Side::Buy { reserve } else { qty };
        if available < needed {
            return false;
        }
        if self.adaptive && old.is_some_and(|o| (o.side, o.price, o.qty) == (side, price, qty)) {
            return true; // Keep the original time priority and the actual waiting time.
        }
        self.cancel(id, asset);
        match side {
            Side::Buy => self.accounts[id].cash -= reserve,
            Side::Sell => self.accounts[id].add(asset, -qty),
        }
        let book = self.books.entry(asset).or_insert_with(|| {
            StockMarket::new(self.recipe.reference(asset, &self.base_prices), 1)
        });
        let fills = book.take(side, Some(price), qty, id as u32, tick, &mut |_, n| n);
        let mut left = qty;
        for f in fills {
            let maker = f.account as usize;
            let maker_account = &mut self.accounts[maker];
            let maker_order = maker_account.orders.get_mut(&asset).unwrap();
            if self.adaptive && side == Side::Buy {
                let delay = tick - maker_order.posted;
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
                maker_account.orders.remove(&asset);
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
                if for_upgrade {
                    self.project_seller_receipts[g.kind as usize] += amount - charge;
                }
                if self.trace_routes {
                    for r in &mut self.accounts[seller].routes {
                        r.sold(g, f.qty);
                    }
                    if side == Side::Buy
                        && g == Gear::new(g.kind)
                        && amount + charge <= (self.base_prices[g.kind as usize] / 2) * f.qty
                    {
                        let a = &mut self.accounts[buyer];
                        let origin = crate::routes::Origin::purchase(
                            tick,
                            f.price,
                            crate::routes::newly_tried(a.fielded_kinds, g.kind),
                        );
                        a.routes[0].bought(g, f.qty, origin);
                        if for_upgrade {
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
        if left > 0 {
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
                posted: tick,
                raised_after_fill,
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
            self.accounts[id].orders.insert(asset, order);
        }
        let flow = self.flow.entry(asset).or_default();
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
        true
    }

    pub fn record_books(&mut self, tick: u32, out: &mut impl Write) -> io::Result<()> {
        for (&asset, book) in &self.books {
            let f = self.flow.remove(&asset).unwrap_or_default();
            let depth = |side| {
                book.depth(side, usize::MAX)
                    .iter()
                    .map(|l| l.qty)
                    .sum::<i64>()
            };
            write!(
                out,
                "{tick},{},{},{},{},{},{},{},{},{}",
                asset.label(),
                book.best(Side::Buy).unwrap_or(0),
                book.best(Side::Sell).unwrap_or(0),
                depth(Side::Buy),
                depth(Side::Sell),
                f.buy_units,
                f.sell_units,
                f.bought_on_arrival,
                f.sold_on_arrival
            )?;
            if self.adaptive {
                let orders = |side| book.price_levels(side).map(|(_, _, n)| n).sum::<usize>();
                write!(out, ",{},{}", orders(Side::Buy), orders(Side::Sell))?;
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
        let base = Gear::new(main.kind);
        let recipe = cfg.recipe();
        let product = recipe.at_level(main, main.level + 1);
        if self.trace_routes {
            let owned_main = a.owned_gear(main);
            let owned_base = a.owned_gear(base);
            for r in &mut a.routes {
                r.upgrade(
                    main,
                    product,
                    cfg.recipe().copies(main),
                    owned_main,
                    owned_base,
                    tick,
                );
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
            for r in &mut a.routes {
                r.bind(gear, owned);
            }
        }
        a.permanent.insert(gear, BoundRecord::default());
        a.cash -= fee;
        a.stats.bind_fees += fee;
        self.binding_fees += fee;
        self.treasury += fee;
        true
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
