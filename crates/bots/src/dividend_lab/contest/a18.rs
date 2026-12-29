//! A18 waits out a selloff. When the lower tail of recent trades clears
//! the trough and buyers return, acquire only near that trough. Offer
//! stock into a recovery and wait for a fresh drawdown before re-entry.
use bot_api::{Action, Bot, Observation, Price, Qty, Rules, Side, Start, Tick};

struct Reversal {
    stocks: Vec<Position>,
    rules: Rules,
    drawdown: Price,
    rebound: Price,
    limit: Price,
}

enum Mode {
    Wait,
    Buy { cap: Price, qty: Qty },
    Offer,
    Exit,
}

struct Position {
    mode: Mode,
    held: Qty,
    high: Price,
    low: Price,
    cost: Price,
    last_buy: Price,
    retry: Tick,
}

pub(super) fn build(start: &Start) -> Box<dyn Bot> {
    let id = start.account_index;
    Box::new(Reversal {
        stocks: start
            .shares
            .iter()
            .zip(&start.rules.stocks)
            .map(|(&held, stock)| Position {
                mode: Mode::Exit,
                held,
                high: stock.initial_price,
                low: stock.initial_price,
                cost: held * stock.initial_price,
                last_buy: 0,
                retry: 0,
            })
            .collect(),
        rules: start.rules.clone(),
        drawdown: 52 + (id * 17 % 51) as Price,
        rebound: 33 + (id * 13 % 46) as Price,
        limit: 18 + (id * 7 % 13) as Price,
    })
}

impl Position {
    fn reconcile(&mut self, held: Qty, now: Tick, mark: Price) {
        if held > self.held {
            self.cost += (held - self.held) * self.last_buy;
        } else {
            self.cost -= self.cost * (self.held - held) / self.held;
            if held == 0 {
                self.mode = Mode::Wait;
                self.low = mark;
                self.high = self.high.max(mark);
                self.retry = now.saturating_add(100);
            }
        }
        self.held = held;
    }
}

impl Bot for Reversal {
    fn on_tick(&mut self, o: &Observation) -> Vec<Action> {
        let equity = o.account.equity.max(0);
        let mut cash = (o.account.cash.min(o.account.buying_power) - equity / 3).max(0);
        let mut actions = Vec::new();
        for (i, (p, book)) in self.stocks.iter_mut().zip(&o.books).enumerate() {
            let held = o.account.shares[i];
            if p.held != held {
                p.reconcile(held, o.tick, book.mark);
                // Skip the prints and quotes immediately following our fill.
                continue;
            }
            let bid = book.bids.first();
            let ask = book.asks.first();
            let fee = self.rules.fill_fee(book.mark, 1);
            let live = o.open_orders.iter().find(|ord| ord.stock == i);
            if book.mark > p.high {
                p.high = book.mark;
                if matches!(p.mode, Mode::Wait) {
                    p.low = book.mark;
                }
            }
            if matches!(p.mode, Mode::Wait) {
                p.low = p.low.min(book.mark);
            }
            // Use the capped sample as a lower-tail check, never as a
            // measure of total turnover. Reject stale or sparse samples.
            let supported = bid.is_some_and(|b| b.price >= book.mark)
                && book.last >= book.mark
                && o.trades[i].len() >= 3
                && o.trades[i]
                    .iter()
                    .rev()
                    .take(5)
                    .all(|t| o.tick.saturating_sub(t.tick) <= 3 && t.price + 1 >= book.mark);
            let near = ask.is_some_and(|a| a.price <= book.mark + 3);
            if matches!(p.mode, Mode::Wait)
                && o.tick >= p.retry
                && 1000 * (p.high - p.low) >= self.drawdown * p.high
                && book.mark > p.low
                && supported
                && near
            {
                let cap = p.low + (p.low / 50).max(2 * fee + 2);
                if ask.is_some_and(|a| a.price <= cap) {
                    let cost = self.rules.buy_reserve_per_share(cap);
                    let qty = (equity * self.limit / 100 / cost).min(1200);
                    p.mode = Mode::Buy { cap, qty };
                    p.high = book.mark;
                }
            }
            let basis = (p.cost + held.max(1) - 1) / held.max(1);
            let stop = (book.mark / 55).max(2 * fee + 2);
            if matches!(p.mode, Mode::Buy { .. } | Mode::Offer)
                && (book.mark + stop <= basis || book.mark + stop <= p.high || book.mark < p.low)
            {
                p.mode = Mode::Exit;
            }
            if let Mode::Buy { cap, qty } = p.mode {
                if held >= qty || book.mark >= cap {
                    p.mode = Mode::Offer;
                }
            }
            if held == 0 && matches!(p.mode, Mode::Offer | Mode::Exit) {
                p.mode = Mode::Wait;
                p.low = book.mark;
            }
            if actions.len() >= self.rules.max_actions_per_tick {
                continue;
            }
            if let Some(order) = live {
                if matches!(p.mode, Mode::Exit) {
                    actions.push(Action::Cancel {
                        order_id: order.order_id,
                    });
                }
                continue;
            }
            match p.mode {
                Mode::Buy { cap, qty } if supported && near => {
                    let Some(a) = ask.filter(|a| a.price <= cap) else {
                        continue;
                    };
                    let cost = self.rules.buy_reserve_per_share(a.price);
                    let size = (qty - held).min(cash / cost).min(a.qty).min(125);
                    if size > 0 {
                        actions.push(Action::ioc(i, Side::Buy, a.price, size));
                        cash -= size * cost;
                        p.last_buy = cost;
                    }
                }
                Mode::Offer => {
                    let price = basis + fee + (basis * self.rebound / 1000).max(2);
                    let qty = o.account.sellable[i].min(160);
                    if qty > 0 && price <= 100_000_000 {
                        if let Some(b) = bid.filter(|b| b.price >= price) {
                            actions.push(Action::ioc(i, Side::Sell, b.price, qty.min(b.qty)));
                        } else if o.open_orders.len() + actions.len() < self.rules.max_open_orders {
                            actions.push(Action::limit(i, Side::Sell, price, qty));
                        }
                    }
                }
                Mode::Exit => {
                    if let Some(b) = bid.filter(|b| b.price + 6 >= book.last) {
                        let qty = o.account.sellable[i].min(b.qty).min(180);
                        if qty > 0 {
                            actions.push(Action::ioc(i, Side::Sell, b.price, qty));
                        }
                    }
                }
                _ => {}
            }
        }
        actions
    }
}
