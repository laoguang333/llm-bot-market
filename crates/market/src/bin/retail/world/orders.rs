//! A quote is an order behind existing traders. No direct edits to fills or last price.
use super::*;
use network::Inside;
const LEVELS: usize = 3;
pub(super) const EXTRA: usize = 4 + 2 * LEVELS;

#[derive(Default, Debug, Clone, Copy, PartialEq)]
pub(super) struct Intent {
    quote: [(i64, i64); 2], // best price and desired signed displayed quantity
    pub active: i64,
    cap: i64,
    actor: usize,
}

impl Intent {
    pub fn new(
        top: Inside,
        raw: [i32; 5],
        actor: usize,
        share: f32,
        improve: Option<usize>,
        round: f32,
    ) -> Self {
        let [q, b0, b1, a0, a1] = raw.map(i64::from);
        // Estimate the residual background before seeing any experimental whale order.
        let scaled = |q: i64| ((q as f32 * share).round() as i64).max(0);
        let mut prices = [top.bid, top.ask];
        let mut sizes = [0; 2];
        if let Some(improve) = improve {
            prices[improve] += if improve == 0 { 1 } else { -1 };
        }
        for (j, (before, available, shown)) in
            [(b0, b1, top.bq), (a0, a1, top.aq)].into_iter().enumerate()
        {
            // Blend the sampled quantity change with its typical queue size. This
            // leaves room for existing orders to absorb a historical depletion.
            let residual = if available < 0 || prices[j] != [top.bid, top.ask][j] {
                0
            } else {
                (shown - scaled(before)) / 5
            };
            sizes[j] = (scaled(available.abs()) + residual).max(0);
        }
        // Stochastic rounding retains small trades at fractional participation.
        let v = q.abs() as f32 * share;
        let active = q.signum() * (v.floor() as i64 + i64::from(round < v.fract()));
        Self {
            quote: [(prices[0], sizes[0]), (prices[1], -sizes[1])],
            active,
            cap: if q > 0 { prices[1] } else { prices[0] },
            actor,
        }
    }
    pub fn apply(&self, w: &mut World, depth: i64) {
        let first = w.population + 1;
        for id in first + 4..first + EXTRA {
            let old = std::mem::take(&mut w.a[id].order);
            if old != 0 {
                w.book.cancel(old);
            }
        }
        for (j, &(price, volume)) in self.quote.iter().enumerate() {
            let sign = if j == 0 { 1 } else { -1 };
            for level in 0..LEVELS {
                let px = price - sign * level as i64;
                let lots = if level == 0 { volume } else { sign * depth };
                if lots == 0 || px <= 0 {
                    continue;
                }
                // In a frozen replay the same post-only order can be rejected.
                let other = if j == 0 { Sell } else { Buy };
                if w.book.best(other).is_some_and(|p| sign * (px - p) >= 0) {
                    continue;
                }
                let seat = first + 4 + j * LEVELS + level;
                w.submit(seat, lots, px, true, Reason::Normal);
            }
        }
        if self.active != 0 {
            w.submit(
                first + self.actor,
                self.active,
                self.cap,
                false,
                Reason::Normal,
            );
        }
    }
    pub fn seed(w: &mut World, depth: i64) {
        Self {
            quote: [(START, depth), (START + 1, -depth)],
            ..Self::default()
        }
        .apply(w, depth);
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn queue_priority_no_phantom_fills() {
        let mut w = World::new(1);
        w.a.resize(w.population + 1 + EXTRA, Account::default());
        w.bar = Bar::new(START);
        w.submit(1, -3, START + 1, true, Reason::Normal);
        let order = Intent {
            quote: [(START, 10), (START + 1, -5)],
            active: 20,
            cap: START + 1,
            actor: 1,
        };
        order.apply(&mut w, 10);
        assert_eq!(w.a[1].pos, -3);
        assert_eq!(w.a[w.population + 2].pos, 8);
        assert_eq!(w.book.tape[0].maker, 1);
        assert_eq!(w.book.last, START + 1);
        assert_eq!(w.book.best(Sell), Some(START + 2));
        assert_eq!(w.bar.v, 8);
        w.audit();
    }
}
