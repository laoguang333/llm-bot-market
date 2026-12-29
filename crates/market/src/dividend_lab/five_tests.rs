use super::*;
use crate::dividend_lab::{load, DividendWorld, Pool, Wallet};

fn scenario() -> (Config, Settings) {
    let (mut cfg, mut s) = load(
        &std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../scenarios/dividend-five.toml"),
    )
    .unwrap();
    for group in &mut cfg.bots {
        if group.bot == "learner" {
            group.count /= 100;
        }
    }
    s.pool = Some(Pool {
        trader_pct: 40,
        seed: 57,
        trend_share: 50,
        retire_shield: false,
    });
    (cfg, s)
}

#[test]
fn passive_opening_ledger_matches_untouched_wallets_and_partial_bar() {
    use crate::{
        dividend_lab::{enable_audit, Bar, Rights, BAR},
        engine::Shared,
    };
    use bot_api::{Action, Bot, Observation};

    struct Holder;
    impl Bot for Holder {
        fn on_tick(&mut self, _: &Observation) -> Vec<Action> {
            Vec::new()
        }
    }
    let (mut cfg, mut settings) = scenario();
    cfg.ticks = 503;
    settings.five.as_mut().unwrap().rights = Some(Rights {
        pct: 60,
        tenure: 120,
    });
    cfg.dividend_lab = Some(settings);
    for threads in [1, 3] {
        cfg.schedule.threads = threads;
        let mut market =
            Shared::new_dividend_lab(&cfg, 771, &|_, _| Some(Box::new(Holder))).unwrap();
        enable_audit(&mut market).unwrap();
        let run = market.run().unwrap();
        let w = market.dividends.as_ref().unwrap();
        assert_eq!(w.passive.get().is_some(), run.threads == 1);
        let ledger = w.passive_report(&market).unwrap();
        assert!(ledger.hold.iter().any(|&paid| paid != 0));
        for account in &market.accounts {
            let a = account.lock();
            assert_eq!(a.stats.dividends, ledger.hold[a.idx]);
        }
        let mut bars = vec![vec![Bar::default(); cfg.ticks.div_ceil(BAR) as usize]; WIDTH];
        ledger.write_bars(&mut bars, true);
        for (i, bar) in bars[0].iter().enumerate() {
            let f = w.frame(((i as Tick + 1) * BAR).min(cfg.ticks) - 1);
            let positives = f
                .rows
                .as_chunks::<WIDTH>()
                .0
                .iter()
                .filter(|row| row[0].realized > 0)
                .count();
            assert_eq!(
                bar.mean_center,
                f.totals[0].centers as f64 / f.earners as f64
            );
            assert_eq!(
                bar.positive_sample_fraction,
                positives as f64 / f.earners as f64
            );
        }
    }
}

