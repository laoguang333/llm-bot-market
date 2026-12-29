//! A17 separates the size of a recovery from the timing of purchases.
//! A two-sided CUSUM detects price changes. A rolling low sets the size
//! of the first commitment and a second, higher hurdle permits expansion.
//! Without a recovery the opening basket is available for sale.
use bot_api::{Action, Bot, Observation, Price, Qty, Rules, Side, Start, Tick};

const UNIT: Price = 16;
const LOT: Qty = 10;

struct ChangePoint {
    rules: Rules,
    positions: Vec<Position>,
    allowance: Price,
    weight: Price,
    step: Price,
    recovery: Price,
}

struct Position {
    last_mark: Price,
    observed: Tick,
    advance: Price,
    decline: Price,
    low: Price,
    prior_low: Price,
    block: Tick,
    expanded: bool,
    held: Qty,
    target: Qty,
    cost: Price,
    buy_cost: Price,
    offered: Price,
    next_bid: Tick,
}

pub(super) fn build(start: &Start) -> Box<dyn Bot> {
    let id = start.account_index;
    Box::new(ChangePoint {
        rules: start.rules.clone(),
        positions: start
            .shares
            .iter()
            .zip(&start.rules.stocks)
            .map(|(&held, stock)| Position {
                last_mark: stock.initial_price,
                observed: 0,
                advance: 0,
                decline: 0,
                low: stock.initial_price,
                prior_low: stock.initial_price,
                block: 0,
                expanded: false,
                held,
                target: 0,
                cost: stock.initial_price * held,
                buy_cost: 0,
                offered: 0,
                next_bid: 0,
            })
            .collect(),
        allowance: 1 + (id % 2) as Price,
        weight: 29 + (id * 7 % 9) as Price,
        step: 5 + (id * 3 % 5) as Price,
        recovery: 25 + (id * 11 % 21) as Price,
    })
}

impl Position {
    fn update(&mut self, now: Tick, mark: Price, fee: Price, allowance: Price) {
        let elapsed = Price::from(now.saturating_sub(self.observed)).max(1);
        let change = (mark - self.last_mark) * UNIT;
        self.observed = now;
        self.last_mark = mark;
        // Use only observed marks in this block and the preceding one.
        let block = now / 360;
        if block != self.block {
            self.prior_low = if block == self.block + 1 {
                self.low
            } else {
                mark
            };
            self.block = block;
            self.low = mark;
        }
        self.low = self.low.min(mark);
        // A break contributes one endpoint comparison, with no evidence
        // carried over about the persistence of the preceding move.
        if elapsed > 20 {
            self.advance = 0;
            self.decline = 0;
        }
        let drift = allowance * elapsed.min(8);
        let cap = UNIT * (2 * fee + 3);
        self.advance = (self.advance + change - drift).clamp(0, cap);
        self.decline = (self.decline - change - drift).clamp(0, cap);
    }

    fn reconcile(&mut self, held: Qty) {
        if held > self.held {
            self.cost += (held - self.held) * self.buy_cost;
        } else {
            let sold = self.held - held;
            self.cost -= self.cost * sold / self.held;
            // Retire each filled offer from the position budget.
            self.target = (self.target - sold).max(0);
            if held == 0 {
                self.offered = 0;
            }
        }
        self.held = held;
    }
}

