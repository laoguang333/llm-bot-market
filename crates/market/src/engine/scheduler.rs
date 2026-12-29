//! Both dispatch paths call the same account step. A single worker visits
//! the exact heap order directly. Only concurrent runs allocate a priority
//! queue, progress histogram and condition variable.
use super::Shared;
use crate::dividend_lab::Passive;
use anyhow::{bail, Result};
use bot_api::Tick;
use parking_lot::{Condvar, Mutex};
use rand::{seq::SliceRandom, SeedableRng};
use rand_chacha::ChaCha8Rng;
use std::cmp::Reverse;
use std::collections::BinaryHeap;
use std::panic::{catch_unwind, AssertUnwindSafe};

/// With one worker the heap always selects (tick, account) in ascending
/// order. The lower median advances once more than half have finished.
pub(super) fn ordered_reference(tick: Tick, index: usize, accounts: usize) -> Tick {
    tick + Tick::from(index > accounts / 2)
}

/// Completed ticks only advance by one. The lower median therefore moves only
/// forward, at most `ticks` times across the entire run, rather than requiring
/// a tree search and two tree updates per account tick under the scheduler lock.
struct TickProgress {
    counts: Vec<usize>,
    rank: usize,
    reference: Tick,
    at_or_below: usize,
}

impl TickProgress {
    fn new(ticks: Tick, accounts: usize) -> Self {
        let mut counts = vec![0; ticks as usize + 1];
        counts[0] = accounts;
        Self {
            counts,
            rank: accounts.div_ceil(2),
            reference: 0,
            at_or_below: accounts,
        }
    }
    fn complete(&mut self, tick: Tick) {
        self.counts[tick as usize] -= 1;
        self.counts[tick as usize + 1] += 1;
        // Moving a value below the reference keeps it at or below; only a
        // value equal to the reference can cross this boundary in one step.
        if tick == self.reference {
            self.at_or_below -= 1;
        }
        while self.at_or_below < self.rank {
            self.reference += 1;
            self.at_or_below += self.counts[self.reference as usize];
        }
    }
}

struct Sched {
    idle: BinaryHeap<Reverse<(Tick, u32)>>,
    // A worker publishes its in-flight tick, or the end tick while idle.
    running: Vec<Tick>,
    progress: TickProgress,
    finished: usize,
    next_check: Tick,
    pausing: bool,
    error: Option<String>,
}

impl Sched {
    fn min_completed(&self, ticks: Tick) -> Tick {
        let a = self.idle.peek().map(|r| r.0 .0).unwrap_or(ticks);
        let b = self.running.iter().copied().min().unwrap_or(ticks);
        a.min(b)
    }
}

