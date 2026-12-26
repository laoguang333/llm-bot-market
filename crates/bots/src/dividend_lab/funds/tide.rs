//! Tide — a common market trend and a slower cross-sectional rotation.
//! All samples are the last public marks seen by this desk, in trading time.
use bot_api::{Action, Observation, Qty, Rules, Side, Start, Tick};
use std::collections::VecDeque;

const WIDTH: usize = 5;
const SAMPLES: usize = 4; // per open session
type Basket = [f64; WIDTH];

pub(super) struct Desk {
    period: Tick,
    open: Tick,
    next_sample: Tick,
    history: VecDeque<Basket>,
    base: [Qty; WIDTH],
    target: [Qty; WIDTH],
    reserve: i64,
    rules: Rules,
    cursor: usize,
}

fn mean(x: Basket) -> f64 {
    x.iter().sum::<f64>() / WIDTH as f64
}

// Work in log returns so a high nominal price alone cannot set the index.
// Follow the common move, and tilt towards a cheap stock only to the extent
// that the latest relative move isn't still accelerating away from its peers.
fn allocation(history: &VecDeque<Basket>) -> Basket {
    let n = history.len();
    if n <= SAMPLES {
        return [0.; WIDTH];
    }
    let now = history[n - 1];
    let last = history[n - 1 - SAMPLES];
    let recent: Basket = std::array::from_fn(|i| now[i] - last[i]);
    let market = mean(recent);
    let mut spread = [0.; WIDTH];
    // Exclude the latest two sessions from the relative reference.
    let length = n.saturating_sub(2 * SAMPLES);
    if length >= SAMPLES {
        for old in history.iter().take(length) {
            let common = mean(now) - mean(*old);
            for i in 0..WIDTH {
                spread[i] += (now[i] - old[i] - common) / length as f64;
            }
        }
    }
    std::array::from_fn(|i| {
        let beta = 0.58 * (market / 0.018).tanh();
        let turn = (recent[i] - market).clamp(-0.09, 0.09);
        let rotation = 0.78 * ((1.8 * turn - spread[i]) / 0.16).tanh();
        (beta + rotation).clamp(-0.9, 1.0)
    })
}

impl Desk {
    pub(super) fn new(start: &Start, period: Tick, closed: Tick) -> Self {
        let base = start.shares.as_slice().try_into().expect("five shares");
        Self {
            period,
            open: period - closed,
            next_sample: 0,
            history: VecDeque::new(),
            base,
            target: base,
            reserve: start.cash / 6,
            rules: start.rules.clone(),
            cursor: 0,
        }
    }

    pub(super) fn decide(&mut self, o: &Observation) -> Vec<Action> {
        let phase = o.tick % self.period;
        let sample = o.tick / self.period * SAMPLES as Tick + phase * SAMPLES as Tick / self.open;
        if sample >= self.next_sample {
            self.next_sample = sample + 1;
            if self.history.len() == 16 * SAMPLES + 1 {
                self.history.pop_front();
            }
            self.history.push_back(std::array::from_fn(|s| {
                (o.books[s].mark.max(1) as f64).ln()
            }));
            let weights = allocation(&self.history);
            // Gradual rebalance; no compounding a winning bet into a corner.
            for (s, weight) in weights.iter().enumerate() {
                let delta = (weight * self.base[s] as f64).round() as Qty;
                self.target[s] = self.base[s] + delta;
            }
        }
        // Slice across names, take small pieces of displayed liquidity only.
        for _ in 0..WIDTH {
            let s = self.cursor;
            self.cursor = (s + 1) % WIDTH;
            let gap = self.target[s] - o.account.shares[s];
            if gap.abs() <= (self.base[s] / 25).max(1) {
                continue;
            }
            let b = &o.books[s];
            let (Some(bid), Some(ask)) = (b.bids.first(), b.asks.first()) else {
                continue;
            };
            if (ask.price - bid.price) * 100 > b.mark {
                continue;
            }
            let (side, level, room) = if gap > 0 {
                let free = o.account.cash - o.account.reserved_buy - self.reserve;
                (
                    Side::Buy,
                    ask,
                    free / self.rules.buy_reserve_per_share(ask.price),
                )
            } else {
                (Side::Sell, bid, o.account.sellable[s])
            };
            let slice = (gap.abs() / 50 + 2).min(22);
            let qty = slice.min(gap.abs()).min(room).min((level.qty / 2).max(1));
            if qty > 0 {
                return vec![Action::ioc(s, side, level.price, qty)];
            }
        }
        Vec::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn common_trend_and_relative_deviation_can_disagree() {
        let mut h = VecDeque::from([[0.; WIDTH]; 16]);
        assert_eq!(allocation(&h), [0.; WIDTH]);
        h.push_back([0.04; WIDTH]);
        assert!(allocation(&h).iter().all(|w| *w > 0.4));
        h.extend([[0.45, 0., 0., 0., 0.]; 5]);
        let weights = allocation(&h);
        assert!(weights[0] < 0. && weights[1..].iter().all(|w| *w > 0.));
    }
}
