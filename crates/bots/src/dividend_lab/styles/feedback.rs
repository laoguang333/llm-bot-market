//! Optional adverse-selection estimate for the five-stock quoting desks.
//! A fill is measured only on a later real decision. Nobody sees another
//! account's executions, a forward quote, or a reconstructed missed tick.
use bot_api::{Fill, Observation, Price, Side, Tick};

const DELAY: Tick = 8;
const STALE: Tick = 40;

#[derive(Clone, Copy, Default)]
struct SideHistory {
    // Fee-adjusted cents per share, smoothed by filled shares.
    edge: f64,
    last: Tick,
}
impl SideHistory {
    fn observe(&mut self, now: Tick, f: &Fill, mid: f64) {
        let qty = f.qty as f64;
        let move_after = mid - f.price as f64;
        let gross = if f.side == Side::Buy {
            move_after
        } else {
            -move_after
        };
        let net = (gross - f.fee as f64 / qty).clamp(-8., 8.);
        let old = self.at(now);
        self.edge = old + (net - old) * qty / (96. + qty);
        self.last = now;
    }
    fn at(self, now: Tick) -> f64 {
        let elapsed = now.saturating_sub(self.last);
        self.edge * (1. - f64::from(elapsed) / 1800.).max(0.)
    }
    fn retreat(self, now: Tick) -> Price {
        ((-self.at(now) - 0.15) * 1.5).round().clamp(0., 3.) as Price
    }
}

pub(super) struct Feedback {
    pending: Vec<Fill>,
    history: Vec<[SideHistory; 2]>,
}

impl Feedback {
    pub(super) fn new(stocks: usize) -> Self {
        Self {
            pending: Vec::new(),
            history: vec![Default::default(); stocks],
        }
    }

    pub(super) fn fills(&mut self, fills: &[Fill]) {
        self.pending
            .extend(fills.iter().filter(|f| f.maker).copied());
    }

    pub(super) fn update(&mut self, o: &Observation) {
        self.pending.retain(|f| {
            let age = o.tick.saturating_sub(f.tick);
            if age < DELAY {
                return true;
            }
            if age <= STALE {
                let b = &o.books[f.stock];
                if let (Some(bid), Some(ask)) = (b.best_bid(), b.best_ask()) {
                    self.history[f.stock][usize::from(f.side == Side::Sell)].observe(
                        o.tick,
                        f,
                        (bid + ask) as f64 / 2.,
                    );
                }
            }
            false
        });
    }

    pub(super) fn retreat(&self, stock: usize, side: Side, tick: Tick) -> Price {
        self.history[stock][usize::from(side == Side::Sell)].retreat(tick)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::news_test_support::observation;
    fn fill(side: Side) -> Fill {
        Fill {
            order_id: 3,
            stock: 0,
            side,
            price: 1000,
            qty: 8,
            fee: 8,
            maker: true,
            tick: 5,
        }
    }
    #[test]
    fn only_observed_outcomes_change_the_matching_side_and_stock() {
        let mut state = Feedback::new(2);
        let mut o = observation(12, true);
        o.books[0].bids[0].price = 979;
        o.books[0].asks[0].price = 981;
        state.fills(&[fill(Side::Buy); 48]);
        state.update(&o);
        assert_eq!(state.retreat(0, Side::Buy, 12), 0);
        o.tick = 13;
        state.update(&o);
        assert_eq!(state.retreat(0, Side::Buy, 13), 3);
        assert_eq!(state.retreat(0, Side::Sell, 13), 0);
        assert_eq!(state.retreat(1, Side::Buy, 13), 0);
        assert_eq!(state.retreat(0, Side::Buy, 1813), 0);
        assert!(state.pending.is_empty());
    }
    #[test]
    fn fees_count_but_marketable_and_stale_fills_do_not() {
        let mut h = SideHistory::default();
        for _ in 0..60 {
            h.observe(13, &fill(Side::Sell), 1000.);
        }
        assert_eq!(h.retreat(13), 1);
        let mut state = Feedback::new(2);
        state.fills(&[Fill {
            maker: false,
            ..fill(Side::Sell)
        }]);
        assert!(state.pending.is_empty());
        state.fills(&[fill(Side::Buy); 48]);
        state.update(&observation(46, true));
        assert!(state.pending.is_empty());
        assert_eq!(state.retreat(0, Side::Buy, 46), 0);
    }
}
