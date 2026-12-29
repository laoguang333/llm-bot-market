//! A13 measures path efficiency. A move that required a lot of backtracking
//! must cover more ground to justify paying the spread and switching sides.
use bot_api::{Action, Bot, Observation, Price, Qty, Rules, Side, Start, Tick};

struct Efficiency {
    stocks: Vec<Position>,
    rules: Rules,
    interval: Tick,
    hurdle: Price,
}

struct Position {
    samples: [Price; 7],
    next_sample: Tick,
    held: Qty,
    target: Qty,
    // Upper bound on the cost of a purchase in the current position.
    cost: Price,
    last_offer: Price,
    next_probe: Tick,
}

pub(super) fn build(start: &Start) -> Box<dyn Bot> {
    let id = start.account_index;
    Box::new(Efficiency {
        stocks: start
            .shares
            .iter()
            .zip(&start.rules.stocks)
            .map(|(&held, stock)| Position {
                samples: [stock.initial_price; 7],
                next_sample: 0,
                held,
                target: held,
                cost: stock.initial_price,
                last_offer: stock.initial_price,
                next_probe: 0,
            })
            .collect(),
        rules: start.rules.clone(),
        interval: 6 + (id * 3 % 7) as Tick,
        hurdle: 3 + (id % 3) as Price,
    })
}

impl Position {
    fn direction(
        &mut self,
        now: Tick,
        price: Price,
        interval: Tick,
        hurdle: Price,
    ) -> Option<Side> {
        if now < self.next_sample {
            return None;
        }
        // Across a break retain just the last observed mark. Count the
        // gap once without inventing observations for the missing ticks.
        if now.saturating_sub(self.next_sample) >= interval {
            let previous = self.samples[6];
            self.samples.fill(previous);
        }
        self.samples.rotate_left(1);
        self.samples[6] = price;
        self.next_sample = now.saturating_add(interval);
        let movement = price - self.samples[0];
        let travel: Price = self.samples.windows(2).map(|p| (p[1] - p[0]).abs()).sum();
        let backtrack = (travel - movement.abs()) / 2;
        if movement >= hurdle + backtrack {
            Some(Side::Buy)
        } else if -movement >= hurdle + backtrack {
            Some(Side::Sell)
        } else {
            None
        }
    }
}

impl Bot for Efficiency {
    fn on_tick(&mut self, o: &Observation) -> Vec<Action> {
        let mut cash = o.account.cash.min(o.account.buying_power).max(0);
        let mut actions = Vec::new();
        for (i, (s, book)) in self.stocks.iter_mut().zip(&o.books).enumerate() {
            let held = o.account.shares[i];
            if s.held != held {
                // Profit taking reduces the remaining budget. Skip the
                // post-fill observation so it cannot trigger a reversal.
                if held < s.held {
                    s.target = (s.target - (s.held - held)).max(0);
                }
                s.held = held;
                if held == 0 {
                    s.cost = 0;
                    s.last_offer = 0;
                }
                continue;
            }
            let bid = book.bids.first();
            let ask = book.asks.first();
            let live = o.open_orders.iter().find(|p| p.stock == i);
            let signal = s.direction(o.tick, book.mark, self.interval, self.hurdle);
            match signal {
                Some(Side::Buy)
                    if s.target == 0
                        && live.is_none()
                        && bid.is_some_and(|b| b.price + 1 >= book.mark) =>
                {
                    let cost = self.rules.buy_reserve_per_share(book.mark);
                    s.target = (o.account.equity.max(0) / 3 / cost).min(2100);
                }
                Some(Side::Sell) => s.target = 0,
                _ => {}
            }
            if actions.len() >= self.rules.max_actions_per_tick {
                continue;
            }
            if let Some(order) = live {
                if (order.side == Side::Buy) != (s.target == 0)
                    || o.tick.saturating_sub(order.placed_tick) >= 40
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
                    let qty = o.account.sellable[i].min(96).min(b.qty);
                    // Leave the last few shares for a fee-covering bid,
                    // unless the market has fallen through the stop.
                    if held <= 5
                        && b.price <= s.cost + self.rules.fill_fee(b.price, 1)
                        && book.mark + 6 >= s.cost
                    {
                        continue;
                    }
                    if qty > 0 && b.price + 6 >= book.last {
                        actions.push(Action::ioc(i, Side::Sell, b.price, qty));
                    }
                } else if let Some(a) = ask {
                    // A small discounted lot in an empty queue. Limit risk
                    // to one lot until an external bid provides an exit.
                    let price = a.price - 2 * self.rules.fill_fee(a.price, 1) - 2;
                    if can_post && held == 0 && price > 0 && o.tick >= s.next_probe {
                        let cost = self.rules.buy_reserve_per_share(price);
                        let qty = (cash / cost).min(5);
                        if qty > 0 {
                            actions.push(Action::limit(i, Side::Buy, price, qty));
                            cash -= cost * qty;
                            s.cost = cost;
                            s.next_probe = o.tick.saturating_add(120);
                        }
                    }
                }
                continue;
            }
            let Some(b) = bid else { continue };
            if let Some(a) = ask {
                if b.price + 2 < book.mark || !(1..=5).contains(&(a.price - b.price)) {
                    continue;
                }
                let cost = self.rules.buy_reserve_per_share(a.price);
                let qty = (s.target - held)
                    .min(cash / cost)
                    .min(80)
                    .min((4 * a.qty + 4) / 5);
                if qty > 0 {
                    actions.push(Action::ioc(i, Side::Buy, a.price, qty));
                    s.cost = s.cost.max(cost);
                    cash -= qty * cost;
                }
            } else if can_post && held == s.target {
                // Realise a small part of each new gain where buyers have
                // no offers. Never repurchase the shares in this campaign.
                let price = b.price + 2 * self.rules.fill_fee(b.price, 1) + 1;
                let qty = (held / 64).min(16).min(o.account.sellable[i]);
                if qty > 0
                    && price <= 100_000_000
                    && b.price * 100 >= s.cost.max(s.last_offer) * 104
                {
                    actions.push(Action::limit(i, Side::Sell, price, qty));
                    s.last_offer = price;
                }
            }
        }
        actions
    }
}
