//! A15 estimates the slope of the public mark by least squares. The
//! fitted rise must pay for crossing the spread and both fees. Keep
//! some stock for sale into empty offer queues as the position gains.
use bot_api::{Action, Bot, Observation, Price, Qty, Rules, Side, Start, Tick};

struct Regression {
    rules: Rules,
    positions: Vec<Position>,
    interval: Tick,
    allocation: Price,
    discount: Price,
}

struct Position {
    marks: [Price; 9],
    next_sample: Tick,
    held: Qty,
    target: Qty,
    basis: Price,
    buy_limit: Price,
    last_offer: Price,
    next_bid: Tick,
}

pub(super) fn build(start: &Start) -> Box<dyn Bot> {
    let id = start.account_index;
    Box::new(Regression {
        rules: start.rules.clone(),
        positions: start
            .shares
            .iter()
            .zip(&start.rules.stocks)
            .map(|(&held, stock)| Position {
                marks: [stock.initial_price; 9],
                next_sample: 0,
                held,
                target: held,
                basis: stock.initial_price,
                buy_limit: 0,
                last_offer: 0,
                next_bid: 0,
            })
            .collect(),
        interval: 5 + (id * 3 % 5) as Tick,
        allocation: 32 + (id * 7 % 11) as Price,
        discount: 110 + (id * 17 % 101) as Price,
    })
}

impl Position {
    fn fill(&mut self, held: Qty) {
        if held > self.held {
            // Purchases reserve the worst-case fee inclusive price.
            self.basis =
                (self.held * self.basis + (held - self.held) * self.buy_limit + held - 1) / held;
        } else {
            // A profit-taking sale permanently retires these shares.
            self.target = (self.target - (self.held - held)).max(0);
            if held == 0 {
                self.basis = 0;
                self.last_offer = 0;
            }
        }
        self.held = held;
    }

    fn sample(&mut self, now: Tick, interval: Tick, mark: Price) -> Option<Price> {
        if now < self.next_sample {
            return None;
        }
        let gap = now - self.next_sample >= interval;
        self.next_sample = now.saturating_add(interval);
        if gap {
            // The gap has unknown shape. Compare its endpoints directly
            // and start a new fit rather than extending the previous line.
            let previous = self.marks[8];
            self.marks.fill(mark);
            return Some(60 * (mark - previous));
        }
        self.marks.rotate_left(1);
        self.marks[8] = mark;
        // The centred sample indices are -4..4, sum of squares 60.
        // Return 60 times the fitted change across all eight intervals.
        let mut cross = 0;
        for k in 1..=4 {
            cross += k as Price * (self.marks[4 + k] - self.marks[4 - k]);
        }
        Some(8 * cross)
    }
}

impl Bot for Regression {
    fn on_tick(&mut self, o: &Observation) -> Vec<Action> {
        let mut cash = o.account.cash.min(o.account.buying_power).max(0);
        let mut actions = Vec::new();
        for (i, (s, book)) in self.positions.iter_mut().zip(&o.books).enumerate() {
            let held = o.account.shares[i];
            if s.held != held {
                // Do not estimate a trend from our own immediate impact.
                s.fill(held);
                continue;
            }
            let bid = book.bids.first();
            let ask = book.asks.first();
            let live = o.open_orders.iter().find(|p| p.stock == i);
            let fee = self.rules.fill_fee(book.mark, 1);
            if let Some(rise) = s.sample(o.tick, self.interval, book.mark) {
                let spread = book
                    .best_ask()
                    .zip(book.best_bid())
                    .map_or(1, |(a, b)| a - b);
                if rise <= -60 * (fee + 1) {
                    s.target = 0;
                } else if rise >= 60 * (2 * fee + spread)
                    && s.target == 0
                    && live.is_none()
                    && bid.is_some_and(|b| b.price + 1 >= book.mark)
                {
                    let cost = self.rules.buy_reserve_per_share(book.mark);
                    s.target = (o.account.equity.max(0) * self.allocation / 100 / cost).min(2600);
                }
            }
            if actions.len() >= self.rules.max_actions_per_tick {
                continue;
            }
            if let Some(order) = live {
                if (order.side == Side::Buy) != (s.target == 0)
                    || o.tick.saturating_sub(order.placed_tick) >= 48
                {
                    actions.push(Action::Cancel {
                        order_id: order.order_id,
                    });
                }
                continue;
            }
            let can_post = o.open_orders.len() + actions.len() < self.rules.max_open_orders;
            if s.target == 0 {
                if let Some(b) = bid {
                    let qty = o.account.sellable[i].min(b.qty).min(128);
                    if qty > 0
                        && b.price + 6 >= book.last
                        && (held > 12 || b.price > s.basis + fee || book.mark + 7 < s.basis)
                    {
                        actions.push(Action::ioc(i, Side::Sell, b.price, qty));
                    }
                } else if let Some(a) = ask {
                    // Accept one small lot at a discount. No averaging
                    // down while waiting for the bid queue to recover.
                    let reference = a.price.min(book.last).min(book.mark);
                    let price = reference - (reference * self.discount / 10_000).max(2 * fee + 3);
                    if can_post && held == 0 && o.tick >= s.next_bid && price > 0 {
                        let cost = self.rules.buy_reserve_per_share(price);
                        let qty = (cash / cost).min(12);
                        if qty > 0 {
                            actions.push(Action::limit(i, Side::Buy, price, qty));
                            s.next_bid = o.tick.saturating_add(96);
                            s.buy_limit = cost;
                            cash -= cost * qty;
                        }
                    }
                }
                continue;
            }
            let Some(b) = bid else { continue };
            if let Some(a) = ask {
                if b.price + 1 < book.mark || !(1..=5).contains(&(a.price - b.price)) {
                    continue;
                }
                let cost = self.rules.buy_reserve_per_share(a.price);
                let qty = (s.target - held).min(cash / cost).min(a.qty).min(120);
                if qty > 0 {
                    actions.push(Action::ioc(i, Side::Buy, a.price, qty));
                    s.buy_limit = cost;
                    cash -= cost * qty;
                }
            } else if can_post && held == s.target {
                let reference = s.basis.max(s.last_offer);
                let price = b.price + (b.price / 150).max(2 * fee + 1);
                let qty = (held / 18).min(54).min(o.account.sellable[i]);
                if qty > 0 && price <= 100_000_000 && 100 * b.price >= 104 * reference {
                    actions.push(Action::limit(i, Side::Sell, price, qty));
                    s.last_offer = price;
                }
            }
        }
        actions
    }
}
