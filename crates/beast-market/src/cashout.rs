use crate::championship::{Cashout, Championship, Entry};
use crate::model::{Kind, Loadout};

// Public calibration of pre-table estimates against duels actually fought.
// Shrink sparse bins to the original forecast and forget old seasons of gear.
#[derive(Clone, Copy, Default)]
pub struct Calibration {
    bins: [[(f64, f64); 3]; 10],
}
impl Calibration {
    fn bin(p: f64) -> usize {
        ((p * 10.) as usize).min(9)
    }
    pub fn observe(&mut self, p: f64, round: u32, won: bool) {
        let (n, error) = &mut self.bins[Self::bin(p)][(round - 1) as usize];
        *n += 1.;
        *error += f64::from(u8::from(won)) - p;
    }
    pub fn decay(&mut self) {
        for (n, error) in self.bins.iter_mut().flatten() {
            *n *= 0.5;
            *error *= 0.5;
        }
    }
    pub fn chances(&self, p: f64, [min, max]: [f64; 2]) -> [f64; 3] {
        // A small change in the raw odds should not jump to the full
        // correction of a neighbouring bin when comparing two wagers.
        let position = (10. * p - 0.5).clamp(0., 9.);
        let lo = position.floor() as usize;
        let hi = (lo + 1).min(9);
        let weight = position.fract();
        std::array::from_fn(|round| {
            let (ln, le) = self.bins[lo][round];
            let (hn, he) = self.bins[hi][round];
            (p + (1. - weight) * le / (48. + ln) + weight * he / (48. + hn)).clamp(min, max)
        })
    }
}

// All contestants expect the same top-four drops. Only the championship's
// extra drops and the player's private value of a crown affect this choice.
#[derive(Clone, Copy)]
pub struct Payoffs {
    pub rules: Cashout,
    pub pot: f64,
    pub stake: i64,
    pub crown_extra: f64,
    pub durability: u32,
    pub wear_per_point: f64,
}
impl Payoffs {
    fn champion(self) -> f64 {
        let stake = self.stake as f64;
        stake + 0.45 * (self.pot - stake) + self.crown_extra
    }
    fn placed(self, share: f64, winner_stake: f64) -> f64 {
        share * (self.pot - winner_stake)
    }
    fn withdraw(self, round: u32, winner_stake: f64) -> f64 {
        let refund = self.rules.refund(self.stake, round) as f64;
        let share = if round == 3 { 0.25 } else { 0.15 };
        refund + share * (self.pot - refund - winner_stake)
    }
    fn wear(self, p: f64, prior_wins: u32) -> f64 {
        wear_cost(self.durability, self.wear_per_point, p, prior_wins)
    }
    fn final_options(self, p: f64, other: f64, prior_wins: u32) -> (f64, f64) {
        (
            self.withdraw(3, other),
            p * self.champion() + (1. - p) * self.placed(0.25, other) - self.wear(p, prior_wins),
        )
    }
    fn final_value(self, p: f64, other: f64, prior_wins: u32) -> f64 {
        let (stop, play) = self.final_options(p, other, prior_wins);
        stop.max(play)
    }
    #[cfg(test)]
    fn opening_value(self, [first, semi, last]: [f64; 3], other: f64, four_drops: f64) -> f64 {
        // Before seating, opponents' actual stakes are unknown.
        let final_value = self.final_value(last, other, 2);
        let play = semi * final_value + (1. - semi) * self.placed(0.15, other) - self.wear(semi, 1);
        first * (four_drops + play.max(self.withdraw(2, other)))
            - self.wear(first, 0)
            - self.stake as f64
    }
}

fn wear_cost(durability: u32, price: f64, p: f64, prior_wins: u32) -> f64 {
    let left = durability.saturating_sub(prior_wins);
    price * (p * f64::from(left.min(1)) + (1. - p) * f64::from(left.min(2)))
}

// Before seating, the pot and withdrawal terms depend only on the public
// stake tier. After seating, Field uses the actual opponents instead.
#[derive(Clone, Copy)]
pub(super) struct Opening {
    champion: f64,
    runner_up: f64,
    top_four: f64,
    stop_semi: f64,
    stop_final: f64,
    stake: f64,
}

