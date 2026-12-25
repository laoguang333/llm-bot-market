//! Paired control and informed research seats. Both use the same technical
//! pullback and the same actual IOC receipts. Only the informed seat has a
//! current dividend surprise, and neither earns dividends.
use super::*;

pub fn research_seat(start: &Start, timing: Settings, seats: &Arc<Recorder>) -> Box<dyn Bot> {
    let clock = Clock::new(start, timing, true, Arc::clone(seats));
    let mut trader = Trader::new(start, Some(clock));
    trader.overlay = vec![Position::default(); start.shares.len()];
    Box::new(trader)
}

#[derive(Default, Clone, Copy)]
pub(super) struct Position {
    net: Qty,
    basis: f64,
    opened: Tick,
    ready: Tick,
    exiting: bool,
}

impl Position {
    pub(super) fn receive(&mut self, f: &bot_api::Fill) {
        let change = if f.side == Side::Buy { f.qty } else { -f.qty };
        if self.net == 0 {
            self.opened = f.tick;
        }
        // An underweight is a sale of inventory, never a short position.
        if self.net == 0 || self.net.signum() == change.signum() {
            self.basis = (self.basis * self.net as f64 + (change * f.price + f.fee) as f64)
                / (self.net + change) as f64;
        }
        self.net += change;
        if self.net == 0 {
            *self = Self {
                ready: f.tick.saturating_add(48),
                ..Default::default()
            };
        }
    }
}

impl Trader {
    pub(super) fn research_target(&mut self, o: &Observation, s: usize, surprise: f64) -> Qty {
        let b = &o.books[s];
        let held = o.account.shares[s];
        let base = self.initial[s];
        let state = &mut self.overlay[s];
        let fee = |price: Price| self.min_fee.max((price * self.fee + 9999) / 10_000);
        let fair =
            self.slow[s] + (surprise * 2400.).clamp(-0.02 * self.slow[s], 0.02 * self.slow[s]);
        if held != base {
            let long = held > base;
            let touch = if long { b.best_bid() } else { b.best_ask() };
            let sign = if long { 1. } else { -1. };
            // Unfilled or partially filled exits remain active on the next
            // decision. Do not assume a fill at the observed price.
            state.exiting |= o.tick.saturating_sub(state.opened) >= 240;
            if let Some(price) = touch {
                let gain = sign * (price as f64 - state.basis) - fee(price) as f64;
                state.exiting |= gain <= -0.018 * state.basis
                    || (gain > 0. && sign * (price as f64 - fair) >= 0.);
            }
            return if state.exiting { base } else { held };
        }
        if o.tick < state.ready || base <= 0 {
            return held;
        }
        let (Some(bid), Some(ask)) = (b.best_bid(), b.best_ask()) else {
            return held;
        };
        // Wait for a turn in the observed tape and enough room to pay
        // both fees. Size one deviation at most, even on a partial fill.
        let cost = (ask - bid + fee(bid) + fee(ask)) as f64;
        let threshold = (0.006 * self.slow[s]).max(cost * 1.5);
        let amount = (base / 10).max(1).min(o.account.equity.max(0) / 60 / ask);
        if fair - ask as f64 > threshold && b.last as f64 >= self.fast[s] {
            base + amount
        } else if bid as f64 - fair > threshold && b.last as f64 <= self.fast[s] {
            base - amount
        } else {
            held
        }
    }
}
