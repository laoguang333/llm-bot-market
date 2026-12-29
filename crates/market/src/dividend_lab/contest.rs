//! Stable assignments for cumulative five-stock contests. Seat numbers are
//! zero-based. Group A1 takes the final 200 seats and never moves again.
use crate::config::Config;
use anyhow::{ensure, Context, Result};

pub const ACCOUNTS: usize = 4_000;
/// Size of each original A1..A10 group and of every timing block.
pub const GROUP_SIZE: usize = 200;
const ORIGINAL_ROUNDS: usize = 10;
const SMALL_GROUP: usize = 40;
const PARTS: usize = GROUP_SIZE / SMALL_GROUP;
pub const ROUNDS: usize = 20;
pub const LEAGUE_MAX: usize = 150;

/// The first 20 groups are the incumbent strategies. New cohorts occupy two
/// quartets (1 fast, 2 medium, 1 slow per quartet). No incumbent is resized on
/// admission. The two capital reserves are installed even in control games.
#[derive(Clone, Copy, Debug, serde::Serialize)]
pub struct League {
    pub founders: usize,
    pub shuffle: bool,
    pub order_seed: u64,
}

impl League {
    pub fn public_count(self, round: usize) -> usize {
        self.founders * ROUNDS + (round - ROUNDS) * 8
    }

    fn quartet(account: usize) -> usize {
        let k = (ACCOUNTS - 1) - account;
        (k / GROUP_SIZE) * 50
            + match k % GROUP_SIZE {
                n @ 0..50 => n,
                n @ 50..150 => (n - 50) / 2,
                n => n - 150,
            }
    }

    pub fn group(self, round: usize, account: usize) -> Option<usize> {
        let q = Self::quartet(account);
        let base = self.founders / 4 * ROUNDS;
        let number = if q < base {
            1 + q / (self.founders / 4)
        } else if (800..864).contains(&q) {
            24 + (q - 800) / 2 * 4
        } else if q < 800 {
            let pair = (q - base) / 2;
            21 + pair + pair / 3
        } else {
            return None;
        };
        (number <= round).then_some(number)
    }

    pub fn fund(self, cfg: &mut Config) -> Result<()> {
        ensure!(
            (4..=120).contains(&self.founders) && self.founders.is_multiple_of(4),
            "founder seats must be a multiple of four in 4..120"
        );
        let mut i = 0;
        let mut rows: Vec<crate::config::BotGroupCfg> = Vec::new();
        for template in &cfg.bots {
            let start = rows.len();
            for _ in 0..template.count {
                let shares = match Self::quartet(i) {
                    800..864 => 20,
                    900..964 => 180,
                    _ => 100,
                };
                if start == rows.len() || rows.last().unwrap().shares_each != shares {
                    let mut row = template.clone();
                    row.shares_each = shares;
                    row.cash = 6000 * shares;
                    row.count = 0;
                    rows.push(row);
                }
                rows.last_mut().unwrap().count += 1;
                i += 1;
            }
        }
        ensure!(i == ACCOUNTS, "invalid league population");
        cfg.bots = rows;
        Ok(())
    }
}

pub fn member(round: usize, league: Option<League>, i: usize) -> Option<usize> {
    match league {
        Some(l) => l.group(round, i),
        None => group(round, i),
    }
}

pub fn trader_pct(round: usize) -> u32 {
    let seats = round.min(ORIGINAL_ROUNDS) * GROUP_SIZE
        + round.saturating_sub(ORIGINAL_ROUNDS) * SMALL_GROUP;
    (seats * 100 / ACCOUNTS) as u32
}

