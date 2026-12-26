//! The initial endowment has no trade cost. Purchased shares form one
//! fee-inclusive pool per stock. Ring-fence at most one loss-making lot;
//! later buys cannot lower its cost or retroactively inherit its history.
use super::{profit, Assignment, Pressure, Proposal, Style};
use bot_api::{Fill, Observation, Price, Qty, Side, Start, Tick};
use rand::{Rng, SeedableRng};
use rand_chacha::ChaCha8Rng;
use std::sync::atomic::{AtomicUsize, Ordering::Relaxed};
use std::sync::{Arc, Mutex};
#[cfg(test)]
#[path = "cost_tests.rs"]
mod tests;

pub const RELEASE_TAG: u64 = 1 << 62;

/// For the selected stock only. One account has at most one protected pool
/// at once, identified by its personal start tick and account number.
#[derive(Clone, Copy, serde::Serialize)]
pub struct Episode {
    pub id: usize,
    pub since: Tick,
    pub tick: Tick,
    pub cost: Price,
    pub qty: Qty,
    pub event: &'static str,
}

/// Optional write-only event counters. Closing balances are reconstructed
/// after all workers finish, never queried by a trading policy.
#[derive(Clone, Default, serde::Serialize)]
pub struct LockChanges {
    pub entered: Qty,
    pub ended: Qty,
    pub qualified: Qty,
    pub unqualified: Qty,
    pub qualified_basis_delta: i128,
    pub recovered: Qty,
    pub recovered_age_qty: i128,
    pub interrupted: Qty,
    pub expired: Qty,
    pub deferred_sells: u64,
    pub deferred_buys: u64,
    pub rush_starts: u64,
    pub rush_decisions: u64,
    pub at_capacity: u64,
    pub stop_pullback: u64,
    pub stop_stale: u64,
    pub stop_risk: u64,
}

pub struct CostLog {
    changes: Vec<Vec<Mutex<LockChanges>>>,
    holders: AtomicUsize,
    chasers: AtomicUsize,
    fast: AtomicUsize,
    inspect: Option<(usize, Mutex<Vec<Episode>>)>,
}
impl CostLog {
    pub fn new(stocks: usize, ticks: Tick) -> Self {
        Self {
            holders: AtomicUsize::new(0),
            chasers: AtomicUsize::new(0),
            fast: AtomicUsize::new(0),
            inspect: None,
            changes: (0..stocks)
                .map(|_| (0..ticks.div_ceil(5)).map(|_| Mutex::default()).collect())
                .collect(),
        }
    }
    pub fn inspect(mut self, s: Option<usize>) -> Self {
        self.inspect = s.map(|stock| (stock, Mutex::default()));
        self
    }
    fn event(&self, id: usize, s: usize, tick: Tick, lock: Lock, event: &'static str) {
        if let Some((stock, events)) = &self.inspect {
            if s == *stock {
                events.lock().unwrap().push(Episode {
                    id,
                    since: lock.start,
                    tick,
                    cost: lock.cost,
                    qty: lock.qty,
                    event,
                });
            }
        }
    }
    pub fn finish_inspection(&self) -> Option<(usize, Vec<Episode>)> {
        self.inspect
            .as_ref()
            .map(|(s, events)| (*s, std::mem::take(&mut *events.lock().unwrap())))
    }
    pub(super) fn register(&self, holder: bool, chaser: bool, fast: bool) {
        self.holders.fetch_add(usize::from(holder), Relaxed);
        self.chasers.fetch_add(usize::from(chaser), Relaxed);
        self.fast.fetch_add(usize::from(fast), Relaxed);
    }
    pub fn counts(&self) -> (usize, usize, usize) {
        (
            self.holders.load(Relaxed),
            self.chasers.load(Relaxed),
            self.fast.load(Relaxed),
        )
    }

    pub(super) fn record(&self, s: usize, t: Tick, write: impl FnOnce(&mut LockChanges)) {
        write(&mut self.changes[s][(t / 5) as usize].lock().unwrap());
    }

    pub fn snapshot(&self) -> Vec<Vec<LockChanges>> {
        self.changes
            .iter()
            .map(|series| series.iter().map(|b| b.lock().unwrap().clone()).collect())
            .collect()
    }
}

#[derive(Default, Clone, Copy)]
struct Position {
    qty: Qty,
    average: i128,
    lock: Option<Lock>,
    rest_until: Tick,
}

#[derive(Clone, Copy)]
struct Lock {
    start: Tick,
    qty: Qty,
    average: i128,
    cost: Price,
    qualified: bool,
    eligible: bool,
    selling: bool,
    awaiting_ioc: bool,
}