#[test]
fn private_rights_expire_and_return_with_no_retroactive_payments_or_panel_leaks() {
    let (mut cfg, mut s) = scenario();
    cfg.ticks = 2503;
    let mut make = |tenure, multiple| {
        let spec = s.five.as_mut().unwrap();
        spec.rights = Some(crate::dividend_lab::Rights { pct: 60, tenure });
        spec.growth = Some(Growth { stock: 4, multiple });
        DividendWorld::new(&cfg, &s, 771).unwrap()
    };
    let fixed = make(0, 10);
    let main = make(180, 10);
    let matched = make(180, 1);
    let path = main.five.as_ref().unwrap();
    let plan = path.rights.as_ref().unwrap();
    let mut marks = plan.initial.clone();
    let mut durations = vec![[0u32; 5]; marks.len()];
    let mut pair_ticks = vec![vec![0u32; path.pairs.len()]; marks.len()];
    let mut events = plan.swaps.iter().peekable();
    let mut times = vec![[0; 5]; marks.len()];
    assert_eq!(marks, fixed.frame(0).rights);
    assert_eq!(main.frame(0).rows, fixed.frame(0).rows);
    assert!(marks.iter().any(|&v| v > 0 && v < 31));
    for t in 0..cfg.ticks {
        while events.peek().is_some_and(|e| e[0] == t) {
            let &[_, s, i, j] = events.next().unwrap();
            let flag = 1 << s;
            assert_ne!(marks[i as usize] & flag, 0);
            assert_eq!(marks[j as usize] & flag, 0);
            for q in [i as usize, j as usize] {
                times[q][s as usize] += 1;
                marks[q] ^= flag;
            }
        }
        let a = main.frame(t);
        let b = matched.frame(t);
        let c = fixed.frame(t);
        assert_eq!(a.rights, marks);
        assert_eq!(b.rights, marks);
        assert_eq!(c.rights, plan.initial);
        assert_eq!(a.earners, plan.recipients);
        assert_eq!(a.earners, (main.earners * 60 + 50) / 100);
        for s in 0..5 {
            assert_eq!(
                marks.iter().filter(|&&x| x & (1 << s) != 0).count(),
                a.earners
            );
            let tot = &a.totals[s];
            assert_eq!(tot.centers, c.totals[s].centers);
            let mut sum = 0;
            let mut realized = 0;
            let mut pos = 0;
            for (i, &mask) in marks.iter().enumerate() {
                let j = i * 5 + s;
                let row = a.rows[j];
                if s < 4 {
                    assert_eq!(row, b.rows[j]);
                }
                if mask & (1 << s) == 0 {
                    assert_eq!(row, bot_api::DividendSample::default());
                } else {
                    assert_eq!(main.roles[i], Role::Earner);
                    durations[i][s] += u32::from(t != 0);
                    if main.contracts[j].cohort == RESILIENT {
                        assert!(row.center >= main.settings.resilient_floor);
                    }
                }
                sum += i64::from(row.center);
                realized += i64::from(row.realized);
                pos += usize::from(row.center > 0);
            }
            assert_eq!(
                (tot.centers, tot.realized, tot.positive),
                (sum, realized, pos)
            );
        }
        if t == cfg.ticks - 1 {
            assert_eq!(a.totals[4].centers, 250 * a.earners as i64);
            assert_eq!(b.totals[4].centers, 25 * b.earners as i64);
        }
        for (i, &mask) in marks.iter().enumerate() {
            for (j, pair) in path.pairs.iter().enumerate() {
                let both = (1 << pair.a) | (1 << pair.b);
                pair_ticks[i][j] += u32::from(t > 0 && mask & both == both);
            }
        }
    }
    assert!(events.next().is_none());
    assert_eq!(marks, plan.closing);
    assert_eq!(durations, plan.eligible_ticks);
    assert_eq!(pair_ticks, plan.pair_ticks);
    assert!(times.iter().any(|row| row[4] >= 4));
    for t in [0, 50, cfg.ticks - 1, 13, 0] {
        let a = main.frame(t);
        let mut mask = plan.initial.clone();
        for &[_, s, i, j] in plan.swaps.iter().take_while(|e| e[0] <= t) {
            mask[i as usize] ^= 1 << s;
            mask[j as usize] ^= 1 << s;
        }
        assert_eq!(a.rights, mask);
    }
}

#[test]
fn reject_bad_private_rights_parameters_before_initializing_the_calendar() {
    let (cfg, mut s) = scenario();
    for (pct, tenure) in [(0, 0), (100, 100), (60, 1), (50, 600001), (99, 0)] {
        s.five.as_mut().unwrap().rights = Some(crate::dividend_lab::Rights { pct, tenure });
        assert!(s.validate(&cfg).is_err());
    }
}