impl Bot for ChangePoint {
    fn on_tick(&mut self, o: &Observation) -> Vec<Action> {
        let equity = o.account.equity.max(0);
        let mut cash = (o.account.buying_power.min(o.account.cash) - equity / 5).max(0);
        let mut actions = Vec::new();
        for (i, (p, book)) in self.positions.iter_mut().zip(&o.books).enumerate() {
            let held = o.account.shares[i];
            if held != p.held {
                // Skip the first quote following our own execution.
                p.reconcile(held);
                continue;
            }
            let live = o.open_orders.iter().find(|order| order.stock == i);
            let bid = book.bids.first();
            let ask = book.asks.first();
            let fee = self.rules.fill_fee(book.mark, 1);
            p.update(o.tick, book.mark, fee, self.allowance);
            let weak = book.last + 2 * fee < book.mark;
            let low = p.low.min(p.prior_low);
            let rebound = (book.mark - low) * 1000 / low.max(1);
            let confirmed = rebound >= self.recovery && p.advance >= UNIT * (2 * fee + 1);
            if p.decline >= UNIT * (fee + 1) || (weak && p.decline > 0) {
                p.target = 0;
                p.advance = 0;
                p.expanded = false;
            } else if confirmed
                && (p.target == 0 || (!p.expanded && rebound >= 2 * self.recovery))
                && book.last >= book.mark
                && bid.is_some_and(|b| b.price + 1 >= book.mark)
                && live.is_none()
            {
                let cost = self.rules.buy_reserve_per_share(book.mark);
                p.expanded = rebound >= 2 * self.recovery;
                let budget = (equity * self.weight / 100 / cost).min(2700);
                p.target = if p.expanded { budget } else { budget / 3 };
                p.decline = 0;
            }
            if actions.len() >= self.rules.max_actions_per_tick {
                continue;
            }
            if let Some(order) = live {
                let stale = o.tick.saturating_sub(order.placed_tick) >= 48;
                let turning = match order.side {
                    Side::Sell => p.target == 0,
                    Side::Buy => confirmed,
                };
                if stale || turning {
                    actions.push(Action::Cancel {
                        order_id: order.order_id,
                    });
                }
                continue;
            }
            let can_post = o.open_orders.len() + actions.len() < self.rules.max_open_orders;
            let basis = (p.cost + held.max(1) - 1) / held.max(1);
            if p.target == 0 {
                if held > 0 {
                    if let Some(b) = bid {
                        let qty = o.account.sellable[i].min(b.qty).min(180);
                        if qty > 0
                            && b.price + 6 >= book.last
                            && (held > LOT || b.price > basis + fee || book.mark + 7 < basis)
                        {
                            actions.push(Action::ioc(i, Side::Sell, b.price, qty));
                        }
                    }
                } else if let Some(a) = ask {
                    let reference = book.last.min(book.mark).min(a.price);
                    let price = reference - (reference / 55).max(2 * fee + 3);
                    if can_post
                        && !confirmed
                        && o.tick >= p.next_bid
                        && price > book.best_bid().unwrap_or(0)
                    {
                        let cost = self.rules.buy_reserve_per_share(price);
                        let qty = (cash / cost).min(LOT);
                        if qty > 0 {
                            actions.push(Action::limit(i, Side::Buy, price, qty));
                            cash -= qty * cost;
                            p.buy_cost = cost;
                            p.next_bid = o.tick.saturating_add(96);
                        }
                    }
                }
                continue;
            }
            let Some(b) = bid else { continue };
            if let Some(a) = ask.filter(|a| (1..=5).contains(&(a.price - b.price))) {
                if !confirmed || b.price + 1 < book.mark || weak {
                    continue;
                }
                let cost = self.rules.buy_reserve_per_share(a.price);
                let qty = (p.target - held).min(cash / cost).min(a.qty).min(160);
                if qty > 0 {
                    actions.push(Action::ioc(i, Side::Buy, a.price, qty));
                    cash -= qty * cost;
                    p.buy_cost = cost;
                }
            } else if can_post
                && held > 0
                && 100 * b.price >= (100 + self.step) * basis.max(p.offered)
            {
                let price = b.price + (b.price / 140).max(2 * fee + 1);
                let qty = (held / 12).min(110).min(o.account.sellable[i]);
                if qty > 0 && price <= 100_000_000 && ask.is_none_or(|a| price < a.price) {
                    actions.push(Action::limit(i, Side::Sell, price, qty));
                    p.target = held;
                    p.expanded = true;
                    p.offered = price;
                }
            }
        }
        actions
    }
}
