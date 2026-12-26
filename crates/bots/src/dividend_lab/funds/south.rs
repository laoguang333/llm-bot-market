//! 回澜 — accumulate on a recovery from a multi-session discount. Use the
//! mirror image to lighten the opening inventory when a rally rolls over.

use bot_api::{Action, BookView, Money, Observation, Price, Qty, Side, Start, Tick};

pub(super) struct Desk {
    names: Vec<Line>,
    session: f64,
    costs: Costs,
}

struct Line {
    base: Qty,
    fast: f64,
    day: f64,
    slow: f64,
    movement: f64,
    next: Tick,
}

impl Line {
    fn new(base: Qty, price: Price) -> Self {
        Self {
            base,
            fast: price as f64,
            day: price as f64,
            slow: price as f64,
            movement: 0.025,
            next: 0,
        }
    }

    // Each call represents an open tick. The exchange's mark is a rolling
    // trade VWAP, so our own resting quotes can't move any of the averages.
    fn observe(&mut self, price: Price, session: f64) {
        let p = price as f64;
        self.fast += (p - self.fast) / (0.15 * session).max(1.0);
        self.day += (p - self.day) / session;
        self.slow += (p - self.slow) / (5.0 * session);
        let change = (self.fast / self.day - 1.0).abs();
        self.movement += (change - self.movement) / (3.0 * session);
    }

    fn target(&self, mark: Price, position: Qty, unit: f64) -> f64 {
        let turn = self.fast / self.day - 1.0;
        let stretch = self.day / self.slow - 1.0;
        let scale = 0.026 + self.movement;
        let desired = ((turn - 0.45 * stretch) / scale).clamp(-0.82, 1.20) * unit;

        // A sharp move against a proposed entry can be a second leg. Still
        // allow purchases to cover a deficit, and sales to reduce an excess.
        let shock = mark as f64 / self.fast - 1.0;
        let threshold = 0.012 + 0.45 * self.movement;
        if shock < -threshold {
            desired.min(position.max(0) as f64)
        } else if shock > threshold {
            desired.max(position.min(0) as f64)
        } else {
            desired
        }
    }
}

struct Costs {
    step: Price,
    bps: Money,
    minimum: Money,
}

impl Costs {
    // The exchange can split a ticket into one-share executions.
    fn fee(&self, p: Price) -> Money {
        self.minimum.max((p * self.bps + 9_999) / 10_000)
    }

    fn buy_capacity(&self, price: Price, position: Qty, available: Money, spare: Money) -> Qty {
        let cost = price + self.fee(price);
        (available / cost).min((-position).max(0) + spare.max(0) / cost)
    }

    fn quote(&self, book: &BookView, side: Side, pressure: f64) -> Option<(Price, bool)> {
        let bid = book.best_bid()?;
        let ask = book.best_ask()?;
        let step = self.step;
        let mark = book.mark;
        let fees = self.fee(mark) + self.fee(ask.max(mark));
        // Work near the touch. A small remaining gap requires a discount
        // after both fees. Only a large gap justifies paying up for immediacy.
        let edge = mark as f64 * ((pressure - 0.13) * 0.022).clamp(-0.003, 0.008);
        let allowance = edge.floor() as Price - fees;
        let (price, take) = match side {
            Side::Buy => {
                let limit = (mark + allowance).div_euclid(step) * step;
                if ask <= limit {
                    (ask, true)
                } else {
                    ((bid + step).min(ask - step).min(limit), false)
                }
            }
            Side::Sell => {
                let limit = (mark - allowance + step - 1).div_euclid(step) * step;
                if bid >= limit {
                    (bid, true)
                } else {
                    ((ask - step).max(bid + step).max(limit), false)
                }
            }
        };
        // Skip very distant orders on a dislocated or thin book.
        let away = match side {
            Side::Buy => bid - price,
            Side::Sell => price - ask,
        };
        (price > 0 && away <= (mark / 200).max(step)).then_some((price, take))
    }
}

impl Desk {
    pub(super) fn new(start: &Start, period: Tick, closed: Tick) -> Self {
        let rules = &start.rules;
        Self {
            names: start
                .shares
                .iter()
                .zip(&rules.stocks)
                .map(|(&q, stock)| Line::new(q, stock.initial_price))
                .collect(),
            session: period.saturating_sub(closed).max(1) as f64,
            costs: Costs {
                step: rules.tick_size,
                bps: rules.trade_fee_bps,
                minimum: rules.min_fee_per_share,
            },
        }
    }

