//! Stable assignments for cumulative five-stock contests. Seat numbers are
//! zero-based. Group A1 takes the final 200 seats and never moves again.
use crate::config::Config;
use anyhow::{ensure, Context, Result};

pub const ACCOUNTS: usize = 4_000;
pub const GROUP_SIZE: usize = 200;
pub const ROUNDS: usize = 10;

pub fn group(round: usize, account: usize) -> Option<usize> {
    let from_end = (ACCOUNTS - 1).checked_sub(account)?;
    let number = 1 + from_end / GROUP_SIZE;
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
    use crate::dividend_lab::{load, DividendWorld, Pool, Rights, Role};
    use std::path::Path;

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
                trader_pct: round as u32 * 5,
                trend_share: 50,
                retire_shield: true,
            });
            let members = s.members(&cfg).unwrap().unwrap();
            let world = DividendWorld::new(&cfg, &s, cfg.seed).unwrap();
            let private = ACCOUNTS - round * GROUP_SIZE;
            assert_eq!(world.earners, private);
            let rights = world.five.as_ref().unwrap().rights.as_ref().unwrap();
            assert_eq!(rights.recipients, private * 60 / 100);
            let frame = world.frame(cfg.ticks - 1);
            for (i, member) in members.iter().enumerate() {
                let m = member.unwrap();
                if i < private {
                    assert_eq!(world.roles[i], Role::Earner);
                    assert!(!m.trading_only && m.style_slot < 3 && group(round, i).is_none());
                    if round == 0 {
                        profiles.push(m.style_slot);
                    }
                    assert_eq!(m.style_slot, profiles[i]);
                } else {
                    assert_eq!(group(round, i), Some((ACCOUNTS - i).div_ceil(GROUP_SIZE)));
                    assert!(m.trading_only && world.roles[i] == Role::Public);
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
                assert_eq!((c.key, c.cohort), contracts[i]);
            }
        }
    }
}
