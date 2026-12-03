use anyhow::{ensure, Result};
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

pub const DURABILITY: u8 = 4;

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
pub enum Kind {
    Mouse,
    Leopard,
    Tiger,
    Lion,
    Elephant,
}

pub const KINDS: [Kind; 5] = [
    Kind::Mouse,
    Kind::Leopard,
    Kind::Tiger,
    Kind::Lion,
    Kind::Elephant,
];

impl Kind {
    pub fn base_price(self) -> i64 {
        [800, 1000, 1200, 1400, 1600][self as usize]
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize)]
pub struct Gear {
    pub kind: Kind,
    pub level: u8,
    pub durability: u8,
}

impl Gear {
    pub fn new(kind: Kind) -> Self {
        Self {
            kind,
            level: 0,
            durability: DURABILITY,
        }
    }
    pub fn points(self) -> i64 {
        (2_i64 << self.level) * i64::from(self.durability)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize)]
pub enum Asset {
    Gear(Gear),
    Material(Kind),
}

impl Asset {
    pub fn kind(self) -> Kind {
        match self {
            Self::Gear(g) => g.kind,
            Self::Material(k) => k,
        }
    }
    pub fn points(self) -> i64 {
        match self {
            Self::Gear(g) => g.points(),
            Self::Material(_) => 1,
        }
    }
    pub fn reference(self) -> i64 {
        self.kind().base_price() * self.points() / Gear::new(self.kind()).points()
    }
    pub fn label(self) -> String {
        match self {
            Self::Gear(g) => format!("{:?}-L{}-D{}", g.kind, g.level, g.durability),
            Self::Material(k) => format!("{k:?}-material"),
        }
    }
}

#[derive(Deserialize, Serialize, Debug, Clone)]
#[serde(deny_unknown_fields)]
pub struct Config {
    pub seed: u64,
    pub ticks: u32,
    pub lock_ticks: u32,
    pub dealers: usize,
    pub retail: usize,
    pub retail_cash_cents: i64,
    pub dealer_cash_cents: i64,
    pub opening_per_kind_per_dealer: i64,
    pub treasury_cents: i64,
    pub purse_cents: i64,
    pub upgrade_fee_cents: i64,
    pub leopard_start: u32,
    pub leopard_end: u32,
    pub featured_level_bonus: f64,
    pub valuation_ticks: u32,
    pub valuation_min_units: i64,
}

impl Config {
    pub fn validate(&self) -> Result<()> {
        ensure!(
            (4..self.ticks).contains(&self.lock_ticks),
            "require 4 <= lock_ticks < ticks"
        );
        ensure!(
            self.dealers > 0 && self.retail >= 8,
            "need initial sellers and at least eight retail accounts"
        );
        ensure!(
            self.dealers
                .checked_add(self.retail)
                .is_some_and(|n| n <= u32::MAX as usize),
            "account ID overflow"
        );
        ensure!(
            0 < self.purse_cents && self.purse_cents <= self.treasury_cents,
            "treasury must cover the first purse"
        );
        ensure!(
            self.retail_cash_cents > 0
                && self.dealer_cash_cents >= 0
                && self.opening_per_kind_per_dealer > 0,
            "invalid opening endowment"
        );
        let opening_cash = i128::from(self.treasury_cents)
            + self.dealers as i128 * i128::from(self.dealer_cash_cents)
            + self.retail as i128 * i128::from(self.retail_cash_cents);
        let max_tables = ((self.retail + self.dealers) as i128 * i128::from(self.ticks)
            / i128::from(self.lock_ticks))
            / 8;
        let max_points =
            self.dealers as i128 * i128::from(self.opening_per_kind_per_dealer) * 5 * 8
                + max_tables * 24;
        ensure!(
            max_tables < i128::from(u32::MAX) / 8
                && opening_cash + max_points * 1600 < i128::from(i64::MAX) / 128,
            "scenario exceeds integer accounting range"
        );
        ensure!(
            self.purse_cents <= i64::MAX / 100 && self.upgrade_fee_cents > 0,
            "invalid prize or upgrade fee"
        );
        ensure!(
            self.valuation_ticks > 0 && self.valuation_min_units > 0,
            "invalid valuation window"
        );
        ensure!(
            self.leopard_start <= self.leopard_end && self.leopard_end <= self.ticks,
            "invalid leopard event interval"
        );
        ensure!(
            self.featured_level_bonus.is_finite() && self.featured_level_bonus.abs() <= 10.,
            "invalid event strength"
        );
        Ok(())
    }
    pub fn leopard_event(&self, tick: u32) -> bool {
        (self.leopard_start..self.leopard_end).contains(&tick)
    }
}

#[derive(Clone, Copy, Debug)]
pub struct Order {
    pub id: u64,
    pub side: bot_api::Side,
    pub qty: i64,
    pub price: i64,
}

#[derive(Default, Serialize)]
pub struct Stats {
    pub buys: i64,
    pub sells: i64,
    pub upgrades: u32,
    pub starts: u32,
    pub retreats: u32,
    pub eliminations: u32,
    pub crowns: u32,
    pub prize_cents: i64,
    pub loot_points: i64,
    pub drops: u32,
}

pub struct Account {
    pub cash: i64,
    pub bag: BTreeMap<Asset, i64>,
    pub orders: BTreeMap<Asset, Order>,
    pub unlock: u32,
    pub opening: i64,
    pub stats: Stats,
}
impl Account {
    pub fn new(cash: i64) -> Self {
        Self {
            cash,
            bag: BTreeMap::new(),
            orders: BTreeMap::new(),
            unlock: 0,
            opening: cash,
            stats: Stats::default(),
        }
    }
    pub fn qty(&self, a: Asset) -> i64 {
        self.bag.get(&a).copied().unwrap_or(0)
    }
    pub fn add(&mut self, a: Asset, q: i64) {
        let n = self.qty(a) + q;
        assert!(n >= 0);
        if n == 0 {
            self.bag.remove(&a);
        } else {
            self.bag.insert(a, n);
        }
    }
}
