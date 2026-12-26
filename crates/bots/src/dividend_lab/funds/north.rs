//! 北辰 — trade the pullback around each stock's relative price trend.

use bot_api::{Action, BookView, Money, Observation, Qty, Rules, Side, Start, Tick};

const LOT: Qty = 40;
const PARTICIPATION: f64 = 0.16;

struct Band {
    base: Qty,
    // Log prices. The two extrema forget old moves during quiet trading.
    fast: f64,
    center: f64,
    slow: f64,
    high: f64,
    low: f64,
    prev_close: f64,
    move_size: f64,
    credit: f64,
}

impl Band {
    fn new(base: Qty, price: Money) -> Self {
        let p = (price.max(1) as f64).ln();
        Self {
            base,
            fast: p,
            center: p,
            slow: p,
            high: p,
            low: p,
            prev_close: p,
            move_size: 0.065,
            credit: 0.0,
        }
    }

    fn width(&self) -> f64 {
        (1.9 * self.move_size).clamp(0.09, 0.19)
    }

    fn observe(&mut self, mark: Money, dt: f64, new_day: bool) {
        if new_day {
            let change = (self.fast - self.prev_close).abs().min(0.30);
            self.move_size += (change - self.move_size) / 9.0;
            self.prev_close = self.fast;
        }
        let p = (mark.max(1) as f64).ln();
        self.fast += (p - self.fast) * dt / (0.025 + dt);
        self.center += (self.fast - self.center) * dt / (9.0 + dt);
        self.slow += (self.fast - self.slow) * dt / (36.0 + dt);

        // A rising price postpones profit taking. As soon as it retreats,
        // the distance from the high shrinks the delay. Mirror this on dips.
        let span = self.width();
        self.high = (self.high - dt * span).clamp(self.fast, self.fast + 0.32 * span);
        self.low = (self.low + dt * span).clamp(self.fast - 0.32 * span, self.fast);
    }

    fn dislocation(&self) -> f64 {
        (self.fast - self.center).clamp(-0.22, 0.22)
    }

    fn leadership(&self) -> f64 {
        (self.center - self.slow).clamp(-0.25, 0.25)
    }

    // The interval between buy_up_to and sell_down_to absorbs small
    // fluctuations. On a reversal it tightens on the profitable side.
    fn targets(&self, market: f64, drift: f64, fee: f64, capacity: f64) -> (Qty, Qty) {
        let tilt = (0.35 * (self.leadership() - drift)).clamp(-0.06, 0.06);
        let trend = (0.40 * drift).clamp(0.0, 0.025);
        let edge = self.center + 0.68 * market + tilt + trend - self.fast;
        let width = self.width();
        let buffer = 0.12 * width + 2.0 * fee;
        let push = 1.7 * ((self.fast - self.low) - (self.high - self.fast));
        let target = |value: f64| {
            let score = (value / width).clamp(-1.0, 1.0);
            let base = self.base as f64;
            let scale = if score < 0.0 {
                base
            } else {
                capacity.min(2.4 * base)
            };
            (base + scale * score).round() as Qty
        };
        let buy_up_to = target(edge - buffer - (-push).max(0.0));
        let sell_down_to = target(edge + buffer + push.max(0.0));
        (buy_up_to, sell_down_to)
    }
}

pub(super) struct Desk {
    bands: Vec<Band>,
    rules: Rules,
    period: Tick,
    open: Tick,
    last: Tick,
}

impl Desk {
    pub(super) fn new(start: &Start, period: Tick, closed: Tick) -> Self {
        let bands = start
            .shares
            .iter()
            .zip(&start.rules.stocks)
            .map(|(&base, s)| Band::new(base, s.initial_price))
            .collect();
        Self {
            bands,
            rules: start.rules.clone(),
            period: period.max(1),
            open: period.saturating_sub(closed).max(1),
            last: 0,
        }
    }

