//! A16 uses two exponential averages of the public mark. Persistent
//! weakness in the last sale can also end a position before the averages
//! cross. Reserve cash across stocks and sell portions into rising bids.
use bot_api::{Action, Bot, Observation, Price, Qty, Rules, Side, Start, Tick};

const SCALE: Price = 256;

struct Crossover {
    rules: Rules,
    stocks: Vec<Stock>,
    slow_span: Price,
    weight: Price,
    step: Price,
}

struct Stock {
    fast: Price,
    slow: Price,
    observed: Tick,
    weak: u8,
    held: Qty,
    target: Qty,
    cost: Price,
    buy_limit: Price,
    offered: Price,
    next_probe: Tick,
}

pub(super) fn build(start: &Start) -> Box<dyn Bot> {
    let id = start.account_index;
    Box::new(Crossover {
        rules: start.rules.clone(),
        stocks: start
            .shares
            .iter()
            .zip(&start.rules.stocks)
            .map(|(&held, stock)| Stock {
                fast: stock.initial_price * SCALE,
                slow: stock.initial_price * SCALE,
                observed: 0,
                weak: 0,
                held,
                target: held,
                cost: stock.initial_price * held,
                buy_limit: 0,
                offered: 0,
                next_probe: 0,
            })
            .collect(),
        slow_span: 18 + (id * 7 % 13) as Price,
        weight: 36 + (id * 5 % 12) as Price,
        step: 5 + (id % 4) as Price,
    })
}

impl Stock {
    fn reconcile(&mut self, held: Qty) {
        if held > self.held {
            self.cost += (held - self.held) * self.buy_limit;
        } else {
            // Do not buy back shares released by a profit-taking order.
            self.target = (self.target - (self.held - held)).max(0);
            self.cost -= self.cost * (self.held - held) / self.held;
            if held == 0 {
                self.offered = 0;
            }
        }
        self.held = held;
    }

    fn observe(&mut self, now: Tick, mark: Price, last: Price, span: Price, fee: Price) -> Price {
        let dt = Price::from(now.saturating_sub(self.observed)).max(1);
        self.observed = now;
        if dt >= span {
            // Compare with the previous fast average across a break. Start both
            // filters afresh without interpolating the missing path.
            let gap = mark * SCALE - self.fast;
            self.fast = mark * SCALE;
            self.slow = self.fast;
            self.weak = 0;
            return gap;
        }
        self.fast += (mark * SCALE - self.fast) * dt / (3 + dt);
        self.slow += (mark * SCALE - self.slow) * dt / (span + dt);
        self.weak = if last + 2 * fee < mark && dt <= 4 {
            self.weak.saturating_add(1)
        } else {
            0
        };
        self.fast - self.slow
    }
}

impl Bot for Crossover {
    fn on_tick(&mut self, o: &Observation) -> Vec<Action> {
        let equity = o.account.equity.max(0);
        let mut cash = (o.account.cash.min(o.account.buying_power) - equity / 10).max(0);
        let mut actions = Vec::new();
        for (i, (s, book)) in self.stocks.iter_mut().zip(&o.books).enumerate() {
            let held = o.account.shares[i];
            if s.held != held {
                // Skip the observation most exposed to our own impact.
                s.reconcile(held);
                continue;
            }
            let live = o.open_orders.iter().find(|p| p.stock == i);
            let bid = book.bids.first();
            let ask = book.asks.first();
            let fee = self.rules.fill_fee(book.mark, 1);
            let edge = s.observe(o.tick, book.mark, book.last, self.slow_span, fee);
            if edge <= -SCALE * fee || s.weak >= 3 {
                s.target = 0;
            } else if s.target == 0
                && live.is_none()
                && book.last >= book.mark
                && edge >= SCALE * (fee + 1)
                && bid.is_some_and(|b| b.price + 1 >= book.mark)
            {
                let cost = self.rules.buy_reserve_per_share(book.mark);
                s.target = (equity * self.weight / 100 / cost).min(3000);
            }
            if actions.len() >= self.rules.max_actions_per_tick {
                continue;
            }
            if let Some(order) = live {
                if (order.side == Side::Buy) != (s.target == 0)
                    || o.tick.saturating_sub(order.placed_tick) >= 56
                {
                    actions.push(Action::Cancel {
                        order_id: order.order_id,
                    });
                }
                continue;
            }
            let can_post = o.open_orders.len() + actions.len() < self.rules.max_open_orders;
            let basis = (s.cost + held.max(1) - 1) / held.max(1);
            if s.target == 0 {
                if let Some(b) = bid {
                    let qty = o.account.sellable[i].min(b.qty).min(160);
                    if qty > 0
                        && b.price + 6 >= book.last
                        && (held > 12 || b.price > basis + fee || book.mark + 7 < basis)
                    {
                        actions.push(Action::ioc(i, Side::Sell, b.price, qty));
                    }
                } else if let Some(a) = ask {
                    // One discounted lot when there is no bid. Do not
                    // average down, even if the price keeps falling.
                    let reference = a.price.min(book.mark).min(book.last);
                    let price = reference - (reference / 60).max(2 * fee + 3);
                    if can_post && held == 0 && o.tick >= s.next_probe && price > 0 {
                        let cost = self.rules.buy_reserve_per_share(price);
                        let qty = (cash / cost).min(12);
                        if qty > 0 {
                            actions.push(Action::limit(i, Side::Buy, price, qty));
                            cash -= qty * cost;
                            s.buy_limit = cost;
                            s.next_probe = o.tick.saturating_add(100);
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
                let qty = (s.target - held).min(cash / cost).min(a.qty).min(144);
                if qty > 0 {
                    actions.push(Action::ioc(i, Side::Buy, a.price, qty));
                    cash -= qty * cost;
                    s.buy_limit = cost;
                }
            } else if can_post
                && held > 0
                && 100 * b.price >= (100 + self.step) * basis.max(s.offered)
            {
                // Once gains are large enough stop accumulating even if
                // liquidity or the cash reserve prevented a complete buy.
                let price = b.price + (b.price / 150).max(2 * fee + 1);
                let qty = (held / 14).min(100).min(o.account.sellable[i]);
                if qty > 0 && price <= 100_000_000 {
                    actions.push(Action::limit(i, Side::Sell, price, qty));
                    s.target = held;
                    s.offered = price;
                }
            }
        }
        actions
    }
}
