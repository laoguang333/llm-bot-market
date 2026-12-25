use super::*;
use crate::news_test_support::start;

fn settings(mode: Mode) -> Settings {
    Settings {
        mode,
        execution: Execution::Follow,
        min_active: 20,
        max_active: 80,
        clusters: 8,
        seed: 1045772,
        continuous_seats: false,
        sessions: None,
    }
}

#[test]
fn random_windows_exactly_partition_the_old_decision_count() {
    for (lo, hi) in [(2, 2), (2, 9), (20, 80), (50, 50), (8, 9), (300, 500)] {
        for every in [1, 2, 3, 4, 19, 100_000] {
            for ticks in [1, 2, 3, 7, 19, 31, 58, 67, 101, 121, 1999, 2000] {
                let expected: Vec<_> = (0..ticks).collect();
                for id in [0, 1, 2, 4, 11, 93, 4001] {
                    let mut config = settings(Mode::Clustered);
                    config.min_active = lo;
                    config.max_active = hi;
                    config.validate(ticks, 4004).unwrap();
                    let plan = intervals(config, id, ticks, every);
                    let count = expected
                        .iter()
                        .filter(|&&t| (t + id as Tick % every).is_multiple_of(every))
                        .count();
                    assert_eq!(
                        plan.iter()
                            .map(|w| (w.end - w.start) as usize)
                            .sum::<usize>(),
                        count
                    );
                    assert!(plan.iter().all(|w| w.start < w.end
                        && w.end <= ticks
                        && (every == 1 || w.end - w.start <= hi)));
                    assert!(plan.windows(2).all(|w| w[0].end < w[1].start));
                }
            }
        }
    }
}

#[test]
fn correlated_clocks_create_bursts_without_changing_total_availability() {
    let counts = |mode| {
        let mut v = vec![0_i64; 2000];
        for id in 0..1000 {
            let a = intervals(settings(mode), id, 2000, 3);
            assert_eq!(a, intervals(settings(mode), id, 2000, 3));
            for w in a {
                for x in &mut v[w.start as usize..w.end as usize] {
                    *x += 1;
                }
            }
        }
        let deviations = v.iter().map(|n| (3 * n - 1000).pow(2)).sum::<i64>();
        (v.iter().sum::<i64>(), deviations)
    };
    let a = counts(Mode::Independent);
    let b = counts(Mode::Clustered);
    assert_eq!(a.0, b.0);
    assert!(b.1 > a.1 * 4);
}

#[test]
fn skips_and_final_partial_window_do_not_mint_more_time() {
    let mut s = start();
    s.rules.ticks_total = 400;
    let r = Recorder::new(400);
    let mut clock = Clock::new(&s, settings(Mode::Independent), false, r.clone());
    let x = clock.spans[0];
    let y = clock.spans[1];
    let n = clock.spans.len();
    assert_eq!(clock.enter(x.start).unwrap().left, x.end - x.start);
    assert!(clock.waiting(x.end));
    assert!(clock.enter(y.end - 1).is_some_and(|b| b.left == 1));
    if n > 2 {
        let last = clock.spans[n - 1];
        assert!(clock
            .enter(last.end - 1)
            .is_some_and(|b| b.left == 1 && b.start == last.start));
    }
    assert!(clock.waiting(400));
    assert!(r.finish().iter().map(|c| u64::from(c.active)).sum::<u64>() < r.planned());
}

#[test]
fn invalid_clocks_and_infeasible_allocations_are_rejected_up_front() {
    let mut cfg = settings(Mode::Independent);
    assert!(cfg.validate(2000, 4004).is_ok());
    assert!(cfg.validate(600_000, 4004).is_ok());
    assert!(cfg.validate(100_000, 100_000).is_err());
    cfg.clusters = 0;
    assert!(cfg.validate(2000, 4004).is_err());
    cfg.clusters = 2;
    cfg.max_active = 17;
    assert!(cfg.validate(2000, 4004).is_err());
    assert!(settings(Mode::Fixed).validate(2000, 4004).is_err());
}

#[test]
fn private_residual_budget_is_the_only_window_seen_in_a_decision() {
    let mut s = start();
    s.rules.ticks_total = 2041;
    s.params.insert("every".into(), 4.);
    let rec = Recorder::new(2041);
    let mut c = Clock::new(&s, settings(Mode::Clustered), false, rec.clone());
    let mut seen = 0;
    let mut last = 0;
    for t in 0..2041 {
        if c.waiting(t) {
            assert_eq!(last, 0);
            continue;
        }
        let b = c.enter(t).unwrap();
        if b.start < t {
            assert_eq!(b.left, last);
        } else {
            assert_eq!(last, 0);
        }
        assert!(b.left > 0 && b.left <= 80);
        last = b.left - 1;
        seen += 1;
    }
    assert_eq!(seen, rec.planned());
    assert_eq!(last, 0);
}
