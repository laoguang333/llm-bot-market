//! 北辰 — ride broad moves but buy relative weakness.
//! Work in log prices. Use tradable time for all filters so that breaks
//! neither age the signal nor introduce an artificial overnight move.
//! One live slice per stock; only fills draw down participation credit.

use bot_api::{
    Action, BookView, Money, Observation, OpenOrder, Price, Qty, Rules, Side, Start, Tick,
};
use std::collections::VecDeque;

const LOT: Qty = 40;
// Credit per reported external share, capped at one live slice.
// The public tape can omit trades in a busy market.
const PARTICIPATION: f64 = 0.46;

// The change over part of a session often persists across all names.
// Discount an older leg that may be running out of buyers or sellers.
#[derive(Default)]
struct Market {
    history: VecDeque<f64>,
}

impl Market {
    fn pulse(&mut self, open: Tick, elapsed: Tick, fast: f64, anchor: f64) -> f64 {
        let day = open as usize;
        let size = day + 1;
        // Carry the old mark through any skipped decisions. Count today's
        // new observation once, even when many personal ticks elapsed.
        let last = self.history.back().copied().unwrap_or(fast);
        let n = (elapsed.max(1) as usize).min(size);
        for _ in 0..n {
            if self.history.len() >= size {
                self.history.pop_front();
            }
            self.history.push_back(last);
        }
        *self.history.back_mut().unwrap() = fast;
        let at = |age: usize| self.history[(self.history.len() - 1).saturating_sub(age)];
        let short = fast - at(day / 2);
        let full = fast - at(day);
        let older = at(day) - anchor;
        0.75 * short + 0.50 * full - 0.05 * older
    }
}

#[derive(Clone, Copy, Default)]
struct Prices {
    now: f64,
    fast: f64,
    session: f64,
    anchor: f64,
}

impl Prices {
    fn new(price: Price) -> Self {
        let p = (price.max(1) as f64).ln();
        Self {
            now: p,
            fast: p,
            session: p,
            anchor: p,
        }
    }

    // dt and smoothing horizons are measured in open sessions.
    fn update(&mut self, price: Price, dt: f64) {
        self.now = (price.max(1) as f64).ln();
        self.fast += (self.now - self.fast) * dt / (0.022 + dt);
        self.session += (self.now - self.session) * dt / (0.22 + dt);
        self.anchor += (self.now - self.anchor) * dt / (16.0 + dt);
    }

    // Deviations are relative to the equally weighted log-price index.
    // The slow discount and intraday retreat favor buying. The shortest
    // impulse reduces that demand while the fall is still accelerating.
    fn forecast(&self, market: Self, pulse: f64) -> f64 {
        let rel = self.now - market.now;
        let value = (self.anchor - market.anchor - rel).clamp(-0.24, 0.24);
        let reversal = (self.session - market.session - rel).clamp(-0.08, 0.08);
        let impulse = (rel - (self.fast - market.fast)).clamp(-0.02, 0.02);
        0.65 * pulse + 0.33 * value + 0.18 * reversal + 0.60 * impulse
    }
}

struct Band {
    base: Qty,
    prices: Prices,
    credit: f64,
    bid_clip: f64,
}

impl Band {
    // Estimate how many shares we could actually sell within two bid levels.
    // A bid of our own can never be used as liquidity to exit.
    fn observe_bids(&mut self, book: &BookView, own: Option<&OpenOrder>, dt: f64) {
        let depth: Qty = book
            .bids
            .iter()
            .take(2)
            .map(|level| {
                let ours = own
                    .filter(|o| o.side == Side::Buy && o.price == level.price)
                    .map_or(0, |o| o.remaining);
                (level.qty - ours).max(0)
            })
            .sum();
        self.bid_clip += (depth.min(LOT) as f64 - self.bid_clip) * dt / (0.75 + dt);
    }

    fn capacity(&self, open: Tick, equity: Money, mark: Price) -> f64 {
        // Never plan to rely on more than two thirds of one session's
        // displayed bid capacity for the excess position of one name.
        let liquid = (2.0 / 3.0) * open as f64 * self.bid_clip;
        (0.42 * equity as f64 / mark as f64)
            .min(4.0 * self.base as f64)
            .min(liquid)
    }

    fn targets(&self, edge: f64, fee: f64, capacity: f64) -> (Qty, Qty) {
        // Leave inventory alone within the band. Demand a cushion for
        // the round trip and for trading away from the mark.
        let buffer = 0.004 + 2.0 * fee;
        let target = |value: f64| {
            let tilt = (value / 0.038).clamp(-1.0, 1.0);
            (self.base as f64 + tilt * capacity).max(0.0).round() as Qty
        };
        (target(edge - buffer), target(edge + buffer))
    }
}