#[test]
fn waves_preserve_the_center_endpoints_and_integral_without_adding_new_random_draws() {
    let g = Growth {
        stock: 4,
        multiple: 10,
    };
    let n = 1200;
    let lift = |t, waves| g.target(25 * n, 25 * n, t, 600_000, waves);
    let knots = [50, 200, 200, 100, 275, 450, 350, 350, 500];
    for (i, twice_avg) in knots.iter().enumerate() {
        assert_eq!(2 * lift((i as Tick + 1) * 60_000, true), twice_avg * n);
    }
    let diff: i64 = (0..600_000).map(|t| lift(t, true) - lift(t, false)).sum();
    // Each tick has less than one thousandth of a cent of rounding
    // over the entire pool. Actual cash payments still depend on holdings.
    assert!(diff.abs() < 600_000);
    let (mut cfg, mut s) = scenario();
    cfg.ticks = 2503;
    s.five.as_mut().unwrap().growth_waves = true;
    assert!(DividendWorld::new(&cfg, &s, 771).is_err());
    let mut make = |waves, multiple| {
        let spec = s.five.as_mut().unwrap();
        spec.growth_waves = waves;
        spec.growth = Some(Growth { stock: 4, multiple });
        spec.rights = Some(crate::dividend_lab::Rights {
            pct: 60,
            tenure: 190,
        });
        DividendWorld::new(&cfg, &s, 771).unwrap()
    };
    let wave = make(true, 10);
    let linear = make(false, 10);
    let flat = make(false, 1);
    let control = make(true, 1);
    for t in 0..cfg.ticks {
        let a = wave.frame(t);
        let b = linear.frame(t);
        assert_eq!(a.rights, b.rights);
        assert_eq!(flat.frame(t).rows, control.frame(t).rows);
        for (x, y) in a
            .rows
            .as_chunks::<WIDTH>()
            .0
            .iter()
            .zip(b.rows.as_chunks::<WIDTH>().0)
        {
            assert_eq!(x[..4], y[..4]);
            assert_eq!(x[4].realized - x[4].center, y[4].realized - y[4].center);
        }
        if t <= cfg.ticks / 10 || t >= cfg.ticks * 9 / 10 {
            assert_eq!(a.rows, b.rows);
        }
    }
}

#[test]
fn growth_is_a_paired_change_of_one_hidden_center_with_an_exact_endpoint() {
    let (mut cfg, mut s) = scenario();
    cfg.ticks = 20_003;
    let mut make = |multiple| {
        s.five.as_mut().unwrap().growth = Some(Growth { stock: 4, multiple });
        DividendWorld::new(&cfg, &s, 771).unwrap()
    };
    let control = make(1);
    let trend = make(10);
    let n = trend.earners as i64;
    let mut down = false;
    let mut prev = 25 * n;
    for t in 0..cfg.ticks {
        let a = control.frame(t);
        let b = trend.frame(t);
        for (x, y) in a
            .rows
            .as_chunks::<WIDTH>()
            .0
            .iter()
            .zip(b.rows.as_chunks::<WIDTH>().0)
        {
            assert_eq!(x[..4], y[..4]);
            assert_eq!(x[4].realized - x[4].center, y[4].realized - y[4].center);
        }
        let x = a.totals[4].centers;
        let y = b.totals[4].centers;
        assert_eq!(
            y - x,
            225 * n * i64::from(t.clamp(2000, 18002) - 2000) / 16002
        );
        if t <= 2000 {
            assert_eq!(a.rows, b.rows);
        }
        if t >= 19002 {
            assert_eq!((x, y), (25 * n, 250 * n));
        }
        down |= y < prev;
        prev = y;
    }
    assert!(down);
}

#[test]
fn audited_prefix_keeps_samples_from_the_full_ramp_but_does_not_relax_normal_limits() {
    let (mut cfg, mut s) = scenario();
    s.five.as_mut().unwrap().growth = Some(Growth {
        stock: 4,
        multiple: 10,
    });
    let full = DividendWorld::new(&cfg, &s, 9091).unwrap();
    s.five.as_mut().unwrap().growth_ticks = Some(cfg.ticks);
    let calendar = cfg.ticks;
    cfg.ticks = 2_100;
    assert!(s.validate(&cfg).is_err());
    s.five.as_mut().unwrap().allow_book_prefix(calendar - 1);
    assert!(s.validate(&cfg).is_err());
    s.five.as_mut().unwrap().allow_book_prefix(calendar);
    let audit = DividendWorld::new(&cfg, &s, 9091).unwrap();
    for t in 0..cfg.ticks {
        assert_eq!(full.frame(t).rows, audit.frame(t).rows);
    }
    s.five
        .as_mut()
        .unwrap()
        .allow_book_prefix(MAX_FIVE_TICKS + 1);
    assert!(s.validate(&cfg).is_err());
}

