//! Optional adverse-selection estimate for the five-stock quoting desks.
//! A fill is measured only on a later real decision. Nobody sees another
//! account's executions, a forward quote, or a reconstructed missed tick.
use bot_api::{Fill, Observation, Price, Side, Tick};

const DELAY: Tick = 8;
const STALE: Tick = 40;
const LONG_DELAY: Tick = 32;
const LONG_STALE: Tick = 80;

#[derive(Clone, Copy, Default)]
struct SideHistory {
    // Fee-adjusted result per share, smoothed by filled shares. A profile
    // uses one fixed unit throughout its tenure (cents or basis points).
    edge: f64,
    last: Tick,
}
impl SideHistory {
    fn observe(&mut self, now: Tick, f: &Fill, mid: f64, horizon: bool) {
        let qty = f.qty as f64;
        let move_after = mid - f.price as f64;
        let gross = if f.side == Side::Buy {
            move_after
        } else {
            -move_after
        };
        let result = gross - f.fee as f64 / qty;
        let net = if horizon {
            (10_000. * result / f.price as f64).clamp(-200., 200.)
        } else {
            result.clamp(-8., 8.)
        };
        let old = self.at(now);
        self.edge = old + (net - old) * qty / (96. + qty);
        self.last = now;
    }
    fn at(self, now: Tick) -> f64 {
        let elapsed = now.saturating_sub(self.last);
        self.edge * (1. - f64::from(elapsed) / 1800.).max(0.)
    }
    fn retreat(self, now: Tick, mid: f64, horizon: bool) -> Price {
        if horizon {
            // Allow a two-basis-point dead zone. Limit the extra distance
            // to half a percent; mid is today's quote, never a future mark.
            let bps = (-self.at(now) - 2.).clamp(0., 50.);
            return (mid * bps / 10_000.).round() as Price;
        }
        ((-self.at(now) - 0.15) * 1.5).round().clamp(0., 3.) as Price
    }
}

#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
pub(super) struct Feedback {
    horizon: bool,
    pending: Vec<Fill>,
    history: Vec<[SideHistory; 2]>,
}

impl Feedback {
    pub(super) fn new(stocks: usize, horizon: bool) -> Self {
        Self {
            horizon,
            pending: Vec::new(),
            history: vec![Default::default(); stocks],
        }
    }

    pub(super) fn fills(&mut self, fills: &[Fill]) {
        self.pending
            .extend(fills.iter().filter(|f| f.maker).copied());
    }

    pub(super) fn update(&mut self, o: &Observation) {
        let (delay, stale) = if self.horizon {
            (LONG_DELAY, LONG_STALE)
        } else {
            (DELAY, STALE)
        };
        self.pending.retain(|f| {
            let age = o.tick.saturating_sub(f.tick);
            if age < delay {
                return true;
            }
            if age <= stale {
                let b = &o.books[f.stock];
                if let (Some(bid), Some(ask)) = (b.best_bid(), b.best_ask()) {
                    self.history[f.stock][usize::from(f.side == Side::Sell)].observe(
                        o.tick,
                        f,
                        (bid + ask) as f64 / 2.,
                        self.horizon,
                    );
                }
            }
            false
        });
    }

    pub(super) fn retreat(&self, stock: usize, side: Side, tick: Tick, mid: f64) -> Price {
        self.history[stock][usize::from(side == Side::Sell)].retreat(tick, mid, self.horizon)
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
        let mut state = Feedback::new(2, false);
        let mut o = observation(12, true);
        o.books[0].bids[0].price = 979;
        o.books[0].asks[0].price = 981;
        state.fills(&[fill(Side::Buy); 48]);
        state.update(&o);
        assert_eq!(state.retreat(0, Side::Buy, 12, 1000.), 0);
        o.tick = 13;
        state.update(&o);
        assert_eq!(state.retreat(0, Side::Buy, 13, 1000.), 3);
        assert_eq!(state.retreat(0, Side::Sell, 13, 1000.), 0);
        assert_eq!(state.retreat(1, Side::Buy, 13, 1000.), 0);
        assert_eq!(state.retreat(0, Side::Buy, 1813, 1000.), 0);
        assert!(state.pending.is_empty());
    }
    #[test]
    fn horizon_uses_real_later_observations_and_quotes_in_proportion_to_price() {
        let mut state = Feedback::new(2, true);
        let mut o = observation(36, true);
        o.books[0].bids[0].price = 979;
        o.books[0].asks[0].price = 981;
        state.fills(&[fill(Side::Buy); 48]);
        state.update(&o);
        assert_eq!(state.retreat(0, Side::Buy, 36, 1000.), 0);
        o.tick = 37;
        state.update(&o);
        assert!(state.pending.is_empty());
        assert_eq!(state.retreat(0, Side::Buy, 37, 1000.), 5);
        assert_eq!(state.retreat(0, Side::Buy, 37, 10_000.), 50);
        assert_eq!(state.retreat(0, Side::Sell, 37, 10_000.), 0);
        assert_eq!(state.retreat(1, Side::Buy, 37, 10_000.), 0);
        assert_eq!(state.retreat(0, Side::Buy, 1837, 10_000.), 0);
        let mut late = Feedback::new(2, true);
        late.fills(&[fill(Side::Buy); 48]);
        o.tick = 86;
        late.update(&o);
        assert!(late.pending.is_empty());
        assert_eq!(late.retreat(0, Side::Buy, 86, 10_000.), 0);
    }

    #[test]
    fn fees_count_but_marketable_and_stale_fills_do_not() {
        let mut h = SideHistory::default();
        for _ in 0..60 {
            h.observe(13, &fill(Side::Sell), 1000., false);
        }
        assert_eq!(h.retreat(13, 1000., false), 1);
        let mut state = Feedback::new(2, false);
        state.fills(&[Fill {
            maker: false,
            ..fill(Side::Sell)
        }]);
        assert!(state.pending.is_empty());
        state.fills(&[fill(Side::Buy); 48]);
        state.update(&observation(46, true));
        assert!(state.pending.is_empty());
        assert_eq!(state.retreat(0, Side::Buy, 46, 1000.), 0);
    }
}
