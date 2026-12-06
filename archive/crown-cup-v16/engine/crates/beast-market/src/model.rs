use anyhow::{ensure, Result};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, VecDeque};

pub const DURABILITY: u32 = 4;

fn default_leopard_drop_chance() -> f64 {
    0.75
}

fn default_purchase_delay() -> u32 {
    5
}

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

pub fn default_base_prices() -> [i64; 5] {
    [800, 1000, 1200, 1400, 1600]
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize)]
pub struct Gear {
    pub kind: Kind,
    pub level: u32,
    pub durability: u32,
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

#[derive(Clone, Copy, Default, PartialEq, Eq)]
pub enum Recipe {
    #[default]
    Doubling,
    SmallSteps,
    MaterialIntensive,
    GradedDurability,
    FiveLevelTiers,
}
impl Recipe {
    // (starting band offset, cost at the milestone, subsequent per-grade increment).
    const TIER_PREMIUMS: [(i64, i64, i64); 3] = [(0, 3, 0), (1, 35, 15), (2, 180, 45)];
    pub fn base(self, kind: Kind) -> Gear {
        Gear {
            durability: if self == Self::FiveLevelTiers {
                8
            } else {
                DURABILITY
            },
            ..Gear::new(kind)
        }
    }
    pub fn tradable(self, asset: Asset) -> bool {
        self != Self::FiveLevelTiers || asset == Asset::Gear(self.base(asset.kind()))
    }
    pub fn copies(self, gear: Gear) -> i64 {
        match self {
            Self::Doubling => 1_i64 << gear.level,
            Self::FiveLevelTiers => {
                let target = i64::from(gear.level) + 1;
                let tier = target / 5;
                1 + target % 5 / 2
                    + Self::TIER_PREMIUMS
                        .iter()
                        .map(|(offset, cost, step)| {
                            let bands = (tier - offset).max(0);
                            cost * bands.pow(2) + target % 5 * step * bands
                        })
                        .sum::<i64>()
            }
            Self::SmallSteps => 1 + i64::from(gear.level) / 2,
            Self::MaterialIntensive | Self::GradedDurability => {
                1 + i64::from(gear.level) / 2 + 3 * i64::from(gear.level.saturating_sub(2))
            }
        }
    }
    pub fn invested(self, level: u32) -> i64 {
        let l = i64::from(level);
        match self {
            Self::Doubling => 1_i64 << level,
            Self::FiveLevelTiers => {
                let tier = l / 5;
                let within = l % 5;
                // Sum complete five-grade bands and the partial final band, including the main.
                let premium: i64 = Self::TIER_PREMIUMS
                    .iter()
                    .map(|(offset, cost, step)| {
                        let h = (tier - offset).max(0);
                        cost * (5 * ((h - 1) * h * (2 * h - 1) / 6) + (within + 1) * h * h)
                            + step * (5 * (h - 1) * h + within * (within + 1) / 2 * h)
                    })
                    .sum();
                9 * tier + within + 1 + within * within / 4 + premium
            }
            Self::SmallSteps | Self::MaterialIntensive | Self::GradedDurability => {
                let extra = if matches!(self, Self::MaterialIntensive | Self::GradedDurability) {
                    (l - 3).max(0)
                } else {
                    0
                };
                1 + ((l + 1) / 2) * ((l + 2) / 2) + 3 * extra * (extra + 1) / 2
            }
        }
    }
    pub fn at_level(self, main: Gear, level: u32) -> Gear {
        let extra = if self == Self::FiveLevelTiers {
            4 * (level - main.level)
        } else if self == Self::GradedDurability {
            level - main.level
        } else {
            0
        };
        Gear {
            level,
            durability: main.durability + extra,
            ..main
        }
    }
    pub fn points(self, asset: Asset) -> i64 {
        match asset {
            Asset::Material(_) => 1,
            Asset::Gear(g) if matches!(self, Self::GradedDurability | Self::FiveLevelTiers) => {
                // A pristine piece contains exactly the full material cost at every grade.
                let full = 8 * i128::from(self.invested(g.level));
                (full * i128::from(g.durability)
                    / i128::from(self.at_level(self.base(g.kind), g.level).durability))
                    as i64
            }
            Asset::Gear(g) => 2 * i64::from(g.durability) * self.invested(g.level),
        }
    }
    pub fn reference(self, asset: Asset, base_prices: &[i64; 5]) -> i64 {
        base_prices[asset.kind() as usize] * self.points(asset) / 8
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
    pub fn label(self) -> String {
        match self {
            Self::Gear(g) => format!("{:?}-L{}-D{}", g.kind, g.level, g.durability),
            Self::Material(k) => format!("{k:?}-material"),
        }
    }
}

/// Public event logs represent an unarmed seat as null and an equipped seat as its gear.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(untagged)]
pub enum Loadout {
    Unarmed,
    Equipped(Gear),
}

impl Loadout {
    pub fn broken(self) -> bool {
        matches!(self, Self::Equipped(g) if g.durability == 0)
    }
    pub fn points(self) -> i64 {
        match self {
            Self::Unarmed => 0,
            Self::Equipped(g) => g.points(),
        }
    }
}

#[derive(Default, Debug, Clone, Copy, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum ArenaRules {
    #[default]
    Treasury,
    Open,
}
impl ArenaRules {
    pub fn shares(self) -> [i64; 8] {
        match self {
            Self::Treasury => [40, 24, 16, 8, 4, 4, 2, 2],
            Self::Open => [45, 25, 15, 15, 0, 0, 0, 0],
        }
    }
}
fn zero_percent(p: &u8) -> bool {
    *p == 0
}

fn default_campaign() -> bool {
    true
}

fn default_unarmed_win_chance() -> f64 {
    0.35
}

#[derive(Deserialize, Serialize, Debug, Clone)]
#[serde(deny_unknown_fields)]
pub struct Config {
    pub seed: u64,
    pub ticks: u32,
    pub lock_ticks: u32,
    #[serde(default = "default_purchase_delay")]
    pub purchase_delay_ticks: u32,
    pub players: usize,
    #[serde(default,skip_serializing_if="is_zero_size")]
    pub cup_team_size: usize,
    pub opening_cash_cents: i64,
    pub opening_per_kind: i64,
    pub treasury_cents: i64,
    pub purse_cents: i64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub purse_range_cents: Option<[i64; 2]>,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub observe_procurement: bool,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub two_sided_quotes: bool,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub observe_block_orders: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub market_makers: Option<crate::dealers::Settings>,
    #[serde(default)]
    pub arena_rules: ArenaRules,
    #[serde(default = "default_unarmed_win_chance")]
    pub unarmed_win_chance: f64,
    #[serde(default)]
    pub entry_fee_cents: i64,
    #[serde(default)]
    pub allow_forging: bool,
    #[serde(default)]
    pub use_value_percent: u8,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub adaptive_market: bool,
    #[serde(default, skip_serializing_if = "zero_percent")]
    pub planner_percent: u8,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub mirror_planners: bool,
    #[serde(default, skip_serializing_if = "zero_percent")]
    pub equipment_planner_percent: u8,
    #[serde(default, skip_serializing_if = "zero_percent")]
    pub procurement_percent: u8,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub graded_durability: bool,
    #[serde(default = "default_campaign")]
    pub active_campaign: bool,
    pub upgrade_fee_cents: i64,
    #[serde(default)]
    pub beast_loot: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub championship: Option<crate::championship::Championship>,
    #[serde(default)]
    pub specialties: bool,
    #[serde(default = "full_access")]
    pub market_access_percent: u8,
    pub leopard_start: u32,
    pub leopard_end: u32,
    #[serde(default = "default_leopard_drop_chance")]
    pub leopard_drop_chance: f64,
    pub featured_level_bonus: f64,
    #[serde(default = "default_base_prices")]
    pub base_prices_cents: [i64; 5],
    #[serde(default)]
    pub valuation_history_ticks: u32,
    pub valuation_ticks: u32,
    pub valuation_min_units: i64,
}

pub fn full_access() -> u8 {
    100
}

fn is_zero_size(x:&usize)->bool{*x==0}
impl Config {
    pub fn purse_at(&self, tick: u32) -> i64 {
        let Some([start, end]) = self.purse_range_cents else {
            return self.purse_cents;
        };
        let last = self.ticks - self.lock_ticks;
        let at = tick.min(last);
        let numerator =
            i128::from(start) * i128::from(last - at) + i128::from(end) * i128::from(at);
        ((numerator + i128::from(last / 2)) / i128::from(last)) as i64
    }
    pub fn recipe(&self) -> Recipe {
        if self.championship.is_some_and(|c| c.base_market) {
            Recipe::FiveLevelTiers
        } else if self.graded_durability {
            Recipe::GradedDurability
        } else if self.championship.is_some_and(|c| c.material_intensive) {
            Recipe::MaterialIntensive
        } else if self.championship.is_some_and(|c| c.small_steps) {
            Recipe::SmallSteps
        } else {
            Recipe::Doubling
        }
    }
    pub fn upgrade_charge(&self, g: Gear) -> i64 {
        self.upgrade_fee_cents
            * if self.championship.is_some_and(|c| c.material_intensive) {
                i64::from(g.level.min(2)) + 1
            } else if self.beast_loot {
                i64::from(g.level) + 1
            } else {
                1
            }
    }
    pub fn validate(&self) -> Result<()> {
        ensure!(
            self.base_prices_cents.iter().all(|p| *p > 0)
                && (self.valuation_history_ticks == 0
                    || self.valuation_history_ticks >= self.valuation_ticks),
            "invalid reference prices or valuation history window"
        );
        ensure!(
            self.procurement_percent <= self.equipment_planner_percent
                && self.equipment_planner_percent <= self.use_value_percent
                && (self.equipment_planner_percent == 0
                    || self.adaptive_market
                        && self
                            .championship
                            .is_some_and(|c| c.plan_progression && c.material_intensive)),
            "equipment planners require the adaptive championship progression market"
        );
        ensure!(
            !self.graded_durability || self.championship.is_some_and(|c| c.material_intensive),
            "graded durability requires the material-intensive championship"
        );
        ensure!(
            self.recipe() != Recipe::FiveLevelTiers
                || self.graded_durability
                    && self
                        .championship
                        .is_some_and(|c| c.material_intensive && c.plan_progression),
            "base market requires graded championship progression"
        );
        let open = self.arena_rules == ArenaRules::Open;
        ensure!(
            self.purse_range_cents
                .is_none_or(|range| open && range.iter().all(|v| (7..=i64::MAX / 100).contains(v))),
            "invalid open-arena purse schedule"
        );
        ensure!(
            !self.observe_procurement || self.recipe() == Recipe::FiveLevelTiers,
            "procurement observation requires a base equipment market"
        );
        if let Some(c) = self.championship {
            if let Some(option) = c.cashout {
                let [semi, final_round] = option.refund_percent;
                ensure!(
                    open && semi > 0
                        && semi <= final_round
                        && final_round <= 100
                        && option.policy_percent <= 100,
                    "invalid championship cash-out terms"
                );
            }
            ensure!(
                self.beast_loot
                    && (!c.material_intensive || c.small_steps)
                    && c.wagers_cents[0] == 0
                    && c.wagers_cents.windows(2).all(|w| w[0] < w[1])
                    && (0.5..1.).contains(&c.standard_matchup_chance)
                    && (0.5..=0.96).contains(&c.mouse_counter_chance)
                    && (50..=99).contains(&c.duel_win_cap_percent)
                    && c.wind_ticks > 0
                    && c.equipment_lifetime_ticks.is_none_or(|life| {
                        life >= self.lock_ticks && self.ticks.checked_add(life).is_some()
                    })
                    && (0.0..=5.).contains(&c.wind_bonus)
                    && c.stake_scale_cents > 0
                    && (1..=i64::MAX / 128).contains(&c.binding_fee_cents)
                    && c.crown_seekers_percent <= 100
                    && c.binding_access_percent <= 100
                    && c.late_drop_multiplier > 0
                    && c.late_awards.is_none_or(|a| a.top_four > 0)
                    && c.early_awards.is_none_or(|a| a.top_four > 0),
                "invalid championship parameters"
            );
        }
        ensure!(
            !self.beast_loot || (open && !self.allow_forging),
            "beast loot uses open entry and whole base pieces"
        );
        ensure!(
            !self.specialties || self.beast_loot,
            "specialties require beast loot"
        );
        ensure!(
            self.market_access_percent <= 100,
            "invalid market access percentage"
        );
        ensure!(
            !open || self.entry_fee_cents == 0,
            "open tournaments have free entry"
        );
        ensure!(
            self.unarmed_win_chance > 0. && self.unarmed_win_chance < 1.,
            "unarmed win chance against ordinary base gear must be between 0 and 1"
        );
        ensure!(
            !open || self.purse_cents >= 7,
            "each of the top four must receive at least one cent"
        );
        ensure!(
            self.planner_percent <= self.use_value_percent
                && (self.planner_percent == 0 || (open && self.adaptive_market)),
            "craft planners require open adaptive rules and a share within use_value_percent"
        );
        ensure!(
            self.use_value_percent <= 100,
            "use_value_percent must be 0..=100"
        );
        ensure!(
            (0..=self.purse_cents / 8).contains(&self.entry_fee_cents),
            "entry fees exceed the purse or are negative"
        );
        ensure!(
            self.ticks.checked_add(self.purchase_delay_ticks).is_some(),
            "equipment maturity tick overflow"
        );
        ensure!(
            (4..self.ticks).contains(&self.lock_ticks),
            "require 4 <= lock_ticks < ticks"
        );
        ensure!(
            (8..=u32::MAX as usize).contains(&self.players),
            "require at least eight players with representable IDs"
        );
        ensure!(
            0 < self.purse_cents && self.table_subsidy() <= self.treasury_cents,
            "treasury must cover the first table subsidy"
        );
        ensure!(
            self.opening_cash_cents >= 0
                && self.opening_per_kind >= 0
                && (open || (self.opening_cash_cents > 0 && self.opening_per_kind > 0)),
            "invalid opening endowment"
        );
        let (dealer_cash, dealer_points) = match self.market_makers {
            Some(m) => {
                ensure!(
                    self.two_sided_quotes
                        && self.valuation_history_ticks > 0
                        && self.recipe() == Recipe::FiveLevelTiers
                        && m.per_kind > 0
                        && m.lot >= 20
                        && m.inventory >= m.lot
                        && m.cash_cents > 0
                        && (1..=4_999).contains(&m.min_half_spread_bps)
                        && (self.players as u128 + u128::from(m.per_kind) * 5)
                            <= u128::from(u32::MAX),
                    "invalid dealer configuration"
                );
                let count = i128::from(m.per_kind) * 5;
                (
                    count * i128::from(m.cash_cents),
                    count * i128::from(m.inventory) * 8,
                )
            }
            None => (0, 0),
        };
        let opening_cash = dealer_cash
            + i128::from(self.treasury_cents)
            + self.players as i128 * i128::from(self.opening_cash_cents);
        let max_tables =
            self.players as i128 * i128::from(self.ticks) / i128::from(self.lock_ticks) / 8;
        let max_points = dealer_points
            + self.players as i128 * i128::from(self.opening_per_kind) * 5 * 8
            + max_tables
                * self
                    .championship
                    .map_or(if self.beast_loot { 112 } else { 24 }, |c| {
                        8 * c
                            .drops(self.ticks, self.ticks)
                            .total()
                            .max(c.drops(0, self.ticks).total())
                    });
        let peak_purse = self
            .purse_range_cents
            .map_or(self.purse_cents, |[a, b]| a.max(b));
        let max_prizes = max_tables * i128::from(peak_purse);
        let circulating = opening_cash + if open { max_prizes } else { 0 };
        let max_reference = i128::from(*self.base_prices_cents.iter().max().unwrap());
        let limit = i128::from(i64::MAX) / 128;
        ensure!(
            max_tables < i128::from(u32::MAX) / 8
                && opening_cash + max_prizes <= i128::from(i64::MAX)
                && circulating < limit
                && max_points <= (limit - 1 - circulating) / max_reference,
            "scenario exceeds integer accounting range"
        );
        if self.championship.is_some() {
            ensure!(
                circulating * (i128::from(self.ticks / self.lock_ticks) + 1) + max_prizes
                    <= i128::from(i64::MAX),
                "cumulative stake accounting overflow"
            );
        }
        if let Some(c) = self.championship.filter(|c| c.small_steps) {
            // Invested copies grow as L²/4. Include the bot's next hypothetical grade
            // and leave room for adding recipe costs and binding quotes.
            let largest_factor = 8 * (max_points + 16);
            ensure!(
                largest_factor * i128::from(c.binding_fee_cents.max(self.upgrade_fee_cents))
                    < i128::from(i64::MAX) / 4,
                "progression fee exceeds accounting range"
            );
        }
        ensure!(
            self.purse_cents <= i64::MAX / 100 && self.upgrade_fee_cents > 0,
            "invalid prize or upgrade fee"
        );
        ensure!(
            !self.beast_loot || self.upgrade_fee_cents <= i64::MAX / 128,
            "upgrade charge overflow"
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
            (0.0..=1.0).contains(&self.leopard_drop_chance),
            "invalid leopard drop chance"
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
    pub fn table_subsidy(&self) -> i64 {
        match self.arena_rules {
            ArenaRules::Open => 0,
            ArenaRules::Treasury => self.purse_cents - 8 * self.entry_fee_cents,
        }
    }
}

#[derive(Clone, Copy, Debug)]
pub struct Order {
    pub basket: Option<usize>,
    pub basket_retained: i64,
    pub id: u64,
    pub posted: u32,
    pub raised_after_fill: bool,
    pub volume_probe: bool,
    pub for_upgrade: bool,
    pub side: bot_api::Side,
    pub qty: i64,
    pub price: i64,
}

#[derive(Default, Serialize)]
pub struct Stats {
    pub cashout: i64,
    pub staked: i64,
    pub bind_fees: i64,
    pub buys: i64,
    pub sells: i64,
    pub upgrades: u32,
    pub forges: u32,
    pub starts: u32,
    pub retreats: u32,
    pub eliminations: u32,
    pub crowns: u32,
    pub prize_cents: i64,
    pub loot_points: i64,
    pub drops: u64,
}

#[derive(Default)]
pub struct BoundRecord {
    pub expires_at: Option<u32>,
    pub starts: u32,
    pub crowns: u32,
}
impl BoundRecord {
    pub fn lasts_through(&self, tick: u32) -> bool {
        self.expires_at.is_none_or(|end| end >= tick)
    }
}
pub struct Account {
    pub cup_team: Option<usize>,
    pub plans_cashout: bool,
    pub basket_sample: Option<Box<crate::baskets::Sample>>,
    pub routes: [crate::routes::Route; 2],
    pub fielded_kinds: u8,
    pub equipment_planner: bool,
    pub procurement: bool,
    pub partial_purchases: u32,
    // Pending match purchase: exact gear, fee-inclusive cost, and last tick to attribute its use.
    pub match_purchase: Option<(Gear, i64, u32)>,
    pub match_buys: u32,
    pub match_uses: u32,
    // Revisit a paid-for or just-crafted project at the first available workshop tick.
    pub workshop: Option<(Kind, u32)>,
    pub may_bind: bool,
    pub permanent: BTreeMap<Gear, BoundRecord>,
    pub crown_value: f64,
    pub specialties: u8,
    pub cash: i64,
    pub bag: BTreeMap<Asset, i64>,
    pub orders: BTreeMap<(Asset, bot_api::Side), Order>,
    // Includes units reserved by a sell order. Batches are ordered by maturity.
    pub waiting: BTreeMap<Gear, VecDeque<(u32, i64)>>,
    pub unlock: u32,
    pub opening: i64,
    pub stats: Stats,
    pub patience: f64,
    pub last_ask_fill: BTreeMap<Asset, crate::adaptive::AskFill>,
    pub last_probe: [Option<u32>; 5],
}
impl Account {
    pub fn new(cash: i64) -> Self {
        Self {
            plans_cashout: false,
            cup_team: None,
            basket_sample: None,
            specialties: 0b11111,
            routes: Default::default(),
            fielded_kinds: 0,
            equipment_planner: false,
            procurement: false,
            partial_purchases: 0,
            match_purchase: None,
            match_buys: 0,
            match_uses: 0,
            workshop: None,
            may_bind: true,
            permanent: BTreeMap::new(),
            crown_value: 0.,
            cash,
            bag: BTreeMap::new(),
            orders: BTreeMap::new(),
            waiting: BTreeMap::new(),
            unlock: 0,
            opening: cash,
            stats: Stats::default(),
            patience: 0.5,
            last_ask_fill: BTreeMap::new(),
            last_probe: [None; 5],
        }
    }
    pub fn title_value(&self, cash: i64, tick: u32, cfg: &Config) -> f64 {
        if !self.equipment_planner || !cfg.active_campaign || self.crown_value == 0. {
            return self.crown_value;
        }
        let max_stake = cfg
            .championship
            .expect("equipment planner championship")
            .wagers_cents[7] as f64;
        // Keep two full wagers liquid and spread discretionary funds over expected remaining crowns.
        let games = f64::from(cfg.ticks.saturating_sub(tick)) / f64::from(cfg.lock_ticks);
        let title_rate = (f64::from(self.stats.crowns) + 1.) / (f64::from(self.stats.starts) + 8.);
        let surplus = (cash as f64 - 2. * max_stake).max(0.);
        if self.plans_cashout {
            // Budget surplus against this player's actual playing pace. A rich finalist
            // can pay more for a last crown; a player short of cash keeps the reserve.
            let pace = (f64::from(self.stats.starts) + 4.)
                / (f64::from(tick) + 4. * f64::from(cfg.lock_ticks));
            let remaining = f64::from(cfg.ticks.saturating_sub(tick)) * pace;
            return self.crown_value + surplus / (remaining * title_rate).max(1.);
        }
        self.crown_value + (surplus / (games * title_rate).max(1.)).min(max_stake)
    }
    pub fn can_equip(&self, k: Kind) -> bool {
        self.specialties & (1 << k as u8) != 0
    }
    pub fn material_routes(&mut self) -> impl Iterator<Item = &mut crate::routes::Route> {
        self.routes
            .iter_mut()
            .chain(self.basket_sample.iter_mut().map(|s| &mut s.route))
    }
    pub fn can_feed_copies(&self, main: Gear, recipe: Recipe) -> bool {
        let base = recipe.base(main.kind);
        self.ready_gear(main) > 0
            && self.ready_gear(base) >= recipe.copies(main) + i64::from(main == base)
    }
    pub fn qty(&self, a: Asset) -> i64 {
        self.bag.get(&a).copied().unwrap_or(0)
    }
    pub fn owned_gear(&self, g: Gear) -> i64 {
        let asset = Asset::Gear(g);
        self.qty(asset)
            + self
                .orders
                .get(&(asset, bot_api::Side::Sell))
                .map_or(0, |o| o.qty)
    }
    pub fn ready_gear(&self, g: Gear) -> i64 {
        let free = self.qty(Asset::Gear(g));
        let Some(batches) = self.waiting.get(&g) else {
            return free;
        };
        let pending: i64 = batches.iter().map(|&(_, n)| n).sum();
        free.min(self.owned_gear(g) - pending)
    }
    pub fn mature(&mut self, tick: u32) {
        self.waiting.retain(|_, batches| {
            while batches.front().is_some_and(|&(at, _)| at <= tick) {
                batches.pop_front();
            }
            !batches.is_empty()
        });
    }
    pub fn record_purchase(&mut self, g: Gear, ready_at: u32, qty: i64) {
        let batches = self.waiting.entry(g).or_default();
        if let Some((_, n)) = batches.back_mut().filter(|(at, _)| *at == ready_at) {
            *n += qty;
        } else {
            batches.push_back((ready_at, qty));
        }
    }
    pub fn record_sale(&mut self, g: Gear, mut qty: i64) {
        // Sell the newest unseasoned units first and preserve older, usable gear.
        let Some(batches) = self.waiting.get_mut(&g) else {
            return;
        };
        while qty > 0 {
            let Some((_, n)) = batches.back_mut() else {
                break;
            };
            let sold = qty.min(*n);
            *n -= sold;
            qty -= sold;
            if *n == 0 {
                batches.pop_back();
            }
        }
        if batches.is_empty() {
            self.waiting.remove(&g);
        }
    }
    pub fn add(&mut self, a: Asset, q: i64) {
        if q < 0 {
            if let Some(order) = self
                .orders
                .get_mut(&(a, bot_api::Side::Buy))
                .filter(|o| o.basket.is_some())
            {
                order.basket_retained = (order.basket_retained + q).max(0);
            }
        }
        let n = self.qty(a) + q;
        assert!(n >= 0);
        if n == 0 {
            self.bag.remove(&a);
        } else {
            self.bag.insert(a, n);
        }
    }
}