/// Keep each 200-seat contract quota intact until its first replacement.
/// Then split just that block into five fixed quota bands. Slice from the
/// end of each timing stratum without changing the account or clock order.
pub(super) fn band(round: usize, account: usize) -> usize {
    let from_end = ACCOUNTS - 1 - account;
    let block = from_end / GROUP_SIZE;
    if round <= ORIGINAL_ROUNDS || block < ORIGINAL_ROUNDS {
        return block;
    }
    let first = ORIGINAL_ROUNDS + (block - ORIGINAL_ROUNDS) * PARTS;
    if round <= first {
        return first;
    }
    let part = match from_end % GROUP_SIZE {
        n @ 0..50 => n / 10,
        n @ 50..150 => (n - 50) / 20,
        n => (n - 150) / 10,
    };
    first + part
}

pub fn group(round: usize, account: usize) -> Option<usize> {
    if account >= ACCOUNTS || round > ROUNDS {
        return None;
    }
    let number = 1 + band(round, account);
    (number <= round).then_some(number)
}

/// Repeat the ordinary 1:2:1 timing strata within every replacement block.
/// Otherwise early entrants would all inherit the slowest decision budget.
pub fn arrange(cfg: &mut Config) -> Result<()> {
    cfg.bots.retain(|g| g.bot == "learner");
    let blocks = ACCOUNTS / GROUP_SIZE;
    ensure!(
        cfg.bots.len() == 3
            && cfg
                .bots
                .iter()
                .zip([1000, 2000, 1000])
                .all(|(g, n)| g.count == n
                    && g.cash == 600_000
                    && g.shares_each == 100
                    && g.shares.is_empty()
                    && g.owner.is_none()),
        "contest requires the 4000 equal ordinary opening stakes"
    );
    for g in &mut cfg.bots {
        g.count /= blocks;
    }
    cfg.bots = cfg.bots.iter().cycle().take(3 * blocks).cloned().collect();
    Ok(())
}