impl Opening {
    pub fn new(rules: Cashout, purse: i64, other: f64, stake: i64) -> Self {
        let money = Payoffs {
            rules,
            pot: purse as f64 + 7. * other + stake as f64,
            stake,
            crown_extra: 0.,
            durability: 0,
            wear_per_point: 0.,
        };
        Self {
            champion: money.champion(),
            runner_up: money.placed(0.25, other),
            top_four: money.placed(0.15, other),
            stop_semi: money.withdraw(2, other),
            stop_final: money.withdraw(3, other),
            stake: stake as f64,
        }
    }

    #[inline]
    pub fn value(
        &self,
        [first, semi, last]: [f64; 3],
        extra: f64,
        drops: f64,
        durability: u32,
        wear_per_point: f64,
    ) -> f64 {
        let wear = |p, wins| wear_cost(durability, wear_per_point, p, wins);
        let final_play = last * (self.champion + extra) + (1. - last) * self.runner_up;
        let semi_loss = (1. - semi) * self.top_four;
        if wear_per_point == 0. {
            let play = semi * self.stop_final.max(final_play) + semi_loss;
            return first * (drops + play.max(self.stop_semi)) - self.stake;
        }
        let play =
            semi * self.stop_final.max(final_play - wear(last, 2)) + semi_loss - wear(semi, 1);
        first * (drops + play.max(self.stop_semi)) - wear(first, 0) - self.stake
    }
}

pub struct Field {
    // Seat zero is the deciding player. Pairing is drawn after decisions.
    odds: [[f64; 4]; 4],
    stakes: [f64; 4],
    n: usize,
}
impl Field {
    pub fn new(entries: &[Entry], rules: Championship, wind: Kind, unarmed: f64) -> Self {
        let mut odds = [[0.; 4]; 4];
        let mut stakes = [0.; 4];
        for (i, &entry) in entries.iter().enumerate() {
            stakes[i] = entry.stake as f64;
            for j in 0..i {
                odds[i][j] = rules.odds(entry, entries[j], wind, unarmed);
                odds[j][i] = 1. - odds[i][j];
            }
        }
        Self {
            odds,
            stakes,
            n: entries.len(),
        }
    }
    fn winner_stake(&self, a: usize, b: usize) -> f64 {
        self.odds[a][b] * self.stakes[a] + self.odds[b][a] * self.stakes[b]
    }
    fn semi(&self, money: Payoffs, rival: usize, finalist: usize) -> f64 {
        let p = self.odds[0][rival];
        p * money.final_value(self.odds[0][finalist], self.stakes[finalist], 1)
            + (1. - p) * money.placed(0.15, self.winner_stake(rival, finalist))
            - money.wear(p, 0)
    }
    pub fn options(&self, money: Payoffs) -> (f64, f64) {
        match self.n {
            2 => money.final_options(self.odds[0][1], self.stakes[1], 0),
            3 => {
                let bye = self.odds[1][2] * money.final_value(self.odds[0][1], self.stakes[1], 0)
                    + self.odds[2][1] * money.final_value(self.odds[0][2], self.stakes[2], 0);
                (
                    money.withdraw(2, self.winner_stake(1, 2)),
                    (bye + self.semi(money, 1, 2) + self.semi(money, 2, 1)) / 3.,
                )
            }
            4 => {
                let mut future = 0.;
                let mut winner = 0.;
                // Each of the three possible first opponents is equally likely.
                // If we leave, that same player has the bye in a three-seat bracket.
                for [r, j, k] in [[1, 2, 3], [2, 3, 1], [3, 1, 2]] {
                    for (a, b) in [(j, k), (k, j)] {
                        let weight = self.odds[a][b] / 3.;
                        future += weight * self.semi(money, r, a);
                        winner += weight * self.winner_stake(r, a);
                    }
                }
                (money.withdraw(2, winner), future)
            }
            _ => unreachable!("withdrawal requires two to four live seats"),
        }
    }
}