    pub(super) fn decide(&mut self, o: &Observation) -> Vec<Action> {
        let day = o.tick / self.period;
        let now = day * self.open + (o.tick % self.period).min(self.open);
        let dt = now.saturating_sub(self.last) as f64 / self.open as f64;
        let new_day = day > self.last / self.open;
        self.last = now;

        // Spend volume credit on fills, never on a submitted order. Discount
        // our own prints as well. A capped tape errs toward smaller slices.
        for f in &o.fills {
            self.bands[f.stock].credit -= f.qty as f64 * (1.0 + PARTICIPATION);
        }
        let (mut market, mut drift, mut cover) = (0.0, 0.0, 0);
        for (i, b) in self.bands.iter_mut().enumerate() {
            let mark = o.books[i].mark;
            b.observe(mark, dt, new_day);
            let volume: Qty = o.trades[i].iter().map(|trade| trade.qty).sum();
            b.credit = (b.credit + PARTICIPATION * volume as f64).min(LOT as f64);
            market += b.dislocation();
            drift += b.leadership();
            cover += (b.base - o.account.shares[i]).max(0) * self.rules.buy_reserve_per_share(mark);
        }
        if now < self.open / 6 || o.tick % self.period >= self.open {
            return Vec::new();
        }

        let count = self.bands.len().max(1) as f64;
        let cash = (o.account.cash - o.account.reserved_buy).min(o.account.buying_power);
        // Ring-fence the current replacement cost of sold baseline shares
        // before deploying any more cash into overweight stocks.
        let surplus = (cash - cover - o.account.equity / 40).max(0);
        let mut cancel = None;
        let mut best = None;
        let mut priority = 0.0;
        for (i, b) in self.bands.iter().enumerate() {
            let book = &o.books[i];
            let mark = book.mark.max(1);
            let fee = (self.rules.buy_reserve_per_share(mark) - mark) as f64 / mark as f64;
            let capacity = 1.2 * o.account.equity.max(0) as f64 / (count * mark as f64);
            let (buy, sell) = b.targets(market / count, drift / count, fee, capacity);
            let held = o.account.shares[i];
            let gap = held.clamp(buy, sell) - held;
            let side = if gap > 0 { Side::Buy } else { Side::Sell };
            if let Some(order) = o.open_orders.iter().find(|order| order.stock == i) {
                let age = o.tick.saturating_sub(order.placed_tick);
                if gap == 0 || order.side != side || age >= (self.open / 60).max(5) {
                    cancel.get_or_insert(Action::Cancel {
                        order_id: order.order_id,
                    });
                }
                continue;
            }
            let size = gap.abs().min(b.credit as Qty).min(LOT);
            let urgency = gap.abs() as f64 / b.base.max(1) as f64;
            if size < 8 || urgency <= priority || o.open_orders.len() >= self.rules.max_open_orders
            {
                continue;
            }
            let qty = if side == Side::Buy && held < b.base {
                size.min(b.base - held)
            } else {
                size
            };
            let budget = if held < b.base { cash } else { surplus };
            let limit = if side == Side::Sell {
                qty.min(o.account.sellable[i])
            } else {
                qty
            };
            if let Some(action) = self.quote(i, book, side, limit, budget, urgency) {
                priority = urgency;
                best = Some(action);
            }
        }
        cancel.into_iter().chain(best).collect()
    }

    fn quote(
        &self,
        stock: usize,
        book: &BookView,
        side: Side,
        limit: Qty,
        budget: Money,
        urgency: f64,
    ) -> Option<Action> {
        let bid = book.best_bid()?;
        let ask = book.best_ask()?;
        let tick = self.rules.tick_size;
        let mark = book.mark;
        if ask <= bid || bid <= 0 || ask - bid > (mark / 60).max(3 * tick) {
            return None;
        }
        // Cross at most one visible level, only for a substantial imbalance
        // and a favorable price. Otherwise improve or join the near touch.
        let improve = if ask - bid > tick { tick } else { 0 };
        let (passive, touch, edge) = match side {
            Side::Buy => (bid + improve, book.asks[0], mark - ask),
            Side::Sell => (ask - improve, book.bids[0], bid - mark),
        };
        if edge < -((mark / 100).max(3 * tick)) {
            return None;
        }
        let cross =
            urgency > 0.25 && edge >= self.rules.buy_reserve_per_share(touch.price) - touch.price;
        let price = if cross { touch.price } else { passive };
        let mut qty = if cross { limit.min(touch.qty) } else { limit };
        if side == Side::Buy {
            qty = qty.min(budget / self.rules.buy_reserve_per_share(price));
        }
        if qty <= 0 {
            None
        } else if cross {
            Some(Action::ioc(stock, side, price, qty))
        } else {
            Some(Action::limit(stock, side, price, qty))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn neutral_prices_keep_baseline_and_costs_widen_the_band() {
        let b = Band::new(3_000, 1_200);
        let (buy, sell) = b.targets(0.0, 0.0, 0.001, 6_000.0);
        let (bid_less, offer_less) = b.targets(0.0, 0.0, 0.004, 6_000.0);
        assert!(buy < b.base && b.base < sell);
        assert!(bid_less < buy && offer_less > sell);
    }

    #[test]
    fn pullback_reduces_the_position_even_before_the_price_returns_to_center() {
        let mut b = Band::new(3_000, 1_200);
        b.fast += 0.10;
        b.high = b.fast;
        b.low = b.fast - 0.04;
        let (_, rising) = b.targets(0.0, 0.0, 0.001, 6_000.0);
        b.fast -= 0.02;
        let (buy, trailing) = b.targets(0.0, 0.0, 0.001, 6_000.0);
        assert!(0 <= buy && buy <= trailing && trailing < rising);
    }
}
