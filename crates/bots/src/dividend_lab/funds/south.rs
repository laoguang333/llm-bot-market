//! 回澜. Follow broad moves while rotating from rich stocks into discounted
//! ones. Speed up when the market turns against the existing allocation.
use bot_api::{
    Action, BookView, Money, Observation, OpenOrder, Price, Qty, Rules, Side, Start, Tick,
};

const CLIP: Qty = 40;
const TAPE_SHARE: f64 = 0.34;

pub(super) struct Desk {
    lines: Vec<Line>,
    rules: Rules,
    open: f64,
}

struct Line {
    base: Qty,
    // Log marks and their moving averages, in open-session time.
    price: f64,
    fast: f64,
    swing: f64,
    medium: f64,
    value: f64,
    capacity: f64,
    filled: Qty,
}

impl Line {
    fn new(base: Qty, price: Price) -> Self {
        let p = (price.max(1) as f64).ln();
        Self {
            base,
            price: p,
            fast: p,
            swing: p,
            medium: p,
            value: p,
            capacity: 0.0,
            filled: 0,
        }
    }

    fn observe(&mut self, mark: Price, session: f64) {
        self.price = (mark.max(1) as f64).ln();
        let update = |x: &mut f64, days: f64| {
            *x += (self.price - *x) / (session * days).max(1.0);
        };
        update(&mut self.fast, 0.018);
        update(&mut self.swing, 0.27);
        update(&mut self.medium, 1.25);
        update(&mut self.value, 17.0);
    }

    // Subtract all our fills from the capped public volume. If the tape
    // missed a print, pay off the resulting deficit before trading again.
    fn allow(&mut self, volume: Qty, turn: f64) -> Qty {
        let outside = volume - self.filled;
        self.capacity = (self.capacity + outside as f64 * (TAPE_SHARE + 0.12 * turn)
            - self.filled as f64)
            .min(CLIP as f64);
        self.filled = 0;
        self.capacity.max(0.0) as Qty
    }

    fn discount(&self) -> f64 {
        self.value - self.fast
    }

    // The market signal averages these impulses across names. A recent
    // burst adds exposure, while an extension losing speed takes it off.
    fn impulse(&self) -> f64 {
        2.65 * (self.fast - self.swing)
            - 0.54 * (self.swing - self.medium)
            - 0.07 * (self.medium - self.value)
    }

    // Set separate buy and sell thresholds to preserve profitable holdings
    // during small oscillations. A pending shock also delays trading into it.
    fn gap(&self, market: f64, discount: f64, unit: f64, held: Qty, fee: f64) -> Qty {
        let relative = self.discount() - discount;
        let edge = relative + 2.65 * market;
        let width = 0.017 + 2.0 * fee;
        let shock = (self.price - self.fast).clamp(-0.04, 0.04);
        let target = |value: f64| ((0.24 + value / 0.17).clamp(0.0, 1.0) * unit).round() as Qty;
        let low = target(edge - width + 1.2 * shock.min(0.0));
        let high = target(edge + width + 1.2 * shock.max(0.0));
        held.clamp(low, high) - held
    }
}

// Overweights and underweights can cancel in the total share count.
// Restoring them costs separate trades. Reserve both limits until the
// exchange confirms any cancellation. A closing trade needs no extra
// deviation allowance.
struct Room {
    buy: Qty,
    increase: Qty,
}

impl Room {
    fn new(base: Qty, held: Qty, deviation: Qty, orders: &[OpenOrder]) -> Self {
        let mut buy = 3 * base - held;
        // At the standard fund size this is 37,500 shares, just under
        // eight shares per open tick during the exchange's exit period.
        let mut increase = 5 * base / 2 - deviation;
        for order in orders {
            increase -= order.remaining;
            if order.side == Side::Buy {
                buy -= order.remaining;
            }
        }
        Self {
            buy: buy.max(0),
            increase: increase.max(0),
        }
    }

    fn limit(&self, side: Side, position: Qty, sellable: Qty) -> Qty {
        match side {
            Side::Sell => sellable.min(position.max(0) + self.increase),
            Side::Buy if position < 0 => self.buy.min(-position),
            Side::Buy => self.buy.min(self.increase),
        }
    }
}

