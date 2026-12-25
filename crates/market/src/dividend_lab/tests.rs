use super::*;
use crate::engine::Shared;
use bot_api::{Action, Bot, Observation};
use std::sync::{Arc, Mutex};

pub(super) fn tiny() -> (Config, Settings) {
    let (mut cfg, mut settings) = load(
        Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../scenarios/dividend-lab.toml")
            .as_path(),
    )
    .unwrap();
    cfg.ticks = 61;
    for group in &mut cfg.bots {
        if group.bot == "learner" {
            group.count = 10;
        }
    }
    settings.shocks = vec![Shock {
        stock: "S1".into(),
        tick: 10,
        delta: -170,
        lag: 4,
        ramp: 5,
        common: false,
    }];
    (cfg, settings)
}

#[test]
fn signed_carry_survives_sales_and_reversals() {
    let mut wallet = Wallet::new(2);
    assert_eq!(wallet.accrue(0, 3, -4, 10), -1);
    assert_eq!(wallet.remainder[0], -2);
    assert_eq!(wallet.accrue(0, 0, 12, 10), 0);
    assert_eq!(wallet.accrue(0, 2, 5, 10), 0);
    assert_eq!(wallet.accrue(1, 2, 1, 10), 0);
    assert_eq!(wallet.accrue(0, 1, 2, 10), 1);
    assert_eq!(wallet.remainder, [0, 2]);
}

#[test]
fn changing_the_pool_only_erases_ineligible_contracts() {
    let (cfg, mut s) = tiny();
    let make = |settings: &mut Settings, trader_pct| {
        settings.pool = Some(Pool {
            seed: 993,
            trend_share: 50,
            retire_shield: false,
            trader_pct,
        });
        DividendWorld::new(&cfg, settings, 77)
    };
    let all = make(&mut s, 0).unwrap();
    let mid = make(&mut s, 40).unwrap();
    let few = make(&mut s, 80).unwrap();
    assert!(make(&mut s, 100).is_err());
    assert_eq!((all.earners, mid.earners, few.earners), (30, 18, 6));
    for (w, count) in [(&all, 3), (&mid, 2), (&few, 1)] {
        for stock in 0..w.width {
            assert_eq!(
                w.roles
                    .iter()
                    .enumerate()
                    .filter(|(i, r)| **r == Role::Earner
                        && w.contracts[i * w.width + stock].cohort == RESILIENT)
                    .count(),
                count
            );
        }
    }
    for t in [0, 10, 19, 39, 60] {
        let base = all.frame(t);
        for world in [&mid, &few] {
            let f = world.frame(t);
            for (i, r) in world.roles.iter().enumerate() {
                if few.roles[i] == Role::Earner {
                    assert!(*r == Role::Earner);
                }
                let range = i * world.width..(i + 1) * world.width;
                if *r == Role::Earner {
                    assert_eq!(f.rows[range.clone()], base.rows[range]);
                } else {
                    assert!(f.rows[range]
                        .iter()
                        .all(|v| *v == DividendSample::default()));
                }
            }
            assert_eq!(f.panel().earners, world.earners);
            for j in 0..world.width {
                assert_eq!(
                    f.totals[j].centers,
                    f.rows
                        .chunks_exact(world.width)
                        .map(|row| i64::from(row[j].center))
                        .sum::<i64>()
                );
            }
        }
    }
}

#[test]
fn paths_jump_ramp_and_survive_ring_reuse() {
    let (cfg, mut s) = tiny();
    s.freeze_personal = true;
    let w = DividendWorld::new(&cfg, &s, 99).unwrap();
    let get = |t| w.frame(t).rows.clone();
    let before = get(9);
    let now = get(10);
    let delaying = get(13);
    let midway = get(14);
    let end = get(18);
    assert_eq!(now, get(10));
    let mut counts = [0; 3];
    for a in 0..w.roles.len() {
        let k = a * w.width;
        if w.roles[a] != Role::Earner {
            assert!(before[k..k + w.width]
                .iter()
                .all(|x| *x == DividendSample::default()));
            continue;
        }
        let cohort = w.contracts[k].cohort;
        counts[cohort] += 1;
        assert_eq!(now[k].center - before[k].center, [-170, 0, 0][cohort]);
        assert_eq!(delaying[k].center, now[k].center);
        assert_eq!(midway[k].center - before[k].center, [-170, -34, 0][cohort]);
        assert_eq!(end[k].center - before[k].center, [-170, -170, 0][cohort]);
        assert_eq!(end[k + 1].center, before[k + 1].center);
    }
    assert_eq!(counts, [9, 18, 3]);
    let f = w.frame(18);
    assert_eq!(f.totals[0].positive, 3);
    assert_eq!(f.panel().account(w.roles.len()), None);
    assert_eq!(f.panel().account(usize::MAX), None);
    for t in 0..w.width {
        assert_eq!(
            f.totals[t].centers,
            f.rows
                .chunks_exact(w.width)
                .map(|r| i64::from(r[t].center))
                .sum::<i64>()
        );
    }
}

