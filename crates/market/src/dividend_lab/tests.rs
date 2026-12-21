use super::*;
use crate::engine::Shared;
use bot_api::{Action, Bot, Observation};
use std::sync::{Arc, Mutex};

fn tiny() -> (Config, Settings) {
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
        let mut shared = Shared::new_dividend_lab(&cfg, &s, 481, &|_, start| {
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
