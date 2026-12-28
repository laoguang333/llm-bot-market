//! Compact per-role net flows. Fills refer to the orders present before
//! this decision, even if it is the decision installing a new operator.
//! Receipt tick is the taker's personal tick, including delayed maker mail.
use super::evidence::BAR;
use crate::account::Account;
use bot_api::{Fill, Observation, Side, Tick};
use parking_lot::Mutex;
use std::sync::atomic::{AtomicU8, Ordering};

pub struct RoleFlows {
    names: &'static [&'static str],
    prior: Vec<AtomicU8>,
    data: [Mutex<Vec<i64>>; 5],
}

impl RoleFlows {
    pub fn new(n: usize, ticks: Tick, names: &'static [&'static str]) -> Self {
        Self {
            names,
            prior: (0..n).map(|_| AtomicU8::new(u8::MAX)).collect(),
            data: std::array::from_fn(|_| {
                Mutex::new(vec![0; names.len() * ticks.div_ceil(BAR) as usize])
            }),
        }
    }

    fn record(&self, a: &Account, fills: &[Fill]) {
        if fills.is_empty() {
            return;
        }
        let i = self.prior[a.idx].load(Ordering::Relaxed);
        if i == u8::MAX {
            return; // research and fund seats have separate flows on the tape
        }
        for f in fills {
            let qty = if f.side == Side::Buy { f.qty } else { -f.qty };
            let offset = (f.tick / BAR) as usize * self.names.len();
            self.data[f.stock].lock()[offset + i as usize] += qty;
        }
    }

    pub fn observe(&self, a: &Account, o: &Observation, submitted: bool) {
        self.record(a, &o.fills);
        // A new operator cannot inherit any live orders. Remember the issuer
        // on order submission only, not on passive or idle steps.
        if submitted {
            if let Some(p) = a.bot.as_ref().and_then(|b| b.dividend_policy()) {
                let prior = &self.prior[a.idx];
                if self.names.get(prior.load(Ordering::Relaxed) as usize) == Some(&p.style) {
                    return;
                }
                let id = self.names.iter().position(|&v| v == p.style).unwrap();
                prior.store(id as u8, Ordering::Relaxed);
            }
        }
    }

    pub fn finish(&self, a: &Account) {
        self.record(a, &a.inbox.fills);
    }

    pub(super) fn width(&self) -> usize {
        self.names.len()
    }

    /// Preserve the eight original reporting families while retaining
    /// separate net flows for every active strategy in net_roles.
    pub(super) fn slots(&self, net: &[i64]) -> [i64; 8] {
        let mut slots = std::array::from_fn(|i| net[i]);
        for (&role, &qty) in self.names[8..].iter().zip(&net[8..]) {
            let family = match role {
                "maker" => 6,
                "turtle" | "sma" => 4,
                "bollinger" | "pairs" => 5,
                _ => unreachable!("unknown strategy family"),
            };
            slots[family] += qty;
        }
        slots
    }

    pub(super) fn bars(&self, s: usize) -> parking_lot::MutexGuard<'_, Vec<i64>> {
        self.data[s].lock()
    }
}
