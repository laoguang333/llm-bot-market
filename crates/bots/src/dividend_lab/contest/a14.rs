//! A14 asks whether recent executions have migrated away from a previous
//! public mark. Each batch votes once, regardless of its share volume.
//! In a one-sided book we also warehouse a small discounted lot or offer a
//! slice of appreciated inventory. Neither trade renews the position budget.
use bot_api::{Action, Bot, Observation, Price, Qty, Rules, Side, Start, Tick, Trade};

struct Migration {
    stocks: Vec<Stock>,
    rules: Rules,
    span: Tick,
    threshold: i8,
    discount: Price,
}

struct Stock {
    reference: Price,
    anchor: Price,
    refresh: Tick,
    votes: i8,
    held: Qty,
    target: Qty,
    cost_total: Price,
    buy_cost: Price,
    offered_at: Price,
    next_bid: Tick,
}

pub(super) fn build(start: &Start) -> Box<dyn Bot> {
    let id = start.account_index;
    Box::new(Migration {
        stocks: start
            .shares
            .iter()
            .zip(&start.rules.stocks)
            .map(|(&held, stock)| Stock {
                reference: stock.initial_price,
                anchor: stock.initial_price,
                refresh: 0,
                votes: 0,
                held,
                target: held,
                cost_total: stock.initial_price * held,
                buy_cost: 0,
                offered_at: 0,
                next_bid: 0,
            })
            .collect(),
        rules: start.rules.clone(),
        span: 12 + (id * 7 % 13) as Tick,
        threshold: 2 + (id % 3) as i8,
        discount: 100 + (id * 19 % 91) as Price,
    })
}

impl Stock {
    fn reconcile(&mut self, held: Qty) {
        if held > self.held {
            // Record the limit plus worst-case fee. Round per share only
            // when comparing a quote with the cost of the whole position.
            self.cost_total += self.buy_cost * (held - self.held);
        } else {
            self.target = (self.target - (self.held - held)).max(0);
            self.cost_total -= self.cost_total * (self.held - held) / self.held;
            if held == 0 {
                self.offered_at = 0;
            }
        }
        self.held = held;
    }

    fn observe(&mut self, now: Tick, span: Tick, mark: Price, tape: &[Trade], fee: Price) {
        if now >= self.refresh {
            // After an absence, compare with the last observed anchor but
            // do not carry old votes into the new trading window.
            if now.saturating_sub(self.refresh) >= span {
                self.votes = 0;
            }
            self.reference = self.anchor;
            self.anchor = mark;
            self.refresh = now.saturating_add(span);
        }
        let mut higher = 0;
        let mut lower = 0;
        let mut total = 0;
        for t in tape.iter().filter(|t| t.tick <= now && now - t.tick <= 3) {
            total += 1;
            higher += i32::from(t.price > self.reference + 2 * fee);
            lower += i32::from(t.price < self.reference - fee);
        }
        // Exiting takes less evidence than putting fresh money at risk.
        if higher * 2 > total && mark > self.reference {
            self.votes = (self.votes.max(0) + 1).min(6);
        } else if lower * 2 > total && mark < self.reference {
            self.votes = (self.votes.min(0) - 1).max(-6);
        } else {
            self.votes -= self.votes.signum();
        }
    }
}

impl Bot for Migration {
    fn on_tick(&mut self, o: &Observation) -> Vec<Action> {
        let mut cash = o.account.cash.min(o.account.buying_power).max(0);
        let mut actions = Vec::new();
        for (i, (s, book)) in self.stocks.iter_mut().zip(&o.books).enumerate() {
            let held = o.account.shares[i];
            if held != s.held {
                // The public tape immediately following a fill can include
                // our own trades. Do not count it as independent evidence.
                s.reconcile(held);
                continue;
            }
            let bid = book.bids.first();
            let ask = book.asks.first();
            let live = o.open_orders.iter().find(|order| order.stock == i);
            let fee = self.rules.fill_fee(book.mark, 1);
            s.observe(o.tick, self.span, book.mark, &o.trades[i], fee);
            if s.votes <= -self.threshold {
                s.target = 0;
            } else if s.target == 0
                && s.votes >= self.threshold
                && live.is_none()
                && bid.is_some_and(|b| b.price + 1 >= book.mark)
            {
                let cost = self.rules.buy_reserve_per_share(book.mark);
                s.target = (o.account.equity.max(0) / 3 / cost).min(2000);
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
            let basis = (s.cost_total + held.max(1) - 1) / held.max(1);
            if s.target == 0 {
                if let Some(b) = bid {
                    let qty = o.account.sellable[i].min(b.qty).min(100);
                    let recover = b.price > basis + self.rules.fill_fee(b.price, 1);
                    let stopped = book.mark + 2 * fee + 5 < basis;
                    if qty > 0 && b.price + 6 >= book.last && (held > 10 || recover || stopped) {
                        actions.push(Action::ioc(i, Side::Sell, b.price, qty));
                    }
                } else if let Some(a) = ask {
                    // Limit adverse selection to a single small lot. Wait
                    // for an exit before committing any more cash here.
                    let fair = a.price.min(book.last);
                    let price = fair - (fair * self.discount / 10_000).max(2 * fee + 3);
                    if can_post && held == 0 && price > 0 && o.tick >= s.next_bid {
                        let cost = self.rules.buy_reserve_per_share(price);
                        let qty = (cash / cost).min(10);
                        if qty > 0 {
                            actions.push(Action::limit(i, Side::Buy, price, qty));
                            cash -= qty * cost;
                            s.buy_cost = cost;
                            s.next_bid = o.tick.saturating_add(96);
                        }
                    }
                }
            } else if let Some(b) = bid {
                if let Some(a) = ask {
                    if b.price + 2 < book.mark || !(1..=5).contains(&(a.price - b.price)) {
                        continue;
                    }
                    let cost = self.rules.buy_reserve_per_share(a.price);
                    let qty = (s.target - held).min(cash / cost).min(a.qty).min(96);
                    if qty > 0 {
                        actions.push(Action::ioc(i, Side::Buy, a.price, qty));
                        cash -= cost * qty;
                        s.buy_cost = cost;
                    }
                } else if can_post && held == s.target {
                    // Lock in part of a new gain if the offer queue is empty.
                    let price = b.price + (b.price / 125).max(2 * fee + 1);
                    let qty = (held / 20).min(48).min(o.account.sellable[i]);
                    if qty > 0
                        && price <= 100_000_000
                        && 100 * b.price >= 105 * basis.max(s.offered_at)
                    {
                        actions.push(Action::limit(i, Side::Sell, price, qty));
                        s.offered_at = price;
                    }
                }
            }
        }
        actions
    }
}
