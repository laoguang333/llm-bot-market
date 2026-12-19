//! Opt-in five-pulse experiments. No participant sees the intervention schedule.
use super::*;

#[derive(Clone, Copy, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Settings {
    pub(super) doses: [i64; 2],
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(super) flow: Option<flow::Plan>,
    #[serde(default)]
    pub(super) trim: bool,
    #[serde(default)]
    pub(super) compare_trim: bool,
    #[serde(default)]
    pub(super) live_pct: u32,
    #[serde(default)]
    pub(super) harvest_pct: u32,
    #[serde(default)]
    pub(super) responsive_pct: u32,
    #[serde(default)]
    pub(super) value_pct: u32,
}

// Fixed cohorts. Do not consume the simulation's order lottery.
pub(super) fn bucket(account: usize, salt: u32) -> u32 {
    let mut x = (account as u32).wrapping_add(salt);
    x = (x ^ (x >> 16)).wrapping_mul(0x7feb352d);
    x = (x ^ (x >> 15)).wrapping_mul(0x846ca68b);
    x ^ (x >> 16)
}

pub(super) fn live_bucket(i: usize, pct: u32) -> bool {
    pct > 0 && bucket(i, 17) % 100 < pct
}

impl Settings {
    pub(super) fn validate(self) -> Result<()> {
        if let Some(plan) = self.flow {
            plan.validate()?;
            ensure!(
                !self.uses_gap() && !self.trim && !self.compare_trim && self.harvest_pct == 0,
                "flow study needs isolated execution controls"
            );
        }
        ensure!(
            !(self.trim && self.compare_trim),
            "trim comparison requires full liquidation as its reference"
        );
        ensure!(
            self.live_pct <= 100
                && self.harvest_pct <= 100
                && self.responsive_pct <= 100
                && self.value_pct <= 100,
            "invalid cohort share"
        );
        Ok(())
    }

    pub(super) fn live(self, i: usize) -> bool {
        live_bucket(i, self.live_pct)
    }

    pub(super) fn uses_gap(self) -> bool {
        self.responsive_pct > 0 || self.value_pct > 0
    }

    // Shift both passive and marketable limits toward the personal average.
    // Do not let an order cross the trader's original price cap.
    pub(super) fn distance(self, i: usize, sign: i64, gap: f32, unit: f32, distance: i64) -> i64 {
        if self.value_pct == 0 || bucket(i, 379) % 100 >= self.value_pct {
            return distance;
        }
        let shift = (unit * gap.clamp(-1., 1.)).round() as i64;
        (distance + sign * shift).max(-(unit as i64))
    }

    // Keep the network's side and quantity. Only the probability of sending
    // the urgent protected quote varies with signed distance to the personal SMA.
    pub(super) fn urgency(self, i: usize, sign: i64, gap: f32, base: f32) -> f32 {
        if bucket(i, 2609) % 100 >= self.responsive_pct {
            return base;
        }
        let away = (gap * sign as f32).clamp(-1., 1.);
        if away > 0. {
            base * (1. - away)
        } else {
            base - (1. - base) * away
        }
    }

    // Reduce a profitable position after momentum stalls. Closed bars only,
    // symmetric in long/short, with different tolerances and lookbacks.
    pub(super) fn harvest(self, i: usize, a: &Account, h: &[Bar], unit: f32) -> bool {
        if self.harvest_pct == 0 || a.pos == 0 || a.entered >= h.len() {
            return false;
        }
        let k = bucket(i, 731);
        if k % 100 >= self.harvest_pct {
            return false;
        }
        let lookback = [2, 4, 8, 16][(k as usize >> 16) & 3];
        if h.len() <= lookback {
            return false;
        }
        let threshold = [2., 4., 8., 16.][(k as usize >> 18) & 3] * unit;
        let end = h.len() - 1;
        let last = h[end].c;
        a.pnl(last) >= threshold && (last - h[end - lookback].c) * a.pos.signum() <= 0
    }
}

// Called only on a breach. Restore a buffer instead of liquidating every lot.
pub(super) fn margin_order(position: i64, capacity: i64) -> i64 {
    position.signum() * (capacity * 9 / 10) - position
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn stretched_quotes_are_bounded_and_symmetric() {
        let s = Settings {
            doses: [5000; 2],
            flow: None,
            trim: false,
            compare_trim: false,
            live_pct: 65,
            harvest_pct: 0,
            responsive_pct: 100,
            value_pct: 100,
        };
        for side in [-1, 1] {
            assert_eq!(s.urgency(5, side, 0., 0.25), 0.25);
            assert_eq!(s.urgency(5, side, side as f32 * 0.5, 0.25), 0.125);
            assert_eq!(s.urgency(5, -side, side as f32 * 0.5, 0.25), 0.625);
            assert_eq!(s.urgency(5, side, side as f32 * 5., 0.25), 0.);
            assert_eq!(s.urgency(5, -side, side as f32 * 5., 0.25), 1.);
            assert_eq!(s.distance(5, side, side as f32 * 0.5, 4., 1), 3);
            assert_eq!(s.distance(5, -side, side as f32 * 0.5, 4., 1), -1);
            assert_eq!(s.distance(5, -side, side as f32 * 2., 4., -3), -4);
        }
    }

    #[test]
    fn margin_reduction_never_flips_and_zero_capacity_closes_everything() {
        for side in [-1, 1] {
            for lots in 1..=36 {
                for cap in 0..lots {
                    let change = margin_order(lots * side, cap);
                    assert!((1..=lots).contains(&(-side * change)));
                    assert_eq!(lots + side * change, cap * 9 / 10);
                }
            }
        }
    }

    #[test]
    fn profit_exit_requires_a_stall_and_personal_profit_in_both_directions() {
        let settings = Settings {
            doses: [5000, 10000],
            flow: None,
            trim: false,
            compare_trim: false,
            live_pct: 0,
            harvest_pct: 100,
            responsive_pct: 0,
            value_pct: 0,
        };
        for side in [-1, 1] {
            let a = Account {
                pos: 6 * side,
                avg: START as f32,
                ..Default::default()
            };
            let mut bars = vec![Bar::new(START); 20];
            assert!(!settings.harvest(1, &a, &bars, 4.));
            bars.push(Bar::new(START + side * 100));
            assert!(!settings.harvest(1, &a, &bars, 4.));
            bars.extend(vec![Bar::new(START + side * 90); 16]);
            assert!(settings.harvest(1, &a, &bars, 4.));
            assert!(!Settings {
                harvest_pct: 0,
                ..settings
            }
            .harvest(1, &a, &bars, 4.));
        }
    }
}
