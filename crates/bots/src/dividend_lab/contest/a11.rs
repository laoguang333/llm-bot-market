//! A11 waits for executable quotes to cross a recent range of prints.
//! After a sustained advance, offer part of the gain to buyers when the
//! offer queue is empty. The remainder stays invested until a reversal.
use bot_api::{
    Action, BookView, Bot, Level, Observation, Price, Qty, Rules, Side, Start, Tick, Trade,
};

struct RangeBreak {
    stocks: Vec<Position>,
    rules: Rules,
    span: Tick,
    confirmations: i8,
    cooldown: Tick,
    spacing: Tick,
}

#[derive(Default)]
struct Position {
    bucket: Tick,
    current: Option<(Price, Price)>,
    previous: Option<(Price, Price)>,
    votes: i8,
    seen: Tick,
    held: Qty,
    basis: Price,
    buy_limit_cost: Price,
    target: Qty,
    trim_left: Qty,
    rearm: Tick,
    next: Tick,
}

pub(super) fn build(start: &Start) -> Box<dyn Bot> {
    let id = start.account_index;
    Box::new(RangeBreak {
        stocks: start
            .shares
            .iter()
            .zip(&start.rules.stocks)
            .map(|(&held, stock)| Position {
                held,
                target: held,
                basis: stock.initial_price,
                trim_left: held / 5,
                ..Default::default()
            })
            .collect(),
        rules: start.rules.clone(),
        span: 4 + (id * 7 % 5) as Tick,
        confirmations: 2 + (id / 5 % 2) as i8,
        cooldown: 100 + (id * 19 % 121) as Tick,
        spacing: 2 + (id % 2) as Tick,
    })
}

fn depth(levels: &[Level]) -> Qty {
    levels
        .iter()
        .take_while(|l| (l.price - levels[0].price).abs() <= 2)
        .map(|l| l.qty)
        .sum()
}

impl Position {
    fn observe(&mut self, now: Tick, span: Tick, held: Qty, book: &BookView, tape: &[Trade]) {
        let bucket = now / span;
        if now.saturating_sub(self.seen) > 4 {
            self.current = None;
            self.previous = None;
            self.votes = 0;
        }
        self.seen = now;
        if bucket != self.bucket {
            self.previous = self.current.take();
            self.bucket = bucket;
        }
        // Only IOC purchases can increase inventory. Use their fee-inclusive
        // limit as a conservative cost and ignore the post-fill snapshot.
        if held != self.held {
            if held > self.held {
                self.basis =
                    (self.held * self.basis + (held - self.held) * self.buy_limit_cost + held - 1)
                        / held;
            } else if self.target > 0 {
                let sold = self.held - held;
                self.target = (self.target - sold).max(0);
                self.trim_left = (self.trim_left - sold).max(0);
            }
            self.held = held;
            return;
        }
        // The capped tape supplies a sampled range, not an exchange bar.
        // Test only the previous completed interval, never the current one.
        for p in tape
            .iter()
            .filter(|p| p.tick / span == bucket && p.tick <= now)
        {
            let (low, high) = self.current.get_or_insert((p.price, p.price));
            *low = (*low).min(p.price);
            *high = (*high).max(p.price);
        }
        let Some((low, high)) = self.previous else {
            self.votes = 0;
            return;
        };
        let bids = depth(&book.bids);
        let asks = depth(&book.asks);
        if bids >= 2 * asks + 36 && book.best_bid().is_some_and(|p| p >= high) {
            self.votes = (self.votes.max(0) + 1).min(6);
        } else if asks >= 2 * bids + 36 && book.best_ask().is_some_and(|p| p <= low) {
            self.votes = (self.votes.min(0) - 1).max(-6);
        } else {
            self.votes -= self.votes.signum();
        }
    }
}

impl Bot for RangeBreak {
    fn on_tick(&mut self, o: &Observation) -> Vec<Action> {
        let mut cash = o.account.cash.min(o.account.buying_power).max(0);
        let mut actions = Vec::new();
        for (i, (s, book)) in self.stocks.iter_mut().zip(&o.books).enumerate() {
            s.observe(o.tick, self.span, o.account.shares[i], book, &o.trades[i]);
            if s.target > 0 && s.votes <= -self.confirmations {
                s.target = 0;
                s.rearm = o.tick.saturating_add(self.cooldown);
                s.next = o.tick;
            }
            if actions.len() >= self.rules.max_actions_per_tick {
                continue;
            }
            // At most one resting sale per stock. Wait for its cancellation
            // or fill to be reflected in the account before placing another.
            if let Some(order) = o.open_orders.iter().find(|p| p.stock == i) {
                if s.target == 0 || o.tick.saturating_sub(order.placed_tick) >= 24 {
                    actions.push(Action::Cancel {
                        order_id: order.order_id,
                    });
                }
                continue;
            }
            let Some(&bid) = book.bids.first() else {
                continue;
            };
            if o.tick < s.next {
                continue;
            }
            if s.target == 0 && s.held > 0 {
                // A lone bid can still provide an exit if near the last print.
                let qty = o.account.sellable[i].min(48).min((bid.qty + 1) / 2);
                if qty > 0 && bid.price + 4 >= book.last {
                    actions.push(Action::ioc(i, Side::Sell, bid.price, qty));
                    s.next = o.tick.saturating_add(self.spacing);
                }
                continue;
            }
            let Some(&ask) = book.asks.first() else {
                let qty = s.trim_left.min(o.account.sellable[i]).min(8);
                let fee = self.rules.fill_fee(bid.price, 1);
                let price = bid.price + 2 * fee + 1;
                if s.target == s.held
                    && qty > 0
                    && bid.price >= s.basis + (s.basis / 80).max(4)
                    && price <= 100_000_000
                    && o.open_orders.len() + actions.len() < self.rules.max_open_orders
                {
                    actions.push(Action::limit(i, Side::Sell, price, qty));
                    s.next = o.tick.saturating_add(18);
                }
                continue;
            };
            if o.tick < s.rearm
                || s.votes <= 0
                || depth(&book.bids) <= depth(&book.asks)
                || !(1..=3).contains(&(ask.price - bid.price))
            {
                continue;
            }
            let cost = self.rules.buy_reserve_per_share(ask.price);
            if s.target == 0 && s.votes >= self.confirmations {
                s.target = (o.account.equity.max(0) / 3 / cost).min(540);
                s.trim_left = s.target / 5;
            }
            let qty = (s.target - s.held)
                .min(cash / cost)
                .min(48)
                .min((ask.qty + 1) / 2);
            if qty > 0 {
                actions.push(Action::ioc(i, Side::Buy, ask.price, qty));
                cash -= cost * qty;
                s.buy_limit_cost = cost;
                s.next = o.tick.saturating_add(self.spacing);
            }
        }
        actions
    }
}