impl Position {
    fn merge(&mut self, lock: Lock) {
        let total = self.average * i128::from(self.qty) + lock.average * i128::from(lock.qty);
        self.qty += lock.qty;
        let n = i128::from(self.qty);
        self.average = (total + n - 1) / n;
        self.lock = None;
    }
}

impl Lock {
    fn restrict(self, ordinary: Proposal, free: Qty, freeze: bool) -> Proposal {
        if freeze {
            return Proposal::Wait;
        }
        match ordinary {
            Proposal::Limit(Side::Sell, p, q) if free > 0 => {
                Proposal::Limit(Side::Sell, p, q.min(free))
            }
            Proposal::TakeProfit {
                bid,
                quantity,
                unit_cost,
            } if free > 0 => Proposal::TakeProfit {
                bid,
                quantity: quantity.min(free),
                unit_cost,
            },
            Proposal::Limit(Side::Sell, ..) | Proposal::TakeProfit { .. } => Proposal::Wait,
            p => p,
        }
    }
}

#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
pub(super) struct Holder {
    account: usize,
    settings: Pressure,
    lots: Vec<Position>,
    depth: i64,
    delay: Tick,
    patience: Tick,
    relief: i64,
    cooldown: Tick,
    fee: i64,
    minimum: i64,
    pub(super) log: Option<Arc<CostLog>>,
}

impl Holder {
    pub(super) fn new(
        start: &Start,
        a: Assignment,
        style: Style,
        settings: Pressure,
    ) -> Option<Box<Self>> {
        if settings.holders_pct == 0
            || !matches!(
                style,
                Style::Carry | Style::Rotation | Style::Discount | Style::Trend | Style::Fade
            )
        {
            return None;
        }
        let mut rng = ChaCha8Rng::seed_from_u64(
            a.seed
                ^ 0x72bf_32c0_c15e_4569
                ^ (start.account_index as u64).wrapping_mul(0x630c_f154_898b_f191),
        );
        if rng.gen_range(0u32..100) >= settings.holders_pct {
            return None;
        }
        Some(Box::new(Self {
            account: start.account_index,
            settings,
            lots: vec![Position::default(); start.shares.len()],
            depth: rng.gen_range(100..=250),
            delay: rng.gen_range(40..=100),
            patience: rng.gen_range(500..=1200),
            relief: rng.gen_range(0..=30),
            cooldown: rng.gen_range(60..=150),
            fee: start.rules.trade_fee_bps,
            minimum: start.rules.min_fee_per_share,
            log: None,
        }))
    }

    pub(super) fn retire(&mut self, tick: Tick) {
        let Some(log) = &self.log else { return };
        for (s, lot) in self.lots.iter_mut().enumerate() {
            if let Some(lock) = lot.lock.take().filter(|l| !l.selling) {
                if lock.qualified {
                    log.event(self.account, s, tick, lock, "risk");
                }
                log.record(s, tick, |b| {
                    b.remove(lock);
                    b.interrupted += lock.qty;
                });
            }
        }
    }

    pub(super) fn fill(&mut self, f: &Fill) {
        let lot = &mut self.lots[f.stock];
        if f.side == Side::Buy {
            lot.average = profit::bought(lot.average, lot.qty, f, f.qty);
            lot.qty += f.qty;
        } else {
            let mut sold = f.qty;
            // A previously resting sell can fill while another worker
            // processes the cancellation. Only the new IOC is aggressive.
            if let Some(lock) = lot.lock.as_mut().filter(|k| k.awaiting_ioc && !f.maker) {
                let filled = sold.min(lock.qty);
                sold -= filled;
                lock.qty -= filled;
                if lock.qty == 0 {
                    lot.lock = None;
                }
            }
            lot.qty = (lot.qty - sold).max(0);
            if lot.qty == 0 {
                lot.average = 0;
            }
        }
    }

