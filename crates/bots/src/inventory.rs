//! Dealer strategies for cash-at-close matches. Both quote in small lots.
//! The active variant can also sell into visible bids and bid below its own
//! recent sale. All inputs are public book data, own fills and own inventory.
use crate::common::{affordable, round_tick};
use bot_api::*;

pub struct InventoryDealer {
    rules: Rules,
    initial: Vec<Qty>,
    last_sale: Vec<Option<(Tick, Price)>>,
    active: bool,
    every: Tick,
    discount: f64,
}

impl InventoryDealer {
    pub fn new(start: &Start, active: bool) -> Self {
        Self {
            rules: start.rules.clone(),
            initial: start.shares.clone(),
            last_sale: vec![None; start.shares.len()],
            active,
            every: start.param("every", 15.0).clamp(1.0, 1000.0) as Tick,
            discount: start.param("discount", 0.06).clamp(0.01, 0.4),
        }
    }
}

impl Bot for InventoryDealer {
    fn on_tick(&mut self, obs: &Observation) -> Vec<Action> {
        for fill in &obs.fills {
            if fill.side == Side::Sell {
                self.last_sale[fill.stock] = Some((fill.tick, fill.price));
            }
        }
        if !obs.tick.is_multiple_of(self.every) {
            return vec![];
        }
        let elapsed = obs.tick as f64 / obs.ticks_total as f64;
        let mut orders = vec![Action::CancelAll { stock: None }];
        let budget = obs.account.cash.max(0) / obs.books.len() as i64;
        for (s, book) in obs.books.iter().enumerate() {
            let initial = self.initial[s];
            let qty = obs.account.shares[s];
            let lot = (initial / 20).max(1);
            let behind = qty - ((1.0 - elapsed) * initial as f64) as Qty;
            // Increase the sale lot when behind the schedule. Real bids are still required.
            let offer_qty = qty.min(lot + behind.max(0) / 4);
            let closing = elapsed >= 0.9;
            let mut offer = round_tick(&self.rules, book.last as f64 * 1.015);
            if let Some(bid) = book.best_bid() {
                if closing || (self.active && behind >= lot && bid >= book.mark * 97 / 100) {
                    offer = bid;
                }
            }
            if offer_qty > 0 {
                orders.push(Action::limit(s, Side::Sell, offer, offer_qty));
            }
            if !self.active || closing {
                continue;
            }
            if let Some((tick, sale)) = self.last_sale[s] {
                if obs.tick.saturating_sub(tick) > obs.ticks_total / 8 {
                    continue;
                }
                let bid = round_tick(&self.rules, sale as f64 * (1.0 - self.discount));
                let buy = affordable(&self.rules, budget, bid).min(lot * 2);
                if buy > 0 && (offer_qty == 0 || bid < offer) {
                    orders.push(Action::limit(s, Side::Buy, bid, buy));
                }
            }
        }
        orders
    }
}

/// Unlevered retail control. Values the current private rate until the next
/// reset, the known distribution thereafter, and the frozen-rate tail.
pub struct IncomeHolder {
    rules: Rules,
    terms: HolderContract,
    cadence: Tick,
}

impl IncomeHolder {
    pub fn new(start: &Start) -> Option<Self> {
        Some(Self {
            rules: start.rules.clone(),
            terms: start.rules.holder_contract.clone()?,
            cadence: 17 + start.account_index as Tick % 13,
        })
    }

    fn hold_value(&self, tick: Tick, rate: Money) -> f64 {
        let left = self.rules.last_tick() - tick;
        let until_reset = self.terms.reset_ticks - tick % self.terms.reset_ticks - 1;
        let known = left.min(until_reset);
        let (low, high) = self.terms.rate_range;
        let mean = (low as f64 + high as f64) * 0.5;
        let tail_rate = if left == known { rate as f64 } else { mean };
        (f64::from(known) * rate as f64
            + f64::from(left - known) * mean
            + f64::from(self.rules.terminal_ticks) * tail_rate)
            / self.rules.dividend_scale as f64
    }
}

impl Bot for IncomeHolder {
    fn on_tick(&mut self, obs: &Observation) -> Vec<Action> {
        if !obs.tick.is_multiple_of(self.cadence) {
            return vec![];
        }
        let cash_per_stock = obs.account.cash.max(0) / obs.books.len() as i64;
        let mut orders = vec![Action::CancelAll { stock: None }];
        for (s, book) in obs.books.iter().enumerate() {
            let value = self.hold_value(obs.tick, book.dividend);
            let bid = round_tick(&self.rules, value * 0.95);
            let ask = round_tick(&self.rules, value * 1.08);
            let buy = affordable(&self.rules, cash_per_stock, bid);
            if value > self.rules.buy_reserve_per_share(bid) as f64 && buy > 0 {
                orders.push(Action::limit(s, Side::Buy, bid, buy));
            }
            if ask > bid && obs.account.shares[s] > 0 {
                orders.push(Action::limit(s, Side::Sell, ask, obs.account.shares[s]));
            }
        }
        orders
    }
}