#[test]
fn early_plateau_survives_the_growth_calendar_without_shortening_the_world() {
    let (mut cfg, mut s) = scenario();
    cfg.ticks = 8_000;
    let f = s.five.as_mut().unwrap();
    f.growth = Some(Growth {
        stock: 4,
        multiple: 10,
    });
    let standard = DividendWorld::new(&cfg, &s, 41).unwrap();
    s.five.as_mut().unwrap().growth_ticks = Some(2_000);
    let early = DividendWorld::new(&cfg, &s, 41).unwrap();
    let mut sample_varies = false;
    let n = early.earners as i64;
    for t in 0..cfg.ticks {
        let a = standard.frame(t);
        let b = early.frame(t);
        if t <= 200 {
            assert_eq!(a.rows, b.rows);
        }
        for (x, y) in a
            .rows
            .as_chunks::<WIDTH>()
            .0
            .iter()
            .zip(b.rows.as_chunks::<WIDTH>().0)
        {
            assert_eq!(x[..4], y[..4]);
            assert_eq!(x[4].realized - x[4].center, y[4].realized - y[4].center);
            sample_varies |= t >= 1900 && y[4].realized != y[4].center;
        }
        if t >= 1900 {
            assert_eq!(b.totals[4].centers, 250 * n);
        }
        if t >= 7600 {
            assert_eq!(a.rows, b.rows);
        }
    }
    assert!(sample_varies);
}

#[test]
fn long_growth_bounds_and_invalid_combinations() {
    let (mut cfg, mut s) = scenario();
    cfg.ticks = MAX_FIVE_TICKS;
    s.five.as_mut().unwrap().growth = Some(Growth {
        stock: 4,
        multiple: 10,
    });
    s.validate(&cfg).unwrap();
    cfg.ticks += 1;
    assert!(s.validate(&cfg).is_err());
    cfg.ticks = 99;
    assert!(s.validate(&cfg).is_err());
    cfg.ticks += 1;
    for (stock, multiple) in [(5, 1), (2, 0), (3, 11)] {
        s.five.as_mut().unwrap().growth = Some(Growth { stock, multiple });
        assert!(s.validate(&cfg).is_err());
    }
    s.five.as_mut().unwrap().growth = Some(Growth {
        stock: 0,
        multiple: 10,
    });
    s.five.as_mut().unwrap().regimes = None;
    assert!(s.validate(&cfg).is_err());
}

#[test]
fn staggered_paths_cover_every_tick_and_do_not_anticipate_the_end() {
    let (cfg, s) = scenario();
    let c = s.five.as_ref().unwrap().regimes.unwrap();
    let n = 2000;
    let mut directions = [false; 3];
    for seed in 0..12 {
        let (segments, levels, _) = timeline(
            &s,
            Some(c),
            seed,
            n,
            &mut vec![[0; 3]; cfg.ticks as usize * WIDTH],
        );
        let (_, shorter, _) = timeline(&s, Some(c), seed, n, &mut vec![[0; 3]; 3251 * WIDTH]);
        assert_eq!(&levels[..3251], shorter);
        let mut covered = vec![0; cfg.ticks as usize];
        let mut tail = [(0, 25); WIDTH];
        for r in segments {
            let duration = r.end - r.start;
            assert!((c.duration[0]..=c.duration[1]).contains(&duration));
            assert_eq!((r.start, r.from), tail[r.stock]);
            tail[r.stock] = (r.end, r.to);
            let delta = r.to - r.from;
            directions[(delta.signum() + 1) as usize] = true;
            assert!(delta == 0 || delta.abs() >= c.min_move);
            for t in r.start..r.end.min(cfg.ticks) {
                let y = levels[t as usize][r.stock];
                assert!((y - 25 * n).abs() <= n * i64::from(c.amplitude));
                if delta != 0 {
                    covered[t as usize] += 1;
                    if t > r.start {
                        assert_eq!(
                            (y - levels[t as usize - 1][r.stock]).signum(),
                            i64::from(delta.signum())
                        );
                    }
                }
            }
        }
        assert!(tail.iter().all(|p| p.0 >= cfg.ticks));
        assert!(covered.iter().all(|&n| n >= c.min_moving));
    }
    assert_eq!(directions, [true; 3]);
}

