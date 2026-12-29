//! Narrow interface for independent submissions. A function returns a desired
//! signed order per instrument. Balances, receipts, clocks and order handling
//! live here. No world metadata, seed, future horizon or counterparty identity.
use bot_api::{Action, Bot, Observation, Rules, Side, Start};

pub(super) type Decision = fn(&View, &mut [i64; 16]) -> (i64, i64, i64);

#[derive(Default)]
#[allow(dead_code)]
pub(super) struct View {
    pub t: i64,
    pub stock: i64,
    pub id: i64,
    pub mark: i64,
    pub last: i64,
    pub bid: i64,
    pub ask: i64,
    pub bq: i64,
    pub aq: i64,
    pub b2: i64,
    pub a2: i64,
    pub low: i64,
    pub high: i64,
    pub vwap: i64,
    pub buy: i64,
    pub sell: i64,
    pub pos: i64,
    pub basis: i64,
    pub held: i64,
    pub cash: i64,
    pub equity: i64,
    pub initial: i64,
    pub live: i64,
    pub px: i64,
    pub age: i64,
    pub fee: i64,
    pub variant: i64,
}

pub(super) struct Desk {
    rules: Rules,
    id: i64,
    variant: i64,
    initial: i64,
    cost: [i64; 5],
    held_since: [i64; 5],
    prior: [i64; 5],
    memory: [[i64; 16]; 5],
    decide: Decision,
}

impl Desk {
    pub(super) fn new(start: &Start, decide: Decision, variant: i64) -> Self {
        let prior = std::array::from_fn(|i| start.shares[i]);
        let cost: [i64; 5] =
            std::array::from_fn(|i| start.rules.stocks[i].initial_price * prior[i]);
        Self {
            rules: start.rules.clone(),
            id: start.account_index as i64,
            initial: start.cash + cost.iter().sum::<i64>(),
            cost,
            prior,
            held_since: [0; 5],
            memory: [[0; 16]; 5],
            decide,
            variant,
        }
    }
}

impl Bot for Desk {
    fn on_tick(&mut self, o: &Observation) -> Vec<Action> {
        let t = i64::from(o.tick);
        let mut actions = vec![];
        let mut cash = o
            .account
            .buying_power
            .min(o.account.cash - o.account.reserved_buy)
            .max(0);
        let mut slots = self
            .rules
            .max_open_orders
            .saturating_sub(o.open_orders.len());
        for (i, book) in o.books.iter().enumerate() {
            let pos = o.account.shares[i];
            // Only one live order per stock. Changes since the previous active
            // decision have a single sign. Use the reconciled shares even when
            // an inactive account has missed some fill notifications.
            if pos > self.prior[i] {
                let mut added = pos - self.prior[i];
                if self.prior[i] == 0 {
                    self.held_since[i] = t;
                }
                for f in o
                    .fills
                    .iter()
                    .filter(|f| f.stock == i && f.side == Side::Buy)
                {
                    let q = f.qty.min(added);
                    if q > 0 {
                        self.cost[i] += q * f.price + self.rules.fill_fee(f.price, q);
                        added -= q;
                    }
                }
                self.cost[i] += added * (book.mark + self.rules.fill_fee(book.mark, 1));
            } else if pos < self.prior[i] {
                self.cost[i] = self.cost[i] * pos / self.prior[i];
            }
            self.prior[i] = pos;
            let live = o.open_orders.iter().find(|z| z.stock == i);
            let mut x = View {
                t,
                stock: i as i64,
                id: self.id,
                variant: self.variant,
                mark: book.mark,
                last: book.last,
                bid: book.bids.first().map_or(0, |l| l.price),
                ask: book.asks.first().map_or(0, |l| l.price),
                bq: book.bids.first().map_or(0, |l| l.qty),
                aq: book.asks.first().map_or(0, |l| l.qty),
                b2: book.bids.get(1).map_or(0, |l| l.qty),
                a2: book.asks.get(1).map_or(0, |l| l.qty),
                pos,
                basis: (self.cost[i] + pos - 1) / pos.max(1),
                held: if pos > 0 { t - self.held_since[i] } else { 0 },
                cash,
                equity: o.account.equity,
                initial: self.initial,
                live: live.map_or(0, |l| {
                    if l.side == Side::Buy {
                        l.remaining
                    } else {
                        -l.remaining
                    }
                }),
                px: live.map_or(0, |l| l.price),
                age: live.map_or(0, |l| t - i64::from(l.placed_tick)),
                fee: self.rules.fill_fee(book.mark, 1),
                ..Default::default()
            };
            for trade in &o.trades[i] {
                x.low = if x.low == 0 {
                    trade.price
                } else {
                    x.low.min(trade.price)
                };
                x.high = x.high.max(trade.price);
                x.vwap += trade.price * trade.qty;
                if trade.aggressor == Side::Buy {
                    x.buy += trade.qty;
                } else {
                    x.sell += trade.qty;
                }
            }
            x.vwap /= (x.buy + x.sell).max(1);
            let (signed, price, ttl) = (self.decide)(&x, &mut self.memory[i]);
            if actions.len() >= self.rules.max_actions_per_tick {
                continue;
            }
            if let Some(z) = live {
                if ttl >= 0 && (x.live.signum() != signed.signum() || x.px != price || x.age >= ttl)
                {
                    actions.push(Action::Cancel {
                        order_id: z.order_id,
                    });
                }
                continue;
            }
            if signed == 0
                || ttl < 0
                || !(1..=100_000_000).contains(&price)
                || (ttl > 0 && slots == 0)
            {
                continue;
            }
            let (side, qty) = if signed > 0 {
                let reserve = self.rules.buy_reserve_per_share(price);
                let q = signed.min(cash / reserve);
                cash -= q * reserve;
                (Side::Buy, q)
            } else {
                (
                    Side::Sell,
                    signed.saturating_abs().min(o.account.sellable[i]),
                )
            };
            if qty > 0 {
                actions.push(if ttl == 0 {
                    Action::ioc(i, side, price, qty)
                } else {
                    slots -= 1;
                    Action::limit(i, side, price, qty)
                });
            }
        }
        actions
    }
}