pub fn durability(gear: Loadout) -> u32 {
    match gear {
        Loadout::Equipped(g) => g.durability,
        Loadout::Unarmed => 0,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shared_opening_terms_match_direct_backward_induction() {
        let rules = Cashout {
            refund_percent: [80, 95],
            policy_percent: 100,
            mirror: false,
        };
        for stake in [0, 21_003, 1_600_000] {
            let other = 100_007.;
            let public = Opening::new(rules, 800_000, other, stake);
            for durability in 0..=5 {
                for wear_per_point in [0., 13_001.7] {
                    let money = Payoffs {
                        rules,
                        pot: 800_000. + 7. * other + stake as f64,
                        stake,
                        crown_extra: 44_444.3,
                        durability,
                        wear_per_point,
                    };
                    for rounds in [[0.05; 3], [0.9, 0.51, 0.1], [0.95; 3]] {
                        assert_eq!(
                            public.value(
                                rounds,
                                money.crown_extra,
                                123.4,
                                durability,
                                wear_per_point
                            ),
                            money.opening_value(rounds, other, 123.4)
                        );
                    }
                }
            }
        }
    }

    #[test]
    fn entry_prices_future_options_and_keeps_the_first_loss_at_risk() {
        let money = Payoffs {
            rules: Cashout {
                refund_percent: [50, 75],
                policy_percent: 100,
                mirror: false,
            },
            pot: 24_000.,
            stake: 2_000,
            crown_extra: 0.,
            durability: 0,
            wear_per_point: 0.,
        };
        assert_eq!(money.withdraw(2, 2_000.), 4_150.);
        assert_eq!(money.withdraw(3, 2_000.), 6_625.);
        assert_eq!(money.opening_value([0.5; 3], 2_000., 0.), 1_000.);
        assert_eq!(money.opening_value([0.5, 0.04, 0.04], 2_000., 0.), 75.);
        assert_eq!(money.opening_value([0., 1., 1.], 2_000., 0.), -2_000.);
        assert_eq!(money.rules.refund(0, 2), 0);
    }

    #[test]
    fn observed_late_rounds_only_change_their_own_forecast() {
        let mut history = Calibration::default();
        for _ in 0..48 {
            history.observe(0.55, 3, false);
        }
        let bounds = [0.05, 0.95];
        let [first, semi, final_win] = history.chances(0.55, bounds);
        assert_eq!([first, semi], [0.55; 2]);
        assert!((final_win - 0.275).abs() < 1e-9);
        assert_eq!(history.chances(0.8, bounds), [0.8; 3]);
        history.decay();
        assert!(history.chances(0.55, bounds)[2] > final_win);

        for _ in 0..500 {
            history.observe(0.92, 1, true);
            history.observe(0.08, 2, false);
        }
        assert_eq!(history.chances(0.95, bounds)[0], 0.95);
        assert_eq!(history.chances(0.05, bounds)[1], 0.05);
    }

    #[test]
    fn a_permanent_elephant_can_secure_more_cash_than_fighting_a_counter() {
        use crate::model::Config;
        let cfg: Config = toml::from_str(include_str!("../scenarios/v15.toml")).unwrap();
        let rules = cfg.championship.unwrap();
        let hero = Entry {
            gear: Loadout::Equipped(cfg.recipe().base(Kind::Elephant)),
            permanent: true,
            stake: 200_000,
        };
        let rival = Entry {
            gear: Loadout::Equipped(cfg.recipe().at_level(cfg.recipe().base(Kind::Mouse), 1)),
            permanent: false,
            stake: 400_000,
        };
        let field = Field::new(&[hero, rival], rules, Kind::Tiger, cfg.unarmed_win_chance);
        let money = Payoffs {
            rules: rules.cashout.unwrap(),
            pot: 2_600_000.,
            stake: hero.stake,
            crown_extra: 0.,
            durability: durability(hero.gear),
            wear_per_point: 0.,
        };
        let (stop, play) = field.options(money);
        assert_eq!(stop, 692_500.);
        assert_eq!(play.round(), 675_463.);
        let (stop, play) = field.options(Payoffs {
            crown_extra: 1_200_000.,
            ..money
        });
        assert!(play > stop);
    }
}