    pub(super) fn decide(&mut self, o: &Observation) -> Vec<Action> {
        let account = &o.account;
        let available = (account.cash - account.reserved_buy)
            .min(account.buying_power)
            .max(0);
        let mut spare = available;
        let mut capital = account.cash;
        for (i, line) in self.names.iter_mut().enumerate() {
            let mark = o.books[i].mark;
            line.observe(mark, self.session);
            let position = account.shares[i] - line.base;
            capital += position * mark;
            // Ring-fence proceeds needed to replace missing benchmark shares.
            if position < 0 {
                spare += position * (mark + mark / 10 + self.costs.fee(mark));
            }
        }

        let mut actions = Vec::new();
        if let Some(old) = o.open_orders.iter().find(|order| {
            o.tick.saturating_sub(order.placed_tick) >= 10
                || (order.price - o.books[order.stock].mark).abs() > order.price / 50
        }) {
            actions.push(Action::Cancel {
                order_id: old.order_id,
            });
        }

        let mut best = None;
        let mut priority = 0.0;
        let budget = capital.max(0) as f64 / self.names.len().max(1) as f64;
        for (i, line) in self.names.iter().enumerate() {
            // At most one live ticket per stock. Reuse released cash or
            // shares only after cancellation is reflected in the account.
            if o.tick < line.next || o.open_orders.iter().any(|order| order.stock == i) {
                continue;
            }
            let book = &o.books[i];
            let position = account.shares[i] - line.base;
            let unit = (1.4 * budget / book.mark as f64).min(line.base as f64);
            let gap = line.target(book.mark, position, unit) - position as f64;
            let pressure = gap.abs() / unit.max(1.0);
            if pressure < 0.09 || pressure <= priority {
                continue;
            }
            let side = if gap > 0.0 { Side::Buy } else { Side::Sell };
            let Some((price, take)) = self.costs.quote(book, side, pressure) else {
                continue;
            };
            let capacity = match side {
                Side::Sell => account.sellable[i],
                Side::Buy => self.costs.buy_capacity(price, position, available, spare),
            };
            let clip = (unit * (0.005 + 0.013 * pressure)).clamp(6.0, 40.0) as Qty;
            let qty = clip.min(capacity).min(gap.abs() as Qty);
            if qty > 0 {
                priority = pressure;
                best = Some((i, side, price, qty, take));
            }
        }
        if let Some((i, side, price, qty, take)) = best {
            self.names[i].next = o.tick.saturating_add(7);
            actions.push(if take {
                Action::ioc(i, side, price, qty)
            } else {
                Action::limit(i, side, price, qty)
            });
        }
        actions
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use bot_api::Level;

    const COSTS: Costs = Costs {
        step: 1,
        bps: 2,
        minimum: 1,
    };

    #[test]
    fn entry_waits_during_a_second_drop() {
        let mut line = Line::new(100, 1000);
        line.day = 900.0;
        line.fast = 950.0;
        assert!(line.target(950, 0, 100.0) > 0.0);
        assert_eq!(line.target(870, 0, 100.0), 0.0);
        assert_eq!(line.target(870, 12, 100.0), 12.0);
        assert_eq!(line.target(870, -12, 100.0), 0.0);
    }

    #[test]
    fn small_gap_requires_both_fees_and_a_discount() {
        let book = BookView {
            mark: 1200,
            bids: vec![Level {
                price: 1199,
                qty: 8,
            }],
            asks: vec![Level {
                price: 1201,
                qty: 8,
            }],
            ..BookView::default()
        };
        assert_eq!(COSTS.quote(&book, Side::Buy, 0.1), Some((1197, false)));
        assert_eq!(COSTS.quote(&book, Side::Sell, 0.1), Some((1203, false)));
        assert_eq!(COSTS.quote(&book, Side::Buy, 0.7), Some((1201, true)));
    }

    #[test]
    fn reserved_cover_money_cannot_open_new_exposure() {
        assert_eq!(COSTS.buy_capacity(1200, 0, 6000, 0), 0);
        assert_eq!(COSTS.buy_capacity(1200, -3, 6000, 0), 3);
        assert_eq!(COSTS.buy_capacity(1200, -10, 6000, 0), 4);
        assert_eq!(COSTS.buy_capacity(5001, 0, 10005, 10005), 1);
    }
}