#[test]
fn rolling_protection_keeps_exact_population_and_other_streams() {
    let (cfg, mut s) = tiny();
    s.permanent = 0;
    s.changing = 0;
    let fixed = DividendWorld::new(&cfg, &s, 14).unwrap();
    s.rotation = Some(Rotation {
        stock: "S1".into(),
        start: 14,
        replace_ticks: 3,
    });
    // S1's second group is still changing at 14.
    assert!(DividendWorld::new(&cfg, &s, 14).is_err());
    let r = s.rotation.as_mut().unwrap();
    r.start = 20;
    r.replace_ticks = 0;
    assert!(DividendWorld::new(&cfg, &s, 14).is_err());
    s.rotation.as_mut().unwrap().replace_ticks = 3;
    let moving = DividendWorld::new(&cfg, &s, 14).unwrap();
    let mut time_protected = vec![0; fixed.roles.len()];
    for t in 0..cfg.ticks {
        let f = fixed.frame(t);
        let m = moving.frame(t);
        if t < 20 || t == 49 {
            assert_eq!(f.rows, m.rows);
        }
        if t >= 20 {
            assert_eq!(m.totals[0].positive, 3);
        }
        for (a, count) in time_protected.iter_mut().enumerate() {
            let before = f.panel().account(a).unwrap();
            let after = m.panel().account(a).unwrap();
            assert_eq!(&before[1..], &after[1..]);
            assert_eq!(
                before[0].realized - before[0].center,
                after[0].realized - after[0].center
            );
            if (20..50).contains(&t) && after[0].center > 0 {
                *count += 1;
            }
        }
    }
    for (i, n) in time_protected.into_iter().enumerate() {
        assert_eq!(n, if fixed.roles[i] == Role::Earner { 3 } else { 0 });
    }
}

#[test]
fn flat_signal_adds_noise_without_changing_payment_or_center() {
    let (cfg, mut s) = tiny();
    let w = DividendWorld::new(&cfg, &s, 77).unwrap();
    s.flat_noise = 0;
    let clear = DividendWorld::new(&cfg, &s, 77).unwrap();
    let mut a = Account::new(
        2,
        "x".into(),
        "x".into(),
        "learner".into(),
        1000,
        vec![0; w.width],
    );
    a.private = Some(Box::new(Wallet::new(w.width)));
    let treasury = AtomicI64::new(0);
    let f = w.frame(3);
    assert_eq!(f.rows, clear.frame(3).rows);
    w.settle(&mut a, &f, &treasury);
    let row = f.panel().account(2).unwrap();
    let values: Vec<_> = row.iter().map(|x| i64::from(x.realized)).collect();
    assert_ne!(a.private.as_ref().unwrap().observed, values);
    assert_eq!(a.cash, 1000);
    clear.settle(&mut a, &f, &treasury);
    assert_eq!(a.private.as_ref().unwrap().observed, values);
    a.shares.fill(1000);
    w.settle(&mut a, &f, &treasury);
    assert_eq!(a.private.as_ref().unwrap().observed, values);
    assert_eq!(a.cash - 1000, values.iter().sum::<i64>());
    assert_eq!(a.stats.dividends, -treasury.load(Ordering::Relaxed));
}

