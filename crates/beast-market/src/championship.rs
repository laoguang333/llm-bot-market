use crate::{arena::bout_probability, model::*};
use serde::{Deserialize, Serialize};

#[derive(Clone, Copy, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Championship {
    #[serde(default)]
    pub small_steps: bool,
    #[serde(default)]
    pub plan_progression: bool,
    pub wind_ticks: u32,
    pub wind_bonus: f64,
    pub stake_scale_cents: i64,
    pub binding_fee_cents: i64,
    #[serde(default = "crate::model::full_access")]
    pub binding_access_percent: u8,
    pub crown_seekers_percent: u8,
    pub late_drop_multiplier: u8,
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
    pub fn drops(self, tick: u32, ticks: u32) -> i64 {
        if tick >= ticks.div_ceil(2) {
            i64::from(self.late_drop_multiplier)
        } else {
            1
        }
    }
    pub fn bind_fee(self, g: Gear) -> i64 {
        let l = i64::from(g.level);
        let factor = if self.small_steps {
            1 + l * (l + 1) / 2
        } else {
            1 + l
        };
        self.binding_fee_cents * factor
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
    pub fn odds(self, a: Entry, b: Entry, wind: Kind, unarmed: f64) -> f64 {
        let normalized = |x| match x {
            Loadout::Equipped(g) if self.small_steps => (
                Loadout::Equipped(Gear { level: 0, ..g }),
                self.effective_level(g.level),
            ),
            _ => (x, 0.),
        };
        let (ga, la) = normalized(a.gear);
        let (gb, lb) = normalized(b.gear);
        let base = bout_probability(ga, gb, 0., unarmed);
        let advantage = la - lb + self.boost(a.gear, a.stake as f64, wind)
            - self.boost(b.gear, b.stake as f64, wind);
        // The fight's probability cap still applies at arbitrarily large grade gaps.
        if self.small_steps && advantage.abs() > 100. {
            let log_odds = base.ln() - (-base).ln_1p() + advantage * 3_f64.ln();
            return (1. / (1. + (-log_odds).exp())).clamp(0.04, 0.96);
        }
        let factor = 3_f64.powf(advantage);
        (base * factor / (1. - base + base * factor)).clamp(0.04, 0.96)
    }
}