fn catch_up(market: f64, baseline: Money, equity: Money, gross: Money) -> f64 {
    let balanced = (1.5 * baseline as f64).min(0.62 * equity as f64).max(1.0);
    let excess = gross as f64 / balanced - 1.0;
    (-excess * market / 0.008).clamp(0.0, 1.0)
}

impl Desk {
    pub(super) fn new(start: &Start, period: Tick, closed: Tick) -> Self {
        let lines = start
            .shares
            .iter()
            .zip(&start.rules.stocks)
            .map(|(&base, info)| Line::new(base, info.initial_price))
            .collect();
        Self {
            lines,
            rules: start.rules.clone(),
            open: period.saturating_sub(closed).max(1) as f64,
        }
    }

    pub(super) fn decide(&mut self, o: &Observation) -> Vec<Action> {
        for f in &o.fills {
            self.lines[f.stock].filled += f.qty;
        }
        let mut market = 0.0;
        let mut discount = 0.0;
        let mut cover = 0;
        let mut basket = 0;
        let mut neutral = 0;
        let mut deviation = 0;
        let mut total = 0;
        for (i, line) in self.lines.iter_mut().enumerate() {
            let mark = o.books[i].mark;
            line.observe(mark, self.open);
            neutral += line.base * mark;
            total += o.account.shares[i];
            deviation += (o.account.shares[i] - line.base).abs();
            market += line.impulse();
            discount += line.discount();
            cover +=
                (line.base - o.account.shares[i]).max(0) * self.rules.buy_reserve_per_share(mark);
            basket += line.base;
        }
        let count = self.lines.len().max(1) as f64;
        let market = (market / count).clamp(-0.045, 0.045);
        let discount = discount / count;
        let equity = o.account.equity.max(0);
        let turn = catch_up(market, neutral, equity, o.account.gross);
        let free = (o.account.cash - o.account.reserved_buy)
            .min(o.account.buying_power)
            .max(0);
        // Keep a cash buffer for buying back the opening shares. The rest
        // of any shortfall is funded by sales of overweight positions.
        let reserve = (cover / 2).max(equity / 25);
        let room = Room::new(basket, total, deviation, &o.open_orders);
        let mut order = None;
        let mut cancel = None;
        let mut best = 0.0;
        for (i, line) in self.lines.iter_mut().enumerate() {
            let book = &o.books[i];
            let mark = book.mark.max(1);
            let fee = (self.rules.buy_reserve_per_share(mark) - mark) as f64 / mark as f64;
            let unit = (0.48 * equity as f64 / mark as f64).min(6.5 * line.base as f64);
            let held = o.account.shares[i];
            let gap = line.gap(market, discount, unit, held, fee);
            let side = if gap > 0 { Side::Buy } else { Side::Sell };
            let rush = if gap as f64 * market > 0.0 { turn } else { 0.0 };
            let volume = o.trades[i].iter().map(|x| x.qty).sum();
            let size = line.allow(volume, rush);
            if let Some(old) = o.open_orders.iter().find(|x| x.stock == i) {
                if gap == 0
                    || side != old.side
                    || o.tick.saturating_sub(old.placed_tick) >= 12 - (6.0 * rush) as Tick
                {
                    cancel.get_or_insert(Action::Cancel {
                        order_id: old.order_id,
                    });
                }
                continue;
            }
            let qty = gap.abs().min(size).min(CLIP);
            let urgency = gap.abs() as f64 / unit.max(1.0);
            let priority = urgency * (1.0 + 0.7 * rush);
            if qty < 18 + (12.0 * rush) as Qty
                || priority <= best
                || o.open_orders.len() >= self.rules.max_open_orders
            {
                continue;
            }
            let qty = qty.min(room.limit(side, held - line.base, o.account.sellable[i]));
            let cash = if held < line.base {
                free
            } else {
                (free - reserve).max(0)
            };
            if let Some(action) = Self::ticket(&self.rules, i, book, side, qty, cash, priority) {
                best = priority;
                order = Some(action);
            }
        }
        cancel.into_iter().chain(order).collect()
    }

