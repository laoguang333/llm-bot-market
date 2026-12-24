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
    });
    (cfg, s)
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
        for (x, y) in a.rows.chunks_exact(5).zip(b.rows.chunks_exact(5)) {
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
        for (x, y) in a.rows.chunks_exact(5).zip(b.rows.chunks_exact(5)) {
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
        let (segments, levels) = timeline(
            &s,
            Some(c),
            seed,
            n,
            &mut vec![[0; 3]; cfg.ticks as usize * WIDTH],
        );
        let (_, shorter) = timeline(&s, Some(c), seed, n, &mut vec![[0; 3]; 3251 * WIDTH]);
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
