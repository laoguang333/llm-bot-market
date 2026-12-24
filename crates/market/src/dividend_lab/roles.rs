//! Compact per-role net flows. Fills refer to the orders present before
//! this decision, even if it is the decision installing a new operator.
//! Receipt tick is the taker's personal tick, including delayed maker mail.
use super::evidence::BAR;
use crate::account::Account;
use bot_api::{Fill, Observation, Side, Tick};
use parking_lot::Mutex;
use std::sync::atomic::{AtomicU8, Ordering};

pub struct RoleFlows {
    names: [&'static str; 9],
    prior: Vec<AtomicU8>,
    data: [Mutex<Vec<[i64; 9]>>; 5],
}

impl RoleFlows {
    pub fn new(n: usize, ticks: Tick, names: [&'static str; 9]) -> Self {
        Self {
            names,
            prior: (0..n).map(|_| AtomicU8::new(u8::MAX)).collect(),
            data: std::array::from_fn(|_| Mutex::new(vec![[0; 9]; ticks.div_ceil(BAR) as usize])),
        }
    }

    fn record(&self, a: &Account, fills: &[Fill]) {
        if fills.is_empty() {
            return;
        }
        let i = self.prior[a.idx].load(Ordering::Relaxed);
        if i == u8::MAX {
            return; // oracle and chart seats
        }
        for f in fills {
            let qty = if f.side == Side::Buy { f.qty } else { -f.qty };
            self.data[f.stock].lock()[(f.tick / BAR) as usize][i as usize] += qty;
        }
    }

    pub fn observe(&self, a: &Account, o: &Observation, submitted: bool) {
        self.record(a, &o.fills);
        // A new operator cannot inherit any live orders. Remember the issuer
        // on order submission only, not on passive or idle steps.
        if submitted {
            if let Some(p) = a.bot.as_ref().and_then(|b| b.dividend_policy()) {
                let id = self.names.iter().position(|&v| v == p.style).unwrap();
                self.prior[a.idx].store(id as u8, Ordering::Relaxed);
            }
        }
    }

    pub fn finish(&self, a: &Account) {
        self.record(a, &a.inbox.fills);
    }

    pub(super) fn bars(&self, s: usize) -> parking_lot::MutexGuard<'_, Vec<[i64; 9]>> {
        self.data[s].lock()
    }
}
