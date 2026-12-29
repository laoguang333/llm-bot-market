//! A12 trades directional changes in the public mark. Each leg has a
//! moving extreme, a fixed share budget and a small passive tranche.
use bot_api::{Action, Bot, Observation, Price, Qty, Rules, Side, Start, Tick};

struct Swing {
    stocks: Vec<Leg>,
    rules: Rules,
    reversal_bps: Price,
    spacing: Tick,
}

struct Leg {
    held: Qty,
    target: Qty,
    extreme: Price,
    // Last price used for a passive tranche. Space subsequent trades
    // by price, so repeated snapshots cannot exhaust the inventory.
    reference: Price,
    next: Tick,
}

pub(super) fn build(start: &Start) -> Box<dyn Bot> {
    let id = start.account_index;
    Box::new(Swing {
        stocks: start
            .shares
            .iter()
            .zip(&start.rules.stocks)
            .map(|(&held, stock)| Leg {
                held,
                target: held,
                extreme: stock.initial_price,
                reference: stock.initial_price,
                next: 0,
            })
            .collect(),
        rules: start.rules.clone(),
        reversal_bps: 140 + (id * 37 % 130) as Price,
        spacing: 1 + (id % 2) as Tick,
    })
}

impl Bot for Swing {
    fn on_tick(&mut self, o: &Observation) -> Vec<Action> {
        let mut cash = o.account.cash.min(o.account.buying_power).max(0);
        let mut actions = Vec::new();
        for (i, (s, book)) in self.stocks.iter_mut().zip(&o.books).enumerate() {
            let held = o.account.shares[i];
            if held != s.held {
                // A filled offer permanently shrinks this leg. Do not use
                // the post-fill book as confirmation of a new direction.
                if held < s.held && s.target > 0 {
                    s.target -= s.held - held;
                }
                s.held = held;
                continue;
            }
            let bid = book.bids.first();
            let ask = book.asks.first();
            let band = (s.extreme * self.reversal_bps / 10_000).max(5);
            if s.target > 0 {
                s.extreme = s.extreme.max(book.mark);
                if s.extreme - book.mark >= band {
                    s.target = 0;
                    s.extreme = book.mark;
                    s.reference = book.mark;
                    s.next = o.tick;
                }
            } else {
                s.extreme = s.extreme.min(book.mark);
                if book.mark - s.extreme >= band
                    && bid.is_some_and(|b| b.price >= book.mark && b.qty >= 12)
                {
                    let cost = self.rules.buy_reserve_per_share(book.mark);
                    s.target = (o.account.equity.max(0) / 4 / cost).min(1250);
                    s.extreme = book.mark;
                    s.reference = cost;
                    s.next = o.tick;
                }
            }
            if actions.len() >= self.rules.max_actions_per_tick {
                continue;
            }
            if let Some(order) = o.open_orders.iter().find(|p| p.stock == i) {
                if (order.side == Side::Buy) != (s.target == 0)
                    || o.tick.saturating_sub(order.placed_tick) >= 36
                {
                    actions.push(Action::Cancel {
                        order_id: order.order_id,
                    });
                }
                continue;
            }
            if o.tick < s.next {
                continue;
            }
            let can_post = o.open_orders.len() + actions.len() < self.rules.max_open_orders;
            if s.target == 0 {
                if let Some(b) = bid {
                    let qty = o.account.sellable[i].min(60).min((2 * b.qty + 2) / 3);
                    if qty > 0 && b.price + 5 >= book.last {
                        actions.push(Action::ioc(i, Side::Sell, b.price, qty));
                        s.next = o.tick.saturating_add(self.spacing);
                    }
                } else if let Some(a) = ask {
                    // After a further markdown, make a small discounted
                    // bid in a vacant queue. Never add to a losing probe.
                    let price = a.price - 2 * self.rules.fill_fee(a.price, 1) - 2;
                    if can_post && held == 0 && price > 0 && 10 * a.price <= 9 * s.reference {
                        let cost = self.rules.buy_reserve_per_share(price);
                        let qty = (cash / cost).min(6);
                        if qty > 0 {
                            actions.push(Action::limit(i, Side::Buy, price, qty));
                            cash -= qty * cost;
                            s.reference = price;
                        }
                    }
                }
            } else if let (Some(b), Some(a)) = (bid, ask) {
                if b.price + 1 < book.mark || !(1..=4).contains(&(a.price - b.price)) {
                    continue;
                }
                let cost = self.rules.buy_reserve_per_share(a.price);
                let qty = (s.target - held)
                    .min(cash / cost)
                    .min(60)
                    .min((2 * a.qty + 2) / 3);
                if qty > 0 {
                    actions.push(Action::ioc(i, Side::Buy, a.price, qty));
                    cash -= qty * cost;
                    s.reference = s.reference.max(cost);
                    s.next = o.tick.saturating_add(self.spacing);
                }
            } else if let Some(b) = bid {
                // Offer a fraction of a completed position into strength.
                let qty = (held / 32).min(16).min(o.account.sellable[i]);
                let price = b.price + 2 * self.rules.fill_fee(b.price, 1) + 1;
                if can_post
                    && held == s.target
                    && qty > 0
                    && 10 * b.price >= 11 * s.reference
                    && price <= 100_000_000
                {
                    actions.push(Action::limit(i, Side::Sell, price, qty));
                    s.reference = price;
                }
            }
        }
        actions
    }
}