#[test]
fn public_account_never_gets_a_flat_signal_a_dividend_or_an_oracle_panel() {
    let (cfg, mut s) = tiny();
    s.pool = Some(Pool {
        seed: 72,
        trend_share: 50,
        retire_shield: false,
        trader_pct: 40,
    });
    let world = DividendWorld::new(&cfg, &s, 66).unwrap();
    let idx = world
        .roles
        .iter()
        .position(|&role| role == Role::Public)
        .unwrap();
    assert!(!world.is_oracle(idx));
    let mut a = Account::new(
        idx,
        "trader".into(),
        "test".into(),
        "learner".into(),
        1_000_000,
        vec![0; world.width],
    );
    a.private = Some(Box::new(Wallet::new(world.width)));
    let treasury = AtomicI64::new(0);
    for tick in 0..cfg.ticks {
        if tick % 2 == 0 {
            a.shares.fill(100)
        } else {
            a.shares.fill(0)
        }
        let f = world.frame(tick);
        world.settle(&mut a, &f, &treasury);
        assert!(f
            .panel()
            .account(idx)
            .unwrap()
            .iter()
            .all(|x| *x == DividendSample::default()));
        let wallet = a.private.as_ref().unwrap();
        assert!(wallet
            .observed
            .iter()
            .chain(&wallet.remainder)
            .all(|&v| v == 0));
        assert_eq!(
            (a.cash, a.stats.dividends, treasury.load(Ordering::Relaxed)),
            (1_000_000, 0, 0)
        );
        assert!(a.inbox.income.is_empty());
    }
}

#[test]
fn default_population_preserves_slot_and_clock_strata_when_converting_accounts() {
    let (cfg, _) = load(
        Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../scenarios/dividend-lab.toml")
            .as_path(),
    )
    .unwrap();
    let roster = |trader_pct| {
        Pool {
            seed: 117,
            trend_share: 50,
            retire_shield: false,
            trader_pct,
        }
        .members(&cfg)
        .unwrap()
    };
    let all = roster(0);
    let mut prev = all.clone();
    for pct in [1, 20, 40, 60, 80, 99] {
        let members = roster(pct);
        let mut offset = 0;
        for g in &cfg.bots {
            let mut slots = [0usize; 8];
            for i in offset..offset + g.count {
                if g.bot == "learner" {
                    let m = members[i].unwrap();
                    assert_eq!(m.style_slot, all[i].unwrap().style_slot);
                    assert!(!prev[i].unwrap().trading_only || m.trading_only);
                    slots[4 * usize::from(m.trading_only) + m.style_slot] += 1;
                } else {
                    assert!(members[i].is_none());
                }
            }
            if g.bot == "learner" {
                let n = g.count * pct as usize / 100;
                assert_eq!(slots[4..].iter().sum::<usize>(), n);
                assert_eq!(slots[..4].iter().sum::<usize>(), g.count - n);
                for block in slots.as_chunks::<4>().0 {
                    assert!(block.iter().max().unwrap() - block.iter().min().unwrap() <= 1);
                }
            }
            offset += g.count;
        }
        prev = members;
    }
}

#[test]
fn trend_mix_changes_only_the_two_public_styles() {
    let (cfg, mut settings) = tiny();
    let pool = |trend_share| Pool {
        seed: 42,
        trader_pct: 60,
        trend_share,
        retire_shield: false,
    };
    let baseline = pool(50).members(&cfg).unwrap();
    settings.pool = Some(pool(50));
    let old = DividendWorld::new(&cfg, &settings, 52).unwrap();
    let mut prev = vec![false; baseline.len()];
    for share in [0, 25, 50, 75, 100] {
        settings.pool = Some(pool(share));
        let world = DividendWorld::new(&cfg, &settings, 52).unwrap();
        let members = pool(share).members(&cfg).unwrap();
        let mut i = 0;
        for group in &cfg.bots {
            let (mut trend, mut pair) = (0, 0);
            for id in i..i + group.count {
                let (Some(a), Some(b)) = (members[id], baseline[id]) else {
                    assert!(members[id].is_none() && baseline[id].is_none());
                    continue;
                };
                assert_eq!(a.trading_only, b.trading_only);
                if !b.trading_only || b.style_slot >= 2 {
                    assert_eq!(a.style_slot, b.style_slot);
                } else {
                    assert!(a.style_slot < 2);
                    assert!(!prev[id] || a.style_slot == 0);
                    prev[id] = a.style_slot == 0;
                    pair += 1;
                    trend += u32::from(prev[id]);
                }
            }
            if share != 50 {
                assert_eq!(trend, (pair * share + 50) / 100);
            }
            i += group.count;
        }
        for t in [0, 30, 60] {
            assert_eq!(old.frame(t).rows, world.frame(t).rows);
        }
    }
    assert!(pool(101).members(&cfg).is_err());
}

