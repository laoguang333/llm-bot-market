//! A19 supplies one small bid below the rolling VWAP after observing
//! discounted prints with the offer side still near that VWAP. Resell
//! inside the observed gap before considering another lot.
use bot_api::{Action, Bot, Observation, Price, Qty, Rules, Side, Start, Tick};

struct Dealer {
    rules: Rules,
    stock: Vec<Inventory>,
    clip: Qty,
    discount: Price,
    recovery: Price,
}

#[derive(Default)]
struct Inventory {
    held: Qty,
    reducing: bool,
    retry: Tick,
    cost: Price,
    offer: Price,
}

pub(super) fn build(start: &Start) -> Box<dyn Bot> {
    let id = start.account_index;
    Box::new(Dealer {
        rules: start.rules.clone(),
        stock: start
            .shares
            .iter()
            .map(|&held| Inventory {
                held,
                // Release the opening basket before underwriting a new lot.
                reducing: held > 0,
                ..Default::default()
            })
            .collect(),
        clip: 28 + (id * 11 % 35) as Qty,
        discount: 22 + (id * 13 % 17) as Price,
        recovery: 37 + (id * 7 % 18) as Price,
    })
}

impl Bot for Dealer {
    fn on_tick(&mut self, o: &Observation) -> Vec<Action> {
        let equity = o.account.equity.max(0);
        let mut cash = (o.account.cash.min(o.account.buying_power) - equity / 2).max(0);
        let mut actions = Vec::new();
        for (i, (p, book)) in self.stock.iter_mut().zip(&o.books).enumerate() {
            let held = o.account.shares[i];
            let live = o.open_orders.iter().find(|ord| ord.stock == i);
            if held != p.held {
                p.held = held;
                if held == 0 {
                    p.retry = o.tick.saturating_add(if p.reducing { 84 } else { 12 });
                    p.reducing = false;
                }
            }
            let fee = self.rules.fill_fee(book.mark, 1);
            let gap = (book.mark * self.discount / 1000).max(6 * fee + 5);
            if held > 0 {
                p.reducing |= book.mark + (gap / 4).max(3) < p.cost;
            }
            if actions.len() >= self.rules.max_actions_per_tick {
                continue;
            }
            if let Some(order) = live {
                // Cancel the unfilled remainder after even a partial fill.
                // Never put down another bid while warehousing stock.
                let cancel = match order.side {
                    Side::Buy => {
                        held > 0
                            || o.tick.saturating_sub(order.placed_tick) >= 12
                            || order.price + gap * 3 / 4 > book.mark
                    }
                    Side::Sell => p.reducing && order.price > book.mark + 2 * fee,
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
                if qty <= 0 {
                    continue;
                }
                // Avoid crossing a transient hole with the opening
                // basket. Offer the stock near VWAP if bids are thin.
                let ask = if p.reducing {
                    (book.mark - 2 * fee).max(1)
                } else {
                    p.offer
                };
                if let Some(b) = book.bids.first().filter(|b| b.price >= ask) {
                    actions.push(Action::ioc(i, Side::Sell, b.price, qty.min(b.qty)));
                } else if can_post {
                    actions.push(Action::limit(i, Side::Sell, ask, qty));
                }
                continue;
            }
            if o.tick < p.retry || !can_post {
                continue;
            }
            let price = book.mark - gap;
            // Only finance an observed dispersion of prints. A falling
            // offer queue or a sale through our limit invalidates the gap.
            if price <= 0 || book.best_ask().is_none_or(|a| a < book.mark - gap / 3) {
                continue;
            }
            let low = o.trades[i]
                .iter()
                .filter(|t| o.tick.saturating_sub(t.tick) <= 2)
                .map(|t| t.price)
                .min()
                .unwrap_or(Price::MAX);
            if low <= price || low > book.mark - gap / 4 {
                continue;
            }
            let cost = self.rules.buy_reserve_per_share(price);
            let qty = self.clip.min(cash.min(equity / 25) / cost);
            let offer = cost + fee + (gap * self.recovery / 100).max(2);
            if qty > 0 && offer <= book.mark {
                actions.push(Action::limit(i, Side::Buy, price, qty));
                cash -= qty * cost;
                p.cost = cost;
                p.offer = offer;
            }
        }
        actions
    }
}
