//! A20 prices a bid backwards from what buyers have recently paid.
//! Require two distinct samples of aggressive purchases before committing
//! capital. A weakening resale market cuts both the bid and the exit price.
use bot_api::{Action, Bot, Observation, Price, Qty, Rules, Side, Start, Tick, Trade};

struct Reseller {
    rules: Rules,
    stock: Vec<Position>,
    spread: Price,
    clip: Qty,
}

#[derive(Default)]
struct Position {
    buyer: Option<(Tick, Price)>,
    cost: Price,
    ask: Price,
    held: Qty,
    acquired: Tick,
    resume: Tick,
}

pub(super) fn build(start: &Start) -> Box<dyn Bot> {
    let id = start.account_index;
    Box::new(Reseller {
        rules: start.rules.clone(),
        stock: start
            .shares
            .iter()
            .map(|&held| Position {
                held,
                ..Default::default()
            })
            .collect(),
        spread: 16 + (id * 7 % 11) as Price,
        clip: 32 + (id * 13 % 37) as Qty,
    })
}

impl Position {
    // This is the VWAP of the observed buy prints, not total market flow.
    // After a break require a second decision with fresh buying again.
    fn resale(&mut self, now: Tick, tape: &[Trade]) -> Option<Price> {
        let mut value = 0;
        let mut size = 0;
        for t in tape {
            if t.aggressor == Side::Buy && now.saturating_sub(t.tick) <= 2 {
                value += t.price * t.qty;
                size += t.qty;
            }
        }
        if size == 0 {
            return None;
        }
        let price = value / size;
        self.buyer
            .replace((now, price))
            .filter(|&(tick, _)| now.saturating_sub(tick) <= 6)
            .map(|(_, prior)| price.min(prior))
    }
}

impl Bot for Reseller {
    fn on_tick(&mut self, o: &Observation) -> Vec<Action> {
        let equity = o.account.equity.max(0);
        let mut cash = (o.account.cash.min(o.account.buying_power) - equity / 2).max(0);
        let mut actions = Vec::new();
        for (i, (p, book)) in self.stock.iter_mut().zip(&o.books).enumerate() {
            let held = o.account.shares[i];
            if p.held == 0 && held > 0 {
                p.acquired = o.tick;
            } else if p.held > 0 && held == 0 {
                p.resume = o.tick.saturating_add(if p.cost == 0 { 36 } else { 5 });
                p.buyer = None;
            }
            p.held = held;

            let resale = p.resale(o.tick, &o.trades[i]);
            let fee = self.rules.fill_fee(book.mark, 1);
            let width = (book.mark * self.spread / 1000).max(5 * fee + 4);
            // A sale of the initial endowment carries no spread target.
            // For subsequent lots, concede the spread progressively if
            // the buyers who justified the trade stop paying that price.
            let release = (book.mark - 3 * fee).max(1);
            let age = o.tick.saturating_sub(p.acquired);
            let offer = if p.cost == 0 || book.mark < p.cost || age >= 30 {
                release
            } else {
                let demand = resale.unwrap_or(book.mark).min(book.mark);
                p.ask.min((demand - fee).max(p.cost + fee + 1))
            };
            if actions.len() >= self.rules.max_actions_per_tick {
                continue;
            }
            if let Some(order) = o.open_orders.iter().find(|ord| ord.stock == i) {
                let cancel = match order.side {
                    Side::Buy => {
                        held > 0
                            || o.tick.saturating_sub(order.placed_tick) >= 9
                            || p.buyer.is_none_or(|(tick, price)| {
                                o.tick.saturating_sub(tick) > 5
                                    || order.price + width * 3 / 4 > price.min(book.mark)
                            })
                    }
                    Side::Sell => order.price > offer + fee,
                };
                if cancel {
                    actions.push(Action::Cancel {
                        order_id: order.order_id,
                    });
                }
                continue;
            }
            let can_post = o.open_orders.len() + actions.len() < self.rules.max_open_orders;
            if held > 0 {
                let qty = o.account.sellable[i];
                if qty > 0 && can_post {
                    actions.push(Action::limit(i, Side::Sell, offer, qty));
                }
                continue;
            }
            let Some(reference) = resale else { continue };
            if !can_post || o.tick < p.resume {
                continue;
            }
            let anchor = reference.min(book.mark);
            let price = anchor - width;
            if price <= 0 || book.best_ask().is_some_and(|ask| ask < anchor - width / 3) {
                continue;
            }
            let cost = self.rules.buy_reserve_per_share(price);
            let qty = self.clip.min(cash.min(equity / 20) / cost);
            let ask = anchor - width / 3;
            if qty > 0 && ask > cost + fee {
                actions.push(Action::limit(i, Side::Buy, price, qty));
                cash -= qty * cost;
                p.cost = cost;
                p.ask = ask;
            }
        }
        actions
    }
}