#[test]
fn retiring_forced_sellers_preserves_private_membership_and_public_desks() {
    let (cfg, _) = load(
        Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../scenarios/dividend-five.toml")
            .as_path(),
    )
    .unwrap();
    let mut pool = Pool {
        seed: 222,
        trader_pct: 50,
        trend_share: 50,
        retire_shield: false,
    };
    let before = pool.members(&cfg).unwrap();
    pool.retire_shield = true;
    let after = pool.members(&cfg).unwrap();
    let mut count = [0; 3];
    for (old, new) in before.iter().zip(&after) {
        let Some(m) = old else {
            assert!(new.is_none());
            continue;
        };
        let n = new.unwrap();
        assert_eq!(m.trading_only, n.trading_only);
        if m.trading_only || m.style_slot != 3 {
            assert_eq!(m.style_slot, n.style_slot);
        } else {
            count[n.style_slot] += 1;
        }
    }
    assert_eq!(count.iter().sum::<usize>(), 500);
    assert!(count.iter().all(|&n| (164..=169).contains(&n)));
    assert_eq!(
        pool.classics(&cfg, &before, 60).unwrap(),
        pool.classics(&cfg, &after, 60).unwrap()
    );
    assert_eq!(
        pool.makers(&cfg, &before, 25).unwrap(),
        pool.makers(&cfg, &after, 25).unwrap()
    );
}

#[test]
fn daily_subtypes_only_replace_their_directional_public_family() {
    let (cfg, _) = load(
        Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../scenarios/dividend-five.toml")
            .as_path(),
    )
    .unwrap();
    let pool = Pool {
        seed: 20,
        trader_pct: 50,
        trend_share: 50,
        retire_shield: false,
    };
    let people = pool.members(&cfg).unwrap();
    let mut previous = vec![None; people.len()];
    for pct in [0, 25, 60, 100] {
        let chosen = pool.classics(&cfg, &people, pct).unwrap();
        let mut types = [0; 4];
        for (i, &kind) in chosen.iter().enumerate() {
            if previous[i].is_some() {
                assert_eq!(previous[i], kind);
            }
            if let Some(k) = kind {
                let m = people[i].unwrap();
                assert!(m.trading_only && m.style_slot == k / 2);
                types[k] += 1;
            }
        }
        assert!(types
            .iter()
            .all(|&n| (n as i32 - (250 * pct / 100) as i32).abs() <= 3));
        previous = chosen;
    }
    assert!(pool.classics(&cfg, &people, 101).is_err());
}

#[test]
fn makers_are_a_nested_subset_of_spread_accounts() {
    let (cfg, _) = load(
        Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../scenarios/dividend-lab.toml")
            .as_path(),
    )
    .unwrap();
    let pool = Pool {
        seed: 877,
        trader_pct: 40,
        trend_share: 65,
        retire_shield: false,
    };
    let members = pool.members(&cfg).unwrap();
    let mut prev = vec![false; members.len()];
    for pct in [0, 10, 25, 50, 100] {
        let mask = pool.makers(&cfg, &members, pct).unwrap();
        assert_eq!(mask.iter().filter(|&&b| b).count(), 4 * pct as usize);
        for (i, &yes) in mask.iter().enumerate() {
            assert!(!prev[i] || yes);
            if yes {
                assert!(members[i].is_some_and(|m| m.trading_only && m.style_slot == 2));
            }
        }
        prev = mask;
    }
    assert!(pool.makers(&cfg, &members, 101).is_err());
}

