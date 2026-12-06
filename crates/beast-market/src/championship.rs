use crate::{arena::bout_probability, model::*};
use serde::{Deserialize, Serialize};

const POINTS_PER_ODDS_DECADE: f64 = 400.;

#[derive(Clone, Copy, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Championship {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub cashout: Option<Cashout>,
    #[serde(default)]
    pub small_steps: bool,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub base_market: bool,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub volume_probing: bool,
    #[serde(default)]
    pub uniform_matchups: bool,
    #[serde(default = "default_matchup_chance")]
    pub standard_matchup_chance: f64,
    #[serde(default = "default_matchup_chance")]
    pub mouse_counter_chance: f64,
    #[serde(default = "default_duel_win_cap_percent")]
    pub duel_win_cap_percent: u8,
    #[serde(default)]
    pub plan_progression: bool,
    #[serde(default)]
    pub material_intensive: bool,
    #[serde(default = "default_wagers")]
    pub wagers_cents: [i64; 8],
    pub wind_ticks: u32,
    pub wind_bonus: f64,
    pub stake_scale_cents: i64,
    pub binding_fee_cents: i64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub equipment_lifetime_ticks: Option<u32>,
    #[serde(default = "crate::model::full_access")]
    pub binding_access_percent: u8,
    pub crown_seekers_percent: u8,
    pub late_drop_multiplier: u8,
    #[serde(default)]
    pub late_awards: Option<Awards>,
    #[serde(default)]
    pub early_awards: Option<Awards>,
}

#[derive(Debug, Clone, Copy, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Cashout {
    pub refund_percent: [u8; 2],
    #[serde(default = "crate::model::full_access")]
    pub policy_percent: u8,
    #[serde(default)]
    pub mirror: bool,
}
impl Cashout {
    pub fn refund(self, stake: i64, round: u32) -> i64 {
        let pct = self.refund_percent[(round - 2) as usize];
        (i128::from(stake) * i128::from(pct) / 100) as i64
    }
}

#[derive(Default, Debug, Clone, Copy, PartialEq, Eq, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Awards {
    pub top_four: u8,
    pub champion_extra: u8,
}
impl Awards {
    pub fn count(self, rank: usize) -> i64 {
        i64::from(rank < 4) * i64::from(self.top_four)
            + i64::from(rank == 0) * i64::from(self.champion_extra)
    }
    pub fn expected_value(self, first_win: f64, crown: f64, unit_value: f64) -> f64 {
        if self.top_four == self.champion_extra {
            (first_win + crown) * (f64::from(self.top_four) * unit_value)
        } else {
            (first_win * f64::from(self.top_four) + crown * f64::from(self.champion_extra))
                * unit_value
        }
    }
    pub fn total(self) -> i128 {
        4 * i128::from(self.top_four) + i128::from(self.champion_extra)
    }
}

#[derive(Clone, Copy, Debug, Serialize)]
pub struct Entry {
    pub gear: Loadout,
    pub permanent: bool,
    pub stake: i64,
}
impl From<Loadout> for Entry {
    fn from(gear: Loadout) -> Self {
        Self {
            gear,
            permanent: false,
            stake: 0,
        }
    }
}

fn default_matchup_chance() -> f64 {
    0.60
}

fn default_duel_win_cap_percent() -> u8 {
    96
}

pub fn default_wagers() -> [i64; 8] {
    [0, 200, 500, 1000, 2000, 4000, 8000, 16000]
}