    fn ticket(
        rules: &Rules,
        stock: usize,
        book: &BookView,
        side: Side,
        mut qty: Qty,
        cash: Money,
        urgency: f64,
    ) -> Option<Action> {
        let bid = book.bids.first()?;
        let ask = book.asks.first()?;
        let spread = ask.price - bid.price;
        let step = rules.tick_size;
        if spread < step || spread > (book.mark / 80).max(3 * step) {
            return None;
        }
        let improve = if spread > step { step } else { 0 };
        let (touch, maker, edge) = match side {
            Side::Buy => (ask, bid.price + improve, book.mark - ask.price),
            Side::Sell => (bid, ask.price - improve, bid.price - book.mark),
        };
        if edge < -(book.mark / 110).max(4 * step) {
            return None;
        }
        let fee = rules.buy_reserve_per_share(touch.price) - touch.price;
        let chase = ((urgency - 0.45) * 2.0).clamp(0.0, 1.0);
        let cross = edge >= 2 * fee
            || (urgency >= 0.16
                && edge >= -fee - (book.mark as f64 * 0.003 * chase) as Money
                && spread
                    <= ((book.mark as f64 * (0.0025 + 0.001 * chase)) as Money).max(2 * step));
        let price = if cross { touch.price } else { maker };
        if side == Side::Buy {
            qty = qty.min(cash / rules.buy_reserve_per_share(price));
        }
        // Seek one displayed level. The balance is a firm order at the same
        // price, with no sweep of deeper levels.
        (qty > 0).then_some(Action::limit(stock, side, price, qty))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_relative_part_of_a_discount_changes_the_stock_tilt() {
        let mut line = Line::new(3000, 1200);
        line.fast -= 0.10;
        line.price = line.fast;
        let common = line.discount();
        assert_eq!(line.gap(0.0, common, 14400.0, 3000, 0.001), 0);
        assert!(line.gap(0.0, 0.0, 14400.0, 3000, 0.001) > 0);
        assert!(line.gap(0.0, 0.20, 14400.0, 3000, 0.001) < 0);
    }

    #[test]
    fn a_fading_rally_and_an_ongoing_rally_have_different_signs() {
        let mut line = Line::new(3000, 1200);
        line.fast += 0.04;
        assert!(line.impulse() > 0.0);
        line.swing = line.fast;
        assert!(line.impulse() < 0.0);
    }

    #[test]
    fn own_fills_cannot_replenish_the_next_order() {
        let mut line = Line::new(3000, 1200);
        assert_eq!(line.allow(200, 0.0), CLIP);
        line.filled = 23;
        assert_eq!(line.allow(23, 1.0), CLIP - 23);
        // The tape may be shorter than the full set of receipts.
        line.filled = 17;
        assert_eq!(line.allow(3, 0.0), 0);
        assert_eq!(line.allow(10, 0.0), 0);
        assert_eq!(line.allow(200, 0.0), CLIP);
    }

    #[test]
    fn a_steep_drop_reduces_new_demand_without_requiring_a_sale() {
        let mut line = Line::new(3000, 1200);
        line.fast -= 0.09;
        line.price = line.fast;
        let before = line.gap(0.0, 0.0, 14400.0, 3000, 0.001);
        line.price -= 0.04;
        let after = line.gap(0.0, 0.0, 14400.0, 3000, 0.001);
        assert!(after > 0 && after < before);
        assert!(line.gap(0.0, 0.0, 14400.0, 3000, 0.005) < after);
    }

    #[test]
    fn acceleration_is_reserved_for_a_portfolio_leaning_the_wrong_way() {
        assert_eq!(catch_up(0.02, 100, 300, 200), 0.0);
        assert_eq!(catch_up(-0.02, 100, 300, 100), 0.0);
        assert!(catch_up(0.02, 100, 300, 100) > 0.0);
        assert!(catch_up(-0.02, 100, 300, 200) > 0.0);
    }

    #[test]
    fn pending_orders_consume_both_limits_but_reduction_is_still_possible() {
        let orders = [
            OpenOrder {
                side: Side::Buy,
                remaining: 10,
                ..OpenOrder::default()
            },
            OpenOrder {
                side: Side::Sell,
                remaining: 20,
                ..OpenOrder::default()
            },
        ];
        let room = Room::new(15000, 44000, 37470, &orders);
        assert_eq!((room.buy, room.increase), (990, 0));
        assert_eq!(room.limit(Side::Buy, 50, 1000), 0);
        assert_eq!(room.limit(Side::Buy, -50, 1000), 50);
        assert_eq!(room.limit(Side::Sell, -50, 1000), 0);
        assert_eq!(room.limit(Side::Sell, 50, 1000), 50);
        assert_eq!(room.limit(Side::Sell, 50, 20), 20);
    }
}