#[test]
fn authorization_and_private_payments_do_not_depend_on_workers() {
    struct Probe {
        id: usize,
        calls: Arc<Mutex<Vec<(usize, Tick, bool, i64)>>>,
    }
    impl Bot for Probe {
        fn on_tick(&mut self, o: &Observation) -> Vec<Action> {
            self.calls
                .lock()
                .unwrap()
                .push((self.id, o.tick, false, o.books[0].dividend));
            Vec::new()
        }
        fn on_dividend_panel(&mut self, o: &Observation, p: DividendPanel<'_>) -> Vec<Action> {
            assert_eq!(p.tick, o.tick);
            assert_eq!(p.earners, 30);
            assert_eq!(p.account(self.id).unwrap()[0], DividendSample::default());
            assert_eq!(o.books[0].dividend, 0);
            self.calls.lock().unwrap().push((
                self.id,
                o.tick,
                true,
                i64::from(p.account(2).unwrap()[0].realized),
            ));
            Vec::new()
        }
    }
    let run = |workers, audit| {
        let (mut cfg, s) = tiny();
        cfg.schedule.threads = workers;
        cfg.schedule.skip_decision_lag = 0;
        cfg.schedule.max_tick_skew = 2;
        let calls = Arc::new(Mutex::new(Vec::new()));
        cfg.dividend_lab = Some(s);
        assert!(Shared::new(&cfg, 481, &|_, _| None)
            .err()
            .unwrap()
            .to_string()
            .contains("dividend-lab"));
        let mut shared = Shared::new_dividend_lab(&cfg, 481, &|_, start| {
            assert!(start.rules.stocks.iter().all(|st| st.initial_dividend == 0));
            Some(Box::new(Probe {
                id: start.account_index,
                calls: calls.clone(),
            }))
        })
        .unwrap();
        if audit {
            enable_audit(&mut shared).unwrap();
        }
        shared.run().unwrap();
        let mut log = calls.lock().unwrap().clone();
        log.sort_unstable();
        assert_eq!(log.len(), 34 * 61);
        let totals: Vec<_> = shared
            .accounts
            .iter()
            .map(|a| {
                let a = a.lock();
                assert_eq!(a.stats.bot_errors, 0);
                if a.strategy != "learner" {
                    assert_eq!(a.stats.dividends, 0);
                }
                a.cash
            })
            .collect();
        for &(a, t, seen, value) in &log {
            assert_eq!(seen, a == 0 || a == 33);
            if seen {
                assert_eq!(value, log[2 * 61 + t as usize].3);
            }
            if a == 1 || a == 32 {
                assert_eq!(value, 0);
            }
        }
        (log, totals)
    };
    assert_eq!(run(1, false), run(4, true));
}

#[test]
fn live_order_settles_while_its_owner_waits_and_only_oracles_get_the_panel() {
    struct Probe {
        id: usize,
        passive: Arc<Mutex<Vec<(usize, Tick)>>>,
    }
    impl Bot for Probe {
        fn dividend_waiting(&mut self, t: Tick) -> bool {
            (1..=5).contains(&t) && self.id != 3
        }
        fn on_dividend_rest(&mut self, rest: DividendRest<'_>) {
            assert_eq!(rest.panel.is_some(), matches!(self.id, 0 | 33));
            assert_eq!(rest.samples.len(), 10);
            assert_eq!(rest.marks.len(), 10);
            if self.id == 2 {
                assert_eq!(rest.samples[0], 50);
            }
            self.passive.lock().unwrap().push((self.id, rest.tick));
        }
        fn on_tick(&mut self, obs: &Observation) -> Vec<Action> {
            match (self.id, obs.tick) {
                (2, 0) => vec![Action::limit(0, bot_api::Side::Sell, 1200, 8)],
                (3, 2) => vec![Action::ioc(0, bot_api::Side::Buy, 1200, 3)],
                (3, 4) => vec![Action::ioc(0, bot_api::Side::Buy, 1200, 2)],
                (2, 6) => {
                    assert_eq!(obs.skipped, 0);
                    assert_eq!(obs.account.shares[0], 95);
                    assert_eq!(obs.open_orders.len(), 1);
                    assert_eq!(obs.open_orders[0].remaining, 3);
                    assert_eq!(obs.fills.iter().map(|f| f.qty).sum::<i64>(), 5);
                    assert!(obs.fills.iter().all(|f| f.maker));
                    vec![Action::Cancel {
                        order_id: obs.open_orders[0].order_id,
                    }]
                }
                _ => Vec::new(),
            }
        }
    }
    let (mut cfg, mut s) = tiny();
    cfg.ticks = 7;
    cfg.schedule.threads = 1;
    s.shocks.clear();
    s.permanent = 0;
    s.changing = 0;
    s.noise = 0;
    s.centers.fill(50);
    cfg.dividend_lab = Some(s);
    let passive = Arc::new(Mutex::new(Vec::new()));
    let mut lab = Shared::new_dividend_lab(&cfg, 948, &|_, start| {
        Some(Box::new(Probe {
            id: start.account_index,
            passive: passive.clone(),
        }))
    })
    .unwrap();
    enable_audit(&mut lab).unwrap();
    lab.run().unwrap();
    assert_eq!(passive.lock().unwrap().len(), 33 * 5);
    let a = lab.accounts[2].lock();
    assert_eq!(a.stats.bot_errors, 0);
    assert_eq!(a.stats.trades, 2);
    assert_eq!(a.stats.decisions, 2);
    assert_eq!(a.stats.skipped, 0);
    assert_eq!(a.private.as_ref().unwrap().rested, 5);
    // Receipts are delivered before the next personal settlement, even in rest.
    assert_eq!(
        a.stats.dividends,
        9 * 30 + (2 * 100 + 2 * 97 + 2 * 95) * 50 / 1000
    );
    assert_eq!(a.private.as_ref().unwrap().remainder[0], 200);
    assert_eq!(a.reserved_sell[0], 0);
}