#[test]
fn all_earners_average_to_the_path_and_only_earners_have_samples() {
    let (mut cfg, mut s) = scenario();
    for flat in [false, true] {
        if flat {
            s.five.as_mut().unwrap().regimes = None;
        }
        let w = DividendWorld::new(&cfg, &s, 43).unwrap();
        let path = w.five.as_ref().unwrap();
        let pairs = std::mem::take(&mut cfg.combos);
        let blind = DividendWorld::new(&cfg, &s, 43).unwrap();
        cfg.combos = pairs;
        for tick in (0..cfg.ticks).step_by(7) {
            let f = w.frame(tick);
            assert_eq!(f.rows, blind.frame(tick).rows);
            for stock in 0..WIDTH {
                let mut sums = (0, 0, 0);
                for (i, role) in w.roles.iter().enumerate() {
                    let k = i * WIDTH + stock;
                    let r = f.rows[k];
                    if *role != Role::Earner {
                        assert_eq!(r, bot_api::DividendSample::default());
                    } else {
                        if w.contracts[k].cohort == RESILIENT {
                            assert!(r.center >= s.resilient_floor);
                        }
                        assert!((r.realized - r.center).abs() <= s.noise);
                    }
                    sums.0 += i64::from(r.center);
                    sums.1 += i64::from(r.realized);
                    sums.2 += usize::from(r.center > 0);
                }
                let a = &f.totals[stock];
                assert_eq!((a.centers, a.realized, a.positive), sums);
                assert_eq!(sums.0, path.targets[tick as usize][stock]);
                if flat {
                    assert_eq!(sums.0, 25 * w.earners as i64);
                }
            }
        }
    }
}

#[test]
fn private_rights_pause_accrual_without_discarding_signed_carry_or_creating_flat_noise() {
    let (mut cfg, mut s) = scenario();
    cfg.ticks = 2000;
    s.five.as_mut().unwrap().rights = Some(crate::dividend_lab::Rights {
        pct: 60,
        tenure: 130,
    });
    let w = DividendWorld::new(&cfg, &s, 111).unwrap();
    let id = w.roles.iter().position(|&v| v == Role::Earner).unwrap();
    let mut a = Account::new(id, "x".into(), "x".into(), "x".into(), 100000, vec![37; 5]);
    a.private = Some(Box::new(Wallet::new(5)));
    let treasury = AtomicI64::new(0);
    let mut paused = [false; 5];
    let mut restored = [false; 5];
    for t in 0..cfg.ticks {
        let f = w.frame(t);
        let previous = a.private.as_ref().unwrap();
        let rem = previous.remainder.clone();
        let sets: Vec<_> = previous
            .pairs
            .iter()
            .map(|p| (p.paid, p.remainder, p.set_ticks))
            .collect();
        a.shares[(t as usize) % 5] = 0;
        w.settle(&mut a, &f, &treasury);
        let x = a.private.as_ref().unwrap();
        assert_eq!(x.rights, f.rights[id]);
        for i in 0..5 {
            if x.rights & (1 << i) == 0 {
                assert_eq!(x.observed[i], 0);
                assert_eq!(x.remainder[i], rem[i]);
                paused[i] |= rem[i] != 0;
            } else if t > 0 {
                let units = a.shares[i] * i64::from(f.rows[id * 5 + i].realized) + rem[i];
                assert_eq!(x.remainder[i], units % w.scale);
                restored[i] |= paused[i] && a.shares[i] > 0;
            }
        }
        if t > 0 {
            for (j, r) in w.five.as_ref().unwrap().pairs.iter().enumerate() {
                let mask = (1 << r.a) | (1 << r.b);
                if x.rights & mask != mask {
                    let p = x.pairs[j];
                    assert_eq!(sets[j], (p.paid, p.remainder, p.set_ticks));
                }
            }
        }
        assert_eq!(a.cash - 100000, -treasury.load(Ordering::Relaxed));
        a.shares.fill(37);
    }
    assert_eq!(restored, [true; 5]);
}

