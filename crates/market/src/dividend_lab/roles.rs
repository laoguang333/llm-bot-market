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
    slots: Vec<usize>,
    prior: Vec<AtomicU8>,
    data: [Mutex<Vec<i64>>; 5],
}

impl RoleFlows {
    pub fn new(n: usize, ticks: Tick, names: &'static [&'static str]) -> Self {
        let slots = names
            .iter()
            .enumerate()
            .map(|(i, &role)| match role {
                // Contests keep public flow aggregated in slot 4. Each entrant
                // still has an independent net_A* series and account identity.
                name if name.starts_with('A') => 4,
                "maker" => 6,
                "turtle" | "sma" => 4,
                "bollinger" | "pairs" => 5,
                _ => i,
            })
            .collect();
        Self {
            names,
            slots,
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
        let mut slots = [0; 8];
        for (&slot, &qty) in self.slots.iter().zip(net) {
            slots[slot] += qty;
        }
        slots
    }

    pub(super) fn bars(&self, s: usize) -> parking_lot::MutexGuard<'_, Vec<i64>> {
        self.data[s].lock()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn contest_flows_keep_all_original_reporting_slots() {
        let old = RoleFlows::new(
            0,
            1,
            &[
                "carry",
                "rotation",
                "discount",
                "shield",
                "trend",
                "fade",
                "spread",
                "flow",
                "maker",
                "turtle",
                "sma",
                "bollinger",
                "pairs",
            ],
        );
        assert_eq!(
            old.slots(&[1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13]),
            [1, 2, 3, 4, 26, 31, 16, 8]
        );
        let only = RoleFlows::new(0, 1, &["carry", "rotation", "discount"]);
        assert_eq!(only.slots(&[1, 2, 3]), [1, 2, 3, 0, 0, 0, 0, 0]);
        let mixed = RoleFlows::new(0, 1, &["carry", "rotation", "discount", "A1", "A2"]);
        assert_eq!(mixed.slots(&[1, 2, 3, -2, -4]), [1, 2, 3, 0, -6, 0, 0, 0]);
    }
}