#[test]
fn slow_private_learner_misses_decisions_but_no_cashflows() {
    struct Idle;
    impl Bot for Idle {
        fn on_tick(&mut self, _: &Observation) -> Vec<Action> {
            Vec::new()
        }
    }
    let (mut cfg, s) = tiny();
    cfg.dividend_lab = Some(s);
    let run = |lagged: bool| {
        let mut lab = Shared::new_dividend_lab(&cfg, 8, &|_, _| Some(Box::new(Idle))).unwrap();
        enable_audit(&mut lab).unwrap();
        let id = 2;
        for t in 0..cfg.ticks {
            if t == 10 {
                let mut a = lab.accounts[id].lock();
                for _ in 0..8 {
                    a.decision_pace
                        .record(10_000_000, cfg.schedule.decision_budget_us);
                }
            }
            let lag = if lagged && (10..20).contains(&t) {
                2
            } else {
                0
            };
            lab.step(id, t, t + lag);
        }
        let a = lab.accounts[id].lock();
        assert_eq!(a.stats.skipped, if lagged { 10 } else { 0 });
        assert_eq!(a.stats.decisions + a.stats.skipped, u64::from(cfg.ticks));
        assert_eq!(a.stats.bot_errors, 0);
        let w = a.private.as_ref().unwrap();
        assert_eq!(w.audit.as_ref().unwrap().next, cfg.ticks);
        (
            a.cash,
            a.stats.dividends,
            w.remainder.clone(),
            w.observed.clone(),
        )
    };
    assert_eq!(run(true), run(false));
}

#[test]
fn invalid_world_rejected_before_allocating() {
    let (cfg, mut s) = tiny();
    s.reset_window = 0;
    assert!(DividendWorld::new(&cfg, &s, 7).is_err());
    s.reset_window = 1;
    s.noise = i32::MAX;
    assert!(DividendWorld::new(&cfg, &s, 7).is_err());
    s.noise = 0;
    s.resilient_bps = 0;
    assert!(DividendWorld::new(&cfg, &s, 7).is_err());
    s.resilient_bps = 1000;
    s.shocks[0].tick = cfg.ticks;
    assert!(DividendWorld::new(&cfg, &s, 7).is_err());
}

/// Measure generation only, including cohort sums and rotating the read cache.
/// No account locks, matching, signal noise for empty positions, or reporting.
#[test]
#[ignore = "standalone release timing only"]
fn panel_cost() {
    use std::time::Instant;
    let (mut cfg, s) = load(
        Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../scenarios/dividend-lab.toml")
            .as_path(),
    )
    .unwrap();
    for n in [4000, 10000] {
        for g in &mut cfg.bots {
            if g.bot == "learner" {
                g.count = if g.params["memory"] == 45.0 {
                    n / 2
                } else {
                    n / 4
                };
            }
        }
        let world = DividendWorld::new(&cfg, &s, cfg.seed).unwrap();
        let mut previous = None;
        for _ in 0..3 {
            let start = Instant::now();
            let mut checksum = 0_i64;
            for tick in 0..cfg.ticks {
                let frame = world.frame(tick);
                std::hint::black_box(&frame.rows);
                checksum += frame.totals[0].realized;
            }
            let elapsed = start.elapsed().as_secs_f64();
            println!(
                "earners={n} ticks={} seed={} elapsed={elapsed:.6}s checksum={checksum}",
                cfg.ticks, cfg.seed
            );
            assert_eq!(*previous.get_or_insert(checksum), checksum);
        }
    }
}