#[test]
fn signed_pairs_follow_matched_sets_not_orders_and_do_not_pay_public_roles() {
    let (cfg, s) = scenario();
    let w = DividendWorld::new(&cfg, &s, 111).unwrap();
    for role in [Role::Earner, Role::Chart, Role::Oracle, Role::Public] {
        let id = w.roles.iter().position(|&v| v == role).unwrap();
        let mut a = Account::new(
            id,
            "x".into(),
            "x".into(),
            "x".into(),
            100_000,
            vec![100; WIDTH],
        );
        a.private = Some(Box::new(Wallet::new(WIDTH)));
        let treasury = AtomicI64::new(0);
        for t in 0..4 {
            a.shares = match t {
                0 => vec![100; WIDTH],
                1 => vec![50, 40, 60, 80, 999],
                2 => vec![0, 40, 0, 40, 100],
                _ => vec![25, 10, 22, 26, 0],
            };
            w.settle(&mut a, &w.frame(t), &treasury);
            assert_eq!(a.cash - 100_000, -treasury.load(Ordering::Relaxed));
            assert_eq!(
                a.cash - 100_000,
                a.stats.dividends + a.stats.combo_dividends
            );
        }
        let pairs = &a.private.as_ref().unwrap().pairs;
        if role == Role::Earner {
            assert_eq!(pairs.len(), 2);
            assert_eq!(
                (pairs[0].paid, pairs[0].remainder, pairs[0].set_ticks),
                (1, 200, 50)
            );
            assert_eq!(
                (pairs[1].paid, pairs[1].remainder, pairs[1].set_ticks),
                (-1, -968, 82)
            );
            assert_eq!(
                a.inbox
                    .income
                    .iter()
                    .filter(|x| matches!(x, Income::Combo { .. }))
                    .count(),
                2
            );
        } else {
            assert!(pairs.is_empty() && a.inbox.income.is_empty());
            assert_eq!(a.cash, 100_000);
        }
    }
    for rate in [-24, 24] {
        let mut p = Payment::default();
        for _ in 1..cfg.ticks {
            p.accrue(17, rate, 1000);
        }
        let flat = Payment::passive(17, rate, cfg.ticks - 1, 1000);
        assert_eq!(
            (p.paid, p.remainder, p.set_ticks),
            (flat.paid, flat.remainder, flat.set_ticks)
        );
    }
}

#[test]
fn invalid_pairs_and_unbounded_or_inconsistent_settings_are_rejected() {
    let (mut cfg, mut s) = scenario();
    assert!(s.validate(&cfg).is_ok());
    cfg.combos.push(cfg.combos[0].clone());
    assert!(s.validate(&cfg).is_err());
    cfg.combos.pop();
    cfg.combos[0].a_units = 2;
    assert!(s.validate(&cfg).is_err());
    cfg.combos[0].a_units = 1;
    cfg.combos[0].bonus = 1000;
    assert!(s.validate(&cfg).is_err());
    cfg.combos.clear();
    s.five
        .as_mut()
        .unwrap()
        .regimes
        .as_mut()
        .unwrap()
        .min_moving = 6;
    assert!(s.validate(&cfg).is_err());
    s.five.as_mut().unwrap().regimes = None;
    s.five
        .as_mut()
        .unwrap()
        .turnover
        .as_mut()
        .unwrap()
        .floor_pct = 0;
    assert!(s.validate(&cfg).is_err());
}

