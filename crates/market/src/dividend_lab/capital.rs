//! Cash flows always have a treasury counterpart. In-kind endowments have
//! an independent share ledger and never generate trade receipts.
use crate::account::Account;
use bot_api::{DividendStatement, Money};
use serde::{Deserialize, Serialize};
use std::sync::atomic::{AtomicI64, Ordering};

#[derive(Clone, Copy, Debug, Default, Deserialize, Serialize)]
#[serde(deny_unknown_fields, default)]
pub struct Capital {
    pub entry_cents: Money,
    pub withdraw_pct: u32,
    pub refund_pct: u32,
}

#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
pub(super) struct Funding {
    pub(super) owner: Option<Box<super::investors::Investor>>,
    pub(super) mandate: Option<Box<super::reinvestment::Mandate>>,
    rules: Capital,
    pub(super) generation: u32,
    deposited: Money,
    withdrawn: Money,
    peak: Money,
    rebates: Money,
    pub(super) by_stock: [Money; 5],
}

fn proportion(cents: Money, pct: u32) -> Money {
    (i128::from(cents) * i128::from(pct) / 100) as Money
}

impl Funding {
    pub(super) fn new(rules: Capital) -> Self {
        Self {
            mandate: None,
            owner: None,
            rules,
            generation: 0,
            deposited: 0,
            withdrawn: 0,
            peak: 0,
            rebates: 0,
            by_stock: [0; 5],
        }
    }
    pub(super) fn admit(
        &mut self,
        generation: u32,
        tick: bot_api::Tick,
        cash: Money,
        shares: &mut [bot_api::Qty],
        marks: &[AtomicI64],
    ) -> Money {
        if generation != self.generation + 1 {
            return 0;
        }
        self.generation = generation;
        let cash_in = self.owner.as_mut().map_or(self.rules.entry_cents, |o| {
            o.start(generation, tick, cash, shares, marks)
        });
        self.deposited += cash_in;
        cash_in
    }
    fn rebate(&mut self, fees: Money) -> Money {
        if self.rules.refund_pct == 0 {
            return 0;
        }
        // Apply to the cumulative gross fee, including fractional-cent carry.
        let due = proportion(fees, self.rules.refund_pct) - self.rebates;
        self.rebates += due;
        due
    }
    fn withdraw(&mut self, income: Money, free: Money) -> Money {
        if self.rules.withdraw_pct == 0 {
            return 0;
        }
        self.peak = self.peak.max(income);
        let due =
            (proportion(self.peak, self.rules.withdraw_pct) - self.withdrawn).min(free.max(0));
        self.withdrawn += due;
        due
    }
}

pub(crate) fn issued(a: &Account) -> Option<&[bot_api::Qty; 5]> {
    Some(
        &a.private
            .as_ref()?
            .funding
            .as_ref()?
            .owner
            .as_ref()?
            .ledger
            .issued,
    )
}

/// Per-account evidence only. Applies to the entire mandate, including vacancy.
pub fn statement(a: &Account) -> Option<DividendStatement> {
    let f = a.private.as_ref()?.funding.as_ref()?;
    let s = &a.stats;
    Some(DividendStatement {
        redemption: f
            .mandate
            .as_ref()
            .filter(|m| m.subscribed > 0)
            .map(|m| m.notice),
        deposited: f.deposited
            + f.owner.as_ref().map_or(0, |x| x.ledger.additions)
            + f.mandate.as_ref().map_or(0, |m| m.subscribed),
        withdrawn: f.withdrawn
            + f.owner.as_ref().map_or(0, |x| x.ledger.payouts)
            + f.mandate.as_ref().map_or(0, |m| m.returned),
        rebates: f.rebates,
        paid: s.dividends + s.combo_dividends,
        combo: s.combo_dividends,
        fees: s.trade_fees,
        notional: s.volume_notional,
        trades: s.trades,
        bad_debt: s.bad_debt,
    })
}

fn transfer(cash: &mut Money, treasury: &AtomicI64, amount: Money) {
    if amount != 0 {
        *cash += amount;
        treasury.fetch_sub(amount, Ordering::Relaxed);
    }
}

pub(super) fn settle(
    a: &mut Account,
    treasury: &AtomicI64,
    tick: bot_api::Tick,
    plan: Option<&super::reinvestment::Plan>,
) {
    let f = a.private.as_mut().unwrap().funding.as_mut().unwrap();
    let refund = f.rebate(a.stats.trade_fees);
    let out = f.withdraw(
        a.stats.dividends + a.stats.combo_dividends,
        a.cash + refund - a.reserved_buy,
    );
    let mut net = refund - out;
    if let Some(m) = &mut f.mandate {
        if tick == m.next {
            let free = a.cash + net - a.reserved_buy;
            let client = plan.unwrap().settle(m, a.idx, tick, f.withdrawn, free);
            net += client;
        }
    }
    transfer(&mut a.cash, treasury, net);
}

pub(crate) fn final_refund(a: &mut Account, treasury: &AtomicI64) {
    if let Some(f) = a.private.as_mut().and_then(|w| w.funding.as_mut()) {
        transfer(&mut a.cash, treasury, f.rebate(a.stats.trade_fees));
    }
}

/// Called only after an actual decision has passed lag, rest and vacancy checks.
/// A subscription changes buying power *before* the entrant sees the account.
pub(super) fn before_decision(
    a: &mut Account,
    treasury: &AtomicI64,
    tick: bot_api::Tick,
    marks: &[AtomicI64],
) {
    let amount = super::investors::before_action(a, tick, marks);
    transfer(&mut a.cash, treasury, amount);
    let own = statement(a).unwrap();
    a.bot.as_mut().unwrap().on_dividend_statement(own);
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn cumulative_fractions_withdraw_once_without_spending_reservations() {
        let mut f = Funding::new(Capital {
            entry_cents: 2500,
            withdraw_pct: 50,
            refund_pct: 50,
        });
        assert_eq!(f.admit(0, 0, 0, &mut [], &[]), 0);
        assert_eq!(f.admit(1, 0, 0, &mut [], &[]), 2500);
        assert_eq!(f.admit(1, 0, 0, &mut [], &[]), 0);
        assert_eq!(f.admit(2, 0, 0, &mut [], &[]), 2500);
        assert_eq!(f.deposited, 5000);
        assert_eq!(f.withdraw(-100, 50), 0);
        assert_eq!(f.withdraw(101, -5), 0);
        assert_eq!(f.withdraw(90, 10), 10);
        assert_eq!(f.withdraw(100, 500), 40);
        assert_eq!(f.withdraw(101, 500), 0);
        assert_eq!(f.withdraw(102, 500), 1);
        assert_eq!(f.rebate(1), 0);
        assert_eq!(f.rebate(3), 1);
        assert_eq!(f.rebate(4), 1);
        assert_eq!(f.rebate(4), 0);
        let mut cash = 100;
        let treasury = AtomicI64::new(0);
        transfer(&mut cash, &treasury, f.deposited + f.rebates - f.withdrawn);
        assert_eq!(cash + treasury.load(Ordering::Relaxed), 100);
    }
}
