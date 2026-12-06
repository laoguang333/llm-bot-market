//! Lower bounds for a buyer's own buy -> upgrade -> arena path. No item IDs or
//! FIFO assumptions: an input counts only when all unmarked copies cannot cover it.
use crate::model::{Gear, Kind, Recipe};
use std::collections::BTreeMap;

#[derive(Clone, Copy, Debug)]
pub struct Origin {
    pub first_buy: u32,
    pub last_buy: u32,
    pub min_price: i64,
    pub max_price: i64,
    pub last_upgrade: u32,
    pub new_kind: bool,
}
impl Origin {
    pub fn purchase(tick: u32, price: i64, new_kind: bool) -> Self {
        Self {
            first_buy: tick,
            last_buy: tick,
            min_price: price,
            max_price: price,
            last_upgrade: 0,
            new_kind,
        }
    }
    fn merge(self, b: Self) -> Self {
        Self {
            first_buy: self.first_buy.min(b.first_buy),
            last_buy: self.last_buy.max(b.last_buy),
            min_price: self.min_price.min(b.min_price),
            max_price: self.max_price.max(b.max_price),
            last_upgrade: self.last_upgrade.max(b.last_upgrade),
            new_kind: self.new_kind && b.new_kind,
        }
    }
}
#[derive(Default, Clone, Copy)]
pub struct Flow {
    pub bought: i64,
    pub used: i64,
    pub fielded: u32,
}
#[derive(Default)]
pub struct Route {
    stock: BTreeMap<Gear, (i64, Origin)>,
    bound: BTreeMap<Gear, Origin>,
    pub by_kind: [Flow; 5],
    pub buys: i64,
    pub used_base: i64,
    pub fielded: u32,
    pub first_species: u32,
    pub example: Option<(Gear, u32, bool, Origin)>,
}
impl Route {
    fn add(&mut self, g: Gear, n: i64, origin: Origin) {
        self.stock
            .entry(g)
            .and_modify(|(q, o)| {
                *q += n;
                *o = o.merge(origin);
            })
            .or_insert((n, origin));
    }
    pub fn bought(&mut self, g: Gear, n: i64, origin: Origin) {
        self.by_kind[g.kind as usize].bought += n;
        self.buys += n;
        self.add(g, n, origin);
    }
    fn take(&mut self, g: Gear, n: i64, owned: i64) -> Option<(i64, Origin)> {
        let (tagged, origin) = self.stock.get_mut(&g)?;
        debug_assert!(*tagged <= owned && n <= owned);
        let forced = (n - (owned - *tagged)).max(0);
        let origin = *origin;
        *tagged = (*tagged - n).max(0);
        if *tagged == 0 {
            self.stock.remove(&g);
        }
        (forced > 0).then_some((forced, origin))
    }
    pub fn sold(&mut self, g: Gear, n: i64) {
        if let Some((tagged, _)) = self.stock.get_mut(&g) {
            *tagged = (*tagged - n).max(0);
            if *tagged == 0 {
                self.stock.remove(&g);
            }
        }
    }
    pub fn upgrade(
        &mut self,
        recipe: Recipe,
        g: Gear,
        product: Gear,
        owned_main: i64,
        owned_base: i64,
        tick: u32,
    ) {
        let base = recipe.base(g.kind);
        let feed = self.take(base, recipe.copies(g) + i64::from(g == base), owned_base);
        if let Some((n, _)) = feed {
            self.by_kind[g.kind as usize].used += n;
            self.used_base += n;
        }
        let mut origin = feed.map(|(_, o)| o);
        if g != base {
            if let Some((_, o)) = self.take(g, 1, owned_main) {
                origin = Some(origin.map_or(o, |p| p.merge(o)));
            }
        }
        if let Some(mut o) = origin {
            o.last_upgrade = tick;
            self.add(product, 1, o);
        }
    }
    pub fn bind(&mut self, g: Gear, owned: i64) {
        if let Some((_, o)) = self.take(g, 1, owned) {
            if g.level > 0 {
                self.bound.insert(g, o);
            }
        }
    }
    pub fn expire_binding(&mut self, g: Gear) {
        self.bound.remove(&g);
    }
    pub fn enter(&mut self, g: Gear, bound: bool, owned: i64, tick: u32, prior_kinds: u8) {
        let origin = if bound {
            self.bound.remove(&g)
        } else {
            self.take(g, 1, owned).map(|(_, o)| o)
        };
        if let Some(o) = origin.filter(|_| g.level > 0) {
            self.by_kind[g.kind as usize].fielded += 1;
            self.fielded += 1;
            self.first_species +=
                u32::from(o.new_kind && prior_kinds != 0 && prior_kinds & (1 << g.kind as u8) == 0);
            self.example.get_or_insert((g, tick, bound, o));
        }
    }
}
pub fn newly_tried(prior: u8, kind: Kind) -> bool {
    prior != 0 && prior & (1 << kind as u8) == 0
}