#[test]
fn earnings_reports_and_rotating_sectors_preserve_the_single_tenfold_endpoint() {
    let (_, mut s) = scenario();
    let ticks = 24000;
    let n = 240;
    let five = s.five.as_mut().unwrap();
    five.earnings_cycles = Some(crate::dividend_lab::EarningsCycles {
        period: 600,
        closed: 120,
    });
    five.growth_waves = true;
    five.regimes.as_mut().unwrap().duration = [450, 4200];
    let terms = five.regimes;
    let make = |settings: &mut Settings, multiple| {
        settings.five.as_mut().unwrap().growth = Some(Growth { stock: 4, multiple });
        let (_, values, factors) =
            timeline(settings, terms, 99, n, &mut vec![[0; 3]; ticks * WIDTH]);
        assert!(factors.is_some());
        values
    };
    let main = make(&mut s, 10);
    let flat = make(&mut s, 1);
    assert_eq!(main[0], [25 * n; WIDTH]);
    assert_eq!(main[..ticks / 10], flat[..ticks / 10]);
    for (i, (x, y)) in main.iter().zip(flat).enumerate() {
        assert_eq!(x[..4], y[..4]);
        if i >= ticks * 19 / 20 {
            assert_eq!(x[4], 250 * n);
            assert_eq!(y[4], 25 * n);
        }
    }
}

#[test]
fn transfers_require_both_an_investor_and_a_trading_pool() {
    let (cfg, mut s) = scenario();
    let rule = crate::dividend_lab::Reinvestment {
        period: 1200,
        pct: 60,
        redeem_pct: 3,
    };
    s.five.as_mut().unwrap().reinvestment = Some(rule);
    assert!(DividendWorld::new(&cfg, &s, 50).is_err());
    s.five.as_mut().unwrap().capital = Some(crate::dividend_lab::Capital {
        withdraw_pct: 70,
        ..Default::default()
    });
    assert!(DividendWorld::new(&cfg, &s, 50).is_ok());
    s.five.as_mut().unwrap().reinvestment = Some(crate::dividend_lab::Reinvestment {
        redeem_pct: 101,
        ..rule
    });
    assert!(DividendWorld::new(&cfg, &s, 50).is_err());
    s.five.as_mut().unwrap().reinvestment = Some(rule);
    s.pool.as_mut().unwrap().trader_pct = 0;
    assert!(DividendWorld::new(&cfg, &s, 50).is_err());
}

#[test]
fn exact_public_ids_keep_quotas_and_zero_private_rows() {
    let (mut cfg, mut s) = scenario();
    cfg.bots.retain(|g| g.bot == "learner");
    s.pool.as_mut().unwrap().trader_pct = 0;
    let five = s.five.as_mut().unwrap();
    five.turnover = None;
    five.rights = Some(crate::dividend_lab::Rights {
        pct: 60,
        tenure: 120,
    });
    cfg.ticks = 600;
    for count in [1, 2, 7, 10, 20] {
        let ids: Vec<_> = (0..count).map(|i| (i * 17) % 40).collect();
        s.public_ids = Some(ids.clone());
        let world = DividendWorld::new(&cfg, &s, 123).unwrap();
        assert_eq!(world.earners, 40 - count);
        for stock in 0..5 {
            let protected = world
                .earner_ids
                .iter()
                .filter(|&&id| world.contracts[id * 5 + stock].cohort == RESILIENT)
                .count();
            assert_eq!(protected, (40 - count).div_ceil(10));
        }
        let plan = world.five.as_ref().unwrap().rights.as_ref().unwrap();
        for id in ids {
            assert_eq!(plan.eligible_ticks[id], [0; 5]);
            assert_eq!(plan.initial[id], 0);
        }
    }
    for bad in [vec![4, 4], vec![40]] {
        s.public_ids = Some(bad);
        assert!(s.members(&cfg).is_err());
    }
}