/// Aggregate the actual payment calendar without exposing any private
/// contract to a contest participant or duplicating the complete swap list.
pub fn rights_summary(shared: &crate::engine::Shared<'_>) -> Result<serde_json::Value> {
    let world = shared
        .dividends
        .as_ref()
        .context("missing dividend world")?;
    let plan = world
        .five
        .as_ref()
        .and_then(|p| p.rights.as_ref())
        .context("contest needs rolling rights")?;
    let counts = |masks: &[u8]| -> [usize; 5] {
        std::array::from_fn(|s| masks.iter().filter(|&&r| r & (1 << s) != 0).count())
    };
    let opening = counts(&plan.initial);
    let closing = counts(&plan.closing);
    let eligible_ticks: [u64; 5] =
        std::array::from_fn(|s| plan.eligible_ticks.iter().map(|t| u64::from(t[s])).sum());
    let mut swaps = [0_u64; 5];
    for &[_, s, _, _] in &plan.swaps {
        swaps[s as usize] += 1;
    }
    let recipients = plan.recipients;
    ensure!(
        opening == [recipients; 5]
            && closing == opening
            && eligible_ticks == [recipients as u64 * u64::from(shared.cfg.ticks - 1); 5],
        "contest rights quota mismatch"
    );
    for (i, &role) in world.roles.iter().enumerate() {
        if role == super::Role::Earner {
            ensure!(
                super::private_mask(&shared.accounts[i].lock()) == Some(plan.closing[i]),
                "contest final rights mismatch for account {i}"
            );
        } else {
            ensure!(
                plan.initial[i] == 0 && plan.closing[i] == 0 && plan.eligible_ticks[i] == [0; 5],
                "public participant acquired private rights"
            );
        }
    }
    Ok(
        serde_json::json!({"recipients":recipients, "opening":opening, "closing":closing,
        "eligible_ticks":eligible_ticks, "swaps":swaps}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::dividend_lab::{load, DividendWorld, Pool, Rights, Role, EARLY, LATE, RESILIENT};
    use std::path::Path;

    #[test]
    fn league_balances_all_cohorts_without_moving_incumbents() {
        for founders in [4, 20, 40, 60, 100, 120] {
            let spec = League {
                founders,
                shuffle: true,
                order_seed: 9,
            };
            let (mut cfg, _) = load(
                &Path::new(env!("CARGO_MANIFEST_DIR")).join("../../scenarios/dividend-five.toml"),
            )
            .unwrap();
            arrange(&mut cfg).unwrap();
            spec.fund(&mut cfg).unwrap();
            let mut accounts = vec![];
            for b in &cfg.bots {
                accounts.extend(std::iter::repeat_n(
                    (b.cash, b.shares_each, b.params["every"] as usize),
                    b.count,
                ));
            }
            assert_eq!(accounts.len(), ACCOUNTS);
            assert_eq!(accounts.iter().map(|a| a.0).sum::<i64>(), 2_400_000_000);
            assert_eq!(accounts.iter().map(|a| a.1).sum::<i64>(), 400_000);
            let mut prev = vec![None; ACCOUNTS];
            for round in 20..=LEAGUE_MAX {
                let mut counts = vec![[0; 3]; round + 1];
                for (i, &(cash, shares, every)) in accounts.iter().enumerate() {
                    let group = spec.group(round, i);
                    if prev[i].is_some() {
                        assert_eq!(prev[i], group);
                    }
                    prev[i] = group;
                    counts[group.unwrap_or(0)][every - 2] += 1;
                    if let Some(k) = group {
                        assert_eq!(shares, if k > 20 && k % 4 == 0 { 20 } else { 100 });
                        assert_eq!(cash, 6000 * shares);
                    }
                }
                for (k, slots) in counts.iter().enumerate() {
                    let n = match k {
                        0 => ACCOUNTS - spec.public_count(round),
                        1..=20 => founders,
                        _ => 8,
                    };
                    assert_eq!(*slots, [n / 4, n / 2, n / 4]);
                }
            }
        }
    }

    #[test]
    fn league_fractional_percentages_still_have_exact_rounded_rights() {
        let (mut cfg, mut s) =
            load(&Path::new(env!("CARGO_MANIFEST_DIR")).join("../../scenarios/dividend-five.toml"))
                .unwrap();
        arrange(&mut cfg).unwrap();
        let l = League {
            founders: 20,
            shuffle: true,
            order_seed: 1,
        };
        l.fund(&mut cfg).unwrap();
        cfg.ticks = 125;
        for n in [20, 21, 22, 23, 24, 25, 50, 99, 100, 149, 150] {
            let f = s.five.as_mut().unwrap();
            f.contest_round = Some(n);
            f.league = Some(l);
            f.turnover = None;
            f.rights = Some(Rights {
                pct: 60,
                tenure: 12000,
            });
            s.pool = Some(Pool {
                seed: 47,
                trader_pct: (l.public_count(n) / 40) as u32,
                trend_share: 50,
                retire_shield: true,
            });
            let world = DividendWorld::new(&cfg, &s, cfg.seed).unwrap();
            assert_eq!(world.earners, ACCOUNTS - l.public_count(n));
            let rights = world.five.as_ref().unwrap().rights.as_ref().unwrap();
            assert_eq!(rights.recipients, (world.earners * 60 + 50) / 100);
            for (i, role) in world.roles.iter().enumerate() {
                assert_eq!(*role == Role::Public, l.group(n, i).is_some());
                if *role == Role::Public {
                    assert_eq!(rights.eligible_ticks[i], [0; 5]);
                }
            }
        }
    }

    #[test]
    fn contest_adds_only_the_tail_of_each_original_clock_stratum() {
        let mut expected = vec![None; ACCOUNTS];
        for round in 0..=ROUNDS {
            if (1..=10).contains(&round) {
                let start = ACCOUNTS - round * 200;
                expected[start..start + 200].fill(Some(round));
            } else if round > 10 {
                let base = if round <= 15 { 1800 } else { 1600 };
                let part = (round - 11) % 5;
                for (end, size) in [(50, 10), (150, 20), (200, 10)] {
                    let stop = base + end - part * size;
                    expected[stop - size..stop].fill(Some(round));
                }
            }
            for (i, &id) in expected.iter().enumerate() {
                assert_eq!(group(round, i), id, "round {round}, account {i}");
            }
            assert_eq!(group(round, ACCOUNTS), None);
        }
    }

    #[test]
    fn contest_replacements_preserve_openings_and_isolate_entitlements() {
        let (mut cfg, mut s) =
            load(&Path::new(env!("CARGO_MANIFEST_DIR")).join("../../scenarios/dividend-five.toml"))
                .unwrap();
        arrange(&mut cfg).unwrap();
        cfg.ticks = 125;
        assert_eq!(cfg.bots.len(), ACCOUNTS / GROUP_SIZE * 3);
        for block in cfg.bots.chunks_exact(3) {
            for (g, (n, every)) in block.iter().zip([(50, 2.), (100, 3.), (50, 4.)]) {
                assert_eq!((g.count, g.params["every"]), (n, every));
                assert_eq!((g.cash, g.shares_each), (600_000, 100));
            }
        }
        let mut profiles = Vec::new();
        let mut contracts = Vec::new();
        for round in 0..=ROUNDS {
            let f = s.five.as_mut().unwrap();
            f.contest_round = Some(round);
            f.turnover = None;
            f.rights = Some(Rights {
                pct: 60,
                tenure: 12_000,
            });
            s.pool = Some(Pool {
                seed: 47,
                trader_pct: trader_pct(round),
                trend_share: 50,
                retire_shield: true,
            });
            let members = s.members(&cfg).unwrap().unwrap();
            let world = DividendWorld::new(&cfg, &s, cfg.seed).unwrap();
            let private = if round <= 10 {
                ACCOUNTS - round * 200
            } else {
                2000 - (round - 10) * 40
            };
            assert_eq!(trader_pct(round) as usize * 40, ACCOUNTS - private);
            assert_eq!(world.earners, private);
            let rights = world.five.as_ref().unwrap().rights.as_ref().unwrap();
            assert_eq!(rights.recipients, private * 60 / 100);
            for stock in 0..5 {
                let mut counts = [0; 3];
                for (i, role) in world.roles.iter().enumerate() {
                    if *role == Role::Earner {
                        counts[world.contracts[i * 5 + stock].cohort] += 1;
                    }
                }
                assert_eq!(counts[RESILIENT], private / 10);
                assert_eq!(counts[EARLY], private * 3 / 10);
                assert_eq!(counts[LATE], private * 6 / 10);
                for masks in [&rights.initial, &rights.closing] {
                    let actual = masks.iter().filter(|&&m| m & (1 << stock) != 0).count();
                    assert_eq!(actual, rights.recipients);
                }
            }
            let frame = world.frame(cfg.ticks - 1);
            for (i, member) in members.iter().enumerate() {
                let m = member.unwrap();
                if group(round, i).is_none() {
                    assert_eq!(world.roles[i], Role::Earner);
                    assert!(!m.trading_only && m.style_slot < 3);
                    if round == 0 {
                        profiles.push(m.style_slot);
                    }
                    assert_eq!(m.style_slot, profiles[i]);
                } else {
                    assert!(m.trading_only && world.roles[i] == Role::Public);
                    assert_eq!((rights.initial[i], rights.closing[i]), (0, 0));
                    assert_eq!(rights.eligible_ticks[i], [0; 5]);
                    for sample in &frame.rows[i * 5..i * 5 + 5] {
                        assert_eq!((sample.center, sample.realized), (0, 0));
                    }
                }
            }
            for (i, c) in world.contracts.iter().enumerate() {
                if round == 0 {
                    contracts.push((c.key, c.cohort));
                }
                let account = i / 5;
                let just_split = (round == 11 && (1800..2000).contains(&account))
                    || (round == 16 && (1600..1800).contains(&account));
                if just_split {
                    contracts[i].1 = c.cohort;
                }
                assert_eq!((c.key, c.cohort), contracts[i]);
            }
        }
    }
}