impl Championship {
    pub fn wind(self, tick: u32) -> Kind {
        let cycle = [
            Kind::Tiger,
            Kind::Lion,
            Kind::Leopard,
            Kind::Mouse,
            Kind::Elephant,
        ];
        cycle[(tick / self.wind_ticks) as usize % cycle.len()]
    }
    pub fn drops(self, tick: u32, ticks: u32) -> Awards {
        if tick >= ticks.div_ceil(2) {
            self.late_awards.unwrap_or(Awards {
                top_four: self.late_drop_multiplier,
                champion_extra: self.late_drop_multiplier,
            })
        } else {
            self.early_awards.unwrap_or(Awards {
                top_four: 1,
                champion_extra: 1,
            })
        }
    }
    pub fn bind_fee(self, g: Gear) -> i64 {
        let l = i64::from(g.level);
        if self.base_market {
            let tier = l / 5;
            return self.binding_fee_cents * (4 + 20 * tier * tier + l % 5) / 4;
        }
        let factor = if self.small_steps {
            1 + l * (l + 1) / 2
        } else {
            1 + l
        };
        if self.material_intensive && l > 2 {
            // Preserve the early fees; charge half of later increments.
            4 * self.binding_fee_cents + (factor - 4) * self.binding_fee_cents / 2
        } else {
            self.binding_fee_cents * factor
        }
    }
    fn boost(self, gear: Loadout, stake: f64, wind: Kind) -> f64 {
        let (cap, field) = match gear {
            Loadout::Unarmed => (0.65, 0.),
            Loadout::Equipped(g) => (
                1.65 + 0.25 * self.effective_level(g.level) / (1. + self.effective_level(g.level)),
                if g.kind == wind { self.wind_bonus } else { 0. },
            ),
        };
        field + cap * stake / (self.stake_scale_cents as f64 + stake)
    }
    fn effective_level(self, level: u32) -> f64 {
        f64::from(level)
            * if self.small_steps {
                1.2_f64.log(3.)
            } else {
                1.
            }
    }
    pub fn duel_win_bounds(self) -> [f64; 2] {
        [
            f64::from(100 - self.duel_win_cap_percent) / 100.,
            f64::from(self.duel_win_cap_percent) / 100.,
        ]
    }

    fn matchup(self, a: Loadout, b: Loadout, unarmed: f64) -> (f64, f64) {
        let normalized = |x| match x {
            Loadout::Equipped(g) if self.small_steps => (
                Loadout::Equipped(Gear { level: 0, ..g }),
                self.effective_level(g.level),
            ),
            _ => (x, 0.),
        };
        let (ga, la) = normalized(a);
        let (gb, lb) = normalized(b);
        let (base, levels) = match (ga, gb) {
            (Loadout::Equipped(x), Loadout::Equipped(y)) if self.uniform_matchups => {
                let base = match (x.kind, y.kind) {
                    (Kind::Mouse, Kind::Elephant) => self.mouse_counter_chance,
                    (Kind::Elephant, Kind::Mouse) => 1. - self.mouse_counter_chance,
                    (x, y) if x > y => self.standard_matchup_chance,
                    (x, y) if x < y => 1. - self.standard_matchup_chance,
                    _ => 0.50,
                };
                (base, f64::from(x.level) - f64::from(y.level))
            }
            _ => (bout_probability(ga, gb, 0., unarmed), 0.),
        };
        let matchup_points = POINTS_PER_ODDS_DECADE * (base / (1. - base)).log10();
        (matchup_points, levels + la - lb)
    }

    pub fn odds(self, a: Entry, b: Entry, wind: Kind, unarmed: f64) -> f64 {
        let (points, levels) = self.matchup(a.gear, b.gear, unarmed);
        let advantage = levels + self.boost(a.gear, a.stake as f64, wind)
            - self.boost(b.gear, b.stake as f64, wind);
        self.probability(points, advantage)
    }

    // All eight stakes face the same mix of opponents. Share matchup and
    // boost work while accumulating each column in the original field order.
    pub fn field_odds(
        self,
        gear: Loadout,
        field: &[(Loadout, f64)],
        other: i64,
        wind: Kind,
        unarmed: f64,
    ) -> [f64; 8] {
        let boosts = self.wagers_cents.map(|s| self.boost(gear, s as f64, wind));
        let mut sums = [0.; 8];
        let mut total = 0.;
        for &(op, weight) in field {
            let (points, levels) = self.matchup(gear, op, unarmed);
            let rival = self.boost(op, other as f64, wind);
            total += weight;
            for i in 0..8 {
                sums[i] += self.probability(points, levels + boosts[i] - rival) * weight;
            }
        }
        sums.map(|sum| sum / total)
    }

    fn probability(self, matchup_points: f64, advantage: f64) -> f64 {
        let advantage_points = (POINTS_PER_ODDS_DECADE * 3_f64.log10()) * advantage;
        let score = matchup_points + advantage_points;
        let [min, max] = self.duel_win_bounds();
        (1. / (1. + 10_f64.powf(-score / POINTS_PER_ODDS_DECADE))).clamp(min, max)
    }
}