    pub(super) fn decide(
        &mut self,
        o: &Observation,
        s: usize,
        defensive: bool,
        ordinary: Proposal,
    ) -> Proposal {
        let t = o.tick;
        let held = o.account.shares[s];
        let lot = &mut self.lots[s];
        let net = |p: Price| p - self.minimum.max((p * self.fee + 9999) / 10_000);
        let mark = net(o.books[s].mark);
        let Some(mut lock) = lot.lock else {
            let cost = profit::cents(lot.average);
            if defensive
                || t < lot.rest_until
                || lot.qty <= 0
                || lot.qty > held
                || i128::from(cost - mark) * 10_000 < i128::from(cost) * i128::from(self.depth)
            {
                return ordinary;
            }
            let k = Lock {
                start: t,
                qty: lot.qty,
                cost,
                average: lot.average,
                qualified: false,
                eligible: false,
                selling: false,
                awaiting_ioc: false,
            };
            lot.lock = Some(k);
            lot.qty = 0;
            lot.average = 0;
            if let Some(log) = &self.log {
                log.record(s, t, |b| b.entered += k.qty);
            }
            return self.protect(o, s, k, ordinary);
        };
        let age = t.saturating_sub(lock.start);
        let expired = age >= self.patience;
        let interrupted = defensive || lock.qty > held;
        if expired || interrupted {
            if !lock.selling {
                if let Some(log) = &self.log {
                    if lock.qualified {
                        log.event(
                            self.account,
                            s,
                            t,
                            lock,
                            if interrupted { "risk" } else { "expired" },
                        );
                    }
                    log.record(s, t, |b| {
                        b.remove(lock);
                        if interrupted {
                            b.interrupted += lock.qty;
                        } else {
                            b.expired += lock.qty;
                        }
                    });
                }
            }
            // Cancellation can race a passive fill on a different worker.
            // Never re-create more purchased shares than we still own.
            lot.merge(lock);
            lot.qty = lot.qty.min(held);
            lot.rest_until = t.saturating_add(self.cooldown);
            return ordinary;
        }

        // A quick dip with no second observation of a loss is not an
        // overhang. Gaps during a closed window contain no invented prices.
        if !lock.qualified {
            if mark >= lock.cost {
                if let Some(log) = &self.log {
                    log.record(s, t, |b| b.remove(lock));
                }
                lot.merge(lock);
                return ordinary;
            }
            if age >= self.delay {
                lock.qualified = true;
                lock.eligible = self
                    .settings
                    .existing_stock
                    .is_none_or(|stock| stock == s && t < self.settings.release_from);
                lot.lock = Some(lock);
                if let Some(log) = &self.log {
                    log.event(self.account, s, t, lock, "qualified");
                    log.record(s, t, |b| {
                        b.qualified += lock.qty;
                        b.qualified_basis_delta += i128::from(lock.qty) * i128::from(lock.cost);
                    });
                }
            }
            return self.protect(o, s, lock, ordinary);
        }

        let selling = self.settings.release && lock.eligible && t >= self.settings.release_from;
        let bps = self.relief
            + if selling {
                i64::from(self.settings.premium_bps)
            } else {
                0
            };
        let bid = profit::outside_bid(o, s).filter(|&p| {
            i128::from(net(p)) * 10_000 >= i128::from(lock.cost) * i128::from(10_000 + bps)
        });
        let Some(limit) = bid else {
            // An IOC never rests. Regular trades in the free part of the
            // position can resume without reducing this unsold tranche.
            lock.awaiting_ioc = false;
            lot.lock = Some(lock);
            return self.protect(o, s, lock, ordinary);
        };
        if !lock.selling {
            if let Some(log) = &self.log {
                log.event(self.account, s, t, lock, "recovered");
                log.record(s, t, |b| {
                    b.remove(lock);
                    b.recovered += lock.qty;
                    b.recovered_age_qty += i128::from(lock.qty) * i128::from(age);
                });
            }
            if !selling {
                lot.merge(lock);
                return ordinary;
            }
            lock.selling = true;
        }
        lock.awaiting_ioc = true;
        lot.lock = Some(lock);
        if let Some(log) = &self.log {
            log.event(self.account, s, t, lock, "offer");
        }
        Proposal::Cross {
            side: Side::Sell,
            limit,
            qty: lock.qty,
            tag: RELEASE_TAG | lock.cost as u64,
            rest: false,
        }
    }

    fn protect(&self, o: &Observation, s: usize, lock: Lock, ordinary: Proposal) -> Proposal {
        let free = o.account.shares[s] - lock.qty;
        if let Some(log) = &self.log {
            let freeze = self.settings.freeze;
            let sell = match ordinary {
                Proposal::Limit(Side::Sell, _, n) | Proposal::TakeProfit { quantity: n, .. } => {
                    freeze || n > free
                }
                _ => false,
            };
            let buy = freeze && matches!(ordinary, Proposal::Limit(Side::Buy, ..));
            if sell || buy {
                log.record(s, o.tick, |b| {
                    b.deferred_sells += u64::from(sell);
                    b.deferred_buys += u64::from(buy);
                });
            }
        }
        lock.restrict(ordinary, free, self.settings.freeze)
    }
}

impl LockChanges {
    fn remove(&mut self, lock: Lock) {
        self.ended += lock.qty;
        if lock.qualified {
            self.unqualified += lock.qty;
            self.qualified_basis_delta -= i128::from(lock.qty) * i128::from(lock.cost);
        }
    }
}