pub(super) struct Desk {
    bands: Vec<Band>,
    rules: Rules,
    period: Tick,
    open: Tick,
    last: Tick,
    market: Market,
}

impl Desk {
    pub(super) fn new(start: &Start, period: Tick, closed: Tick) -> Self {
        let bands = start
            .shares
            .iter()
            .zip(&start.rules.stocks)
            .map(|(&base, s)| Band {
                base,
                prices: Prices::new(s.initial_price),
                credit: 0.0,
                bid_clip: LOT as f64 / 2.0,
            })
            .collect();
        Self {
            bands,
            rules: start.rules.clone(),
            period: period.max(1),
            open: period.saturating_sub(closed).max(1),
            last: 0,
            market: Market::default(),
        }
    }

    pub(super) fn decide(&mut self, o: &Observation) -> Vec<Action> {
        let phase = o.tick % self.period;
        if phase >= self.open {
            return Vec::new();
        }
        let now = (o.tick / self.period) * self.open + phase;
        let elapsed = now.saturating_sub(self.last);
        let dt = elapsed as f64 / self.open as f64;
        self.last = now;

        // Spend credit on actual fills and exclude them from public volume.
        // If the capped tape misses one of our own fills we err conservatively.
        for f in &o.fills {
            self.bands[f.stock].credit -= f.qty as f64 * (1.0 + PARTICIPATION);
        }
        let mut index = Prices::default();
        let mut cover = 0;
        let weight = 1.0 / self.bands.len().max(1) as f64;
        for (i, b) in self.bands.iter_mut().enumerate() {
            let mark = o.books[i].mark;
            b.prices.update(mark, dt);
            b.observe_bids(
                &o.books[i],
                o.open_orders.iter().find(|ord| ord.stock == i),
                dt,
            );
            let volume: Qty = o.trades[i].iter().map(|t| t.qty).sum();
            b.credit = (b.credit + PARTICIPATION * volume as f64).min(LOT as f64);
            index.now += weight * b.prices.now;
            index.fast += weight * b.prices.fast;
            index.session += weight * b.prices.session;
            index.anchor += weight * b.prices.anchor;
            cover += (b.base - o.account.shares[i]).max(0) * self.rules.buy_reserve_per_share(mark);
        }
        let pulse = self
            .market
            .pulse(self.open, elapsed, index.fast, index.anchor);
        // Let the short filters warm up once at startup.
        if now < self.open / 8 {
            return Vec::new();
        }

        // Keep replacement cash for sold opening shares. If several names
        // compete for the rest, the weakest signals start releasing stock.
        let equity = o.account.equity.max(1);
        let cash = (o.account.cash - o.account.reserved_buy).min(o.account.buying_power);
        let surplus = (cash - cover - equity / 40).max(0);
        let funding = (0.015 - 0.10 * surplus as f64 / equity as f64).max(0.0);
        let mut cancel = None;
        let mut best = None;
        let mut priority = 0.0;
        for (i, b) in self.bands.iter().enumerate() {
            let book = &o.books[i];
            let mark = book.mark.max(1);
            let fee = (self.rules.buy_reserve_per_share(mark) - mark) as f64 / mark as f64;
            let capacity = b.capacity(self.open, equity, mark);
            let edge = b.prices.forecast(index, pulse) - funding;
            let (buy, sell) = b.targets(edge, fee, capacity);
            let held = o.account.shares[i];
            let gap = held.clamp(buy, sell) - held;
            let side = if gap > 0 { Side::Buy } else { Side::Sell };
            if let Some(order) = o.open_orders.iter().find(|order| order.stock == i) {
                let age = o.tick.saturating_sub(order.placed_tick);
                if gap == 0 || order.side != side || age >= 7 {
                    cancel.get_or_insert(Action::Cancel {
                        order_id: order.order_id,
                    });
                }
                continue;
            }
            let size = gap.abs().min(b.credit as Qty).min(LOT);
            if size < 10
                || gap.abs() < (b.base / 50).max(10)
                || o.open_orders.len() >= self.rules.max_open_orders
            {
                continue;
            }
            let urgency = gap.abs() as f64 / capacity.max(1.0);
            let score = urgency * (0.5 + size as f64 / LOT as f64);
            if score <= priority {
                continue;
            }

            let limit = match side {
                Side::Sell => size.min(o.account.sellable[i]),
                Side::Buy if held < b.base => size.min(b.base - held),
                Side::Buy => size,
            };
            let budget = if held < b.base { cash } else { surplus };
            if let Some(action) = self.quote(i, book, side, limit, budget, urgency) {
                priority = score;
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
        let improve = if ask - bid > tick { tick } else { 0 };
        let (passive, touch, edge) = match side {
            Side::Buy => (bid + improve, ask, mark - ask),
            Side::Sell => (ask - improve, bid, bid - mark),
        };
        if edge < -((mark / 100).max(3 * tick)) {
            return None;
        }
        // Buy the offer or sell the bid only with a large target gap or a
        // favorable net price. Rest any remainder at that one visible level.
        let fee = self.rules.buy_reserve_per_share(touch) - touch;
        let cross = (urgency > 0.18 && edge >= -(mark / 250).max(2 * tick)) || edge >= fee;
        let price = if cross { touch } else { passive };
        let qty = match side {
            Side::Buy => limit.min(budget / self.rules.buy_reserve_per_share(price)),
            Side::Sell => limit,
        };
        (qty > 0).then(|| Action::limit(stock, side, price, qty))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn skipped_decisions_carry_forward_only_the_last_public_index() {
        let mut sparse = Market::default();
        let mut dense = Market::default();
        sparse.pulse(8, 1, 7.0, 7.0);
        for _ in 0..4 {
            dense.pulse(8, 1, 7.0, 7.0);
        }
        let jump = sparse.pulse(8, 4, 7.10, 7.0);
        assert!(jump > 0.0);
        assert_eq!(jump, dense.pulse(8, 1, 7.10, 7.0));
        assert_eq!(sparse.pulse(8, 8, 7.10, 7.10), 0.0);
        assert_eq!(sparse.history.len(), 9);
    }

    #[test]
    fn thinning_bids_limit_the_position_even_with_plenty_of_cash() {
        use bot_api::Level;

        let mut b = Band {
            base: 3_000,
            prices: Prices::new(1_200),
            credit: 0.0,
            bid_clip: 20.0,
        };
        let book = BookView {
            bids: vec![
                Level {
                    price: 1_200,
                    qty: 34,
                },
                Level {
                    price: 1_199,
                    qty: 10,
                },
                Level {
                    price: 1_198,
                    qty: 100,
                },
            ],
            ..BookView::default()
        };
        let own = OpenOrder {
            side: Side::Buy,
            price: 1_200,
            remaining: 30,
            ..OpenOrder::default()
        };
        assert_eq!(b.capacity(960, 100_000_000, 1_200), 12_000.0);
        b.observe_bids(&book, Some(&own), 0.75);
        assert_eq!(b.bid_clip, 17.0);
        assert_eq!(b.capacity(960, 100_000_000, 1_200), 10_880.0);
    }

    #[test]
    fn inventory_band_is_ordered_and_bounded_on_extreme_moves() {
        let b = Band {
            base: 3_000,
            prices: Prices::new(1_200),
            credit: 0.0,
            bid_clip: 40.0,
        };
        let room = b.capacity(960, 100_000_000, 1_200);
        for edge in [-1.0, -0.03, 0.0, 0.02, 1.0] {
            let (buy, sell) = b.targets(edge, 0.001, room);
            assert!(0 <= buy && buy <= sell && sell <= 15_000);
        }
        assert_eq!(b.targets(-1.0, 0.001, room), (0, 0));
        assert_eq!(b.targets(1.0, 0.001, room), (15_000, 15_000));
    }

    #[test]
    fn neutral_prices_keep_baseline_and_costs_widen_the_band() {
        let b = Band {
            base: 3_000,
            prices: Prices::new(1_200),
            credit: 0.0,
            bid_clip: 20.0,
        };
        let (buy, sell) = b.targets(0.0, 0.001, 6_000.0);
        let (bid_less, offer_less) = b.targets(0.0, 0.004, 6_000.0);
        assert!(buy < b.base && b.base < sell);
        assert!(bid_less < buy && offer_less > sell);
    }

    #[test]
    fn favors_relative_discounts_but_waits_during_a_sharp_fall() {
        let market = Prices::new(1_000);
        let mut b = market;
        b.now -= 0.10;
        b.session = b.now;
        b.fast = b.now;
        let quiet = b.forecast(market, 0.0);
        assert!(quiet > 0.0);
        b.fast += 0.02;
        assert!(b.forecast(market, 0.0) < quiet);
    }
}