impl Shared<'_> {
    pub(super) fn run_steps(&self, threads: usize) -> Result<()> {
        if threads == 1 {
            return self.run_ordered();
        }
        let n = self.n_accounts();
        let interval = self.cfg.schedule.check_interval;
        let queue = Mutex::new(Sched {
            idle: (0..n as u32).map(|i| Reverse((0, i))).collect(),
            running: vec![self.cfg.ticks; threads],
            progress: TickProgress::new(self.cfg.ticks, n),
            finished: 0,
            next_check: if interval == 0 { Tick::MAX } else { interval },
            pausing: false,
            error: None,
        });
        let cv = Condvar::new();
        std::thread::scope(|s| {
            let (queue, cv) = (&queue, &cv);
            for slot in 0..threads {
                s.spawn(move || self.worker(slot, queue, cv));
            }
        });
        if let Some(e) = queue.into_inner().error {
            bail!(e);
        }
        Ok(())
    }

    fn run_ordered(&self) -> Result<()> {
        let n = self.n_accounts();
        let interval = self.cfg.schedule.check_interval;
        let mut buffers = self.turn_buffers();
        let mut passive = self.dividends.as_ref().map(|w| Passive::new(self, w));
        let mut order: Vec<_> = (0..n).collect();
        let mut shuffle = self
            .cfg
            .dividend_lab
            .as_ref()
            .and_then(|s| s.five.as_ref())
            .and_then(|f| f.league)
            .filter(|l| l.shuffle)
            .map(|l| ChaCha8Rng::seed_from_u64(l.order_seed));
        for tick in 0..self.cfg.ticks {
            if interval > 0 && tick > 0 && tick.is_multiple_of(interval) {
                self.audit()?;
            }
            let mut idx = 0;
            let result = catch_unwind(AssertUnwindSafe(|| {
                let inputs = self.prepare_tick(tick);
                if let (Some(ledger), Some((world, frame))) = (&mut passive, &inputs.dividends) {
                    ledger.observe(world, frame);
                }
                if let Some(rng) = &mut shuffle {
                    order.shuffle(rng);
                }
                for (position, &i) in order.iter().enumerate() {
                    idx = i;
                    self.step_account(
                        i,
                        &inputs,
                        ordered_reference(tick, position, n),
                        &mut buffers,
                        #[cfg(feature = "dividend-branch-audit")]
                        None,
                    );
                }
                if let Some(observer) = self.observer {
                    observer.ordered_tick(self, tick);
                }
            }));
            if result.is_err() {
                bail!("engine panic while stepping account {idx} at tick {tick}");
            }
        }
        if let (Some(world), Some(ledger)) = (&self.dividends, passive) {
            world.passive.get_or_init(|| ledger);
        }
        Ok(())
    }

    fn worker(&self, slot: usize, queue: &Mutex<Sched>, cv: &Condvar) {
        let ticks = self.cfg.ticks;
        let n = self.n_accounts();
        let skew = self.cfg.schedule.max_tick_skew.max(1);
        let mut buffers = self.turn_buffers();
        // Complete one job and claim the next under the same scheduler guard.
        // Dropping/reacquiring it between those operations doubles lock traffic.
        let mut s = queue.lock();
        loop {
            let (idx, tick, reference) = loop {
                if s.finished == n || s.error.is_some() {
                    cv.notify_all();
                    return;
                }
                let min = s.min_completed(ticks);
                if !s.pausing && min >= s.next_check {
                    s.pausing = true;
                }
                if s.pausing {
                    if s.running.iter().all(|&t| t == ticks) {
                        if let Err(e) = self.audit() {
                            s.error = Some(e.to_string());
                            continue;
                        }
                        s.next_check = s
                            .next_check
                            .saturating_add(self.cfg.schedule.check_interval.max(1));
                        s.pausing = false;
                        cv.notify_all();
                        continue;
                    }
                } else if let Some(&Reverse((t, i))) = s.idle.peek() {
                    if t - min < skew {
                        s.idle.pop();
                        s.running[slot] = t;
                        let reference = s.progress.reference;
                        break (i as usize, t, reference);
                    }
                }
                cv.wait(&mut s);
            };
            drop(s);
            let result = catch_unwind(AssertUnwindSafe(|| {
                self.step_account(
                    idx,
                    &self.prepare_tick(tick),
                    reference,
                    &mut buffers,
                    #[cfg(feature = "dividend-branch-audit")]
                    None,
                )
            }));
            s = queue.lock();
            if result.is_err() {
                s.error = Some(format!(
                    "engine panic while stepping account {idx} at tick {tick}"
                ));
            }
            s.running[slot] = ticks;
            s.progress.complete(tick);
            if tick + 1 < ticks {
                s.idle.push(Reverse((tick + 1, idx as u32)));
            } else {
                s.finished += 1;
            }
            cv.notify_all();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ordered_turns_match_the_heap_and_lower_median() {
        for n in [1, 2, 3, 20, 807] {
            let mut progress = TickProgress::new(10, n);
            let mut heap: BinaryHeap<_> = (0..n).map(|i| Reverse((0, i))).collect();
            for tick in 0..10 {
                for i in 0..n {
                    assert_eq!(heap.pop(), Some(Reverse((tick, i))));
                    assert_eq!(progress.reference, ordered_reference(tick, i, n));
                    progress.complete(tick);
                    heap.push(Reverse((tick + 1, i)));
                }
            }
        }
    }

    #[test]
    fn incremental_reference_matches_sorted_accounts_with_skew_and_early_finishes() {
        use rand::{Rng, SeedableRng};
        let mut rng = rand_chacha::ChaCha8Rng::seed_from_u64(37);
        for accounts in [1, 2, 3, 4, 52, 53] {
            let ticks = 91;
            let mut progress = TickProgress::new(ticks, accounts);
            let mut completed = vec![0; accounts];
            let mut active: Vec<_> = (0..accounts).collect();
            while !active.is_empty() {
                let pos = if rng.gen_bool(0.5) {
                    0
                } else {
                    rng.gen_range(0..active.len())
                };
                let account = active[pos];
                progress.complete(completed[account]);
                completed[account] += 1;
                if completed[account] == ticks {
                    active.swap_remove(pos);
                }
                let mut sorted = completed.clone();
                sorted.sort_unstable();
                assert_eq!(progress.reference, sorted[(accounts - 1) / 2]);
                assert_eq!(
                    progress.at_or_below,
                    completed
                        .iter()
                        .filter(|&&t| t <= progress.reference)
                        .count()
                );
            }
            assert_eq!(progress.reference, ticks);
            assert_eq!(progress.counts[ticks as usize], accounts);
        }
    }
}
