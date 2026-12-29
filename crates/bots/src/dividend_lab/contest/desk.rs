//! Narrow interface for independent submissions. A function returns a desired
//! signed order per instrument. Balances, receipts, clocks and order handling
//! live here. No world metadata, seed, future horizon or counterparty identity.
use bot_api::{Action, Bot, Observation, Rules, Side, Start};

pub(super) type Decision = fn(&View, &mut [i64; 16]) -> (i64, i64, i64);

#[derive(Default)]
#[allow(dead_code)]
pub(super) struct View {
    pub h30: Lag,
    pub h90: Lag,
    pub h300: Lag,
    pub h900: Lag,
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

/// Changes from a real observation on this account's own clock. A zero
/// age means the account did not yet see a quote at or before the cutoff.
#[derive(Clone, Copy, Default)]
#[allow(dead_code)]
pub(super) struct Lag {
    pub age: i64,
    pub delta: i64,
    pub bps: i64,
    pub basket: i64,
    pub rank: i64,
    pub adv: i64,
}

#[derive(Default)]
struct History {
    observations: std::collections::VecDeque<(i64, [i64; 5])>,
    cursors: [usize; 4],
}

fn public_price(bid: i64, ask: i64, mark: i64) -> i64 {
    if bid > 0 && ask > bid {
        (bid + ask) / 2
    } else {
        mark
    }
}

impl History {
    fn observe(&mut self, tick: i64, now: [i64; 5]) -> [[Lag; 4]; 5] {
        let q = &mut self.observations;
        // Retain one preceding observation over any break in activity. Never
        // fill unseen ticks with updates from the exchange or another actor.
        while q.get(1).is_some_and(|p| p.0 <= tick - 900) {
            q.pop_front();
            for cursor in &mut self.cursors {
                *cursor = cursor.saturating_sub(1);
            }
        }
        let mut out = [[Lag::default(); 4]; 5];
        for (k, span) in [30, 90, 300, 900].into_iter().enumerate() {
            let cursor = &mut self.cursors[k];
            while q.get(*cursor + 1).is_some_and(|p| p.0 <= tick - span) {
                *cursor += 1;
            }
            let Some(&(seen, old)) = q.get(*cursor) else {
                continue;
            };
            if seen > tick - span {
                continue;
            }
            let bps: [i64; 5] = std::array::from_fn(|i| (now[i] - old[i]) * 10_000 / old[i].max(1));
            let basket = bps.iter().sum::<i64>() / 5;
            let adv = bps.iter().filter(|&&v| v > 0).count() as i64;
            for i in 0..5 {
                out[i][k] = Lag {
                    age: tick - seen,
                    delta: now[i] - old[i],
                    bps: bps[i],
                    basket,
                    adv,
                    rank: 1 + bps.iter().filter(|&&v| v > bps[i]).count() as i64,
                };
            }
        }
        q.push_back((tick, now));
        out
    }
}

pub(super) struct Desk {
    history: Option<History>,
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
    pub(super) fn new(start: &Start, decide: Decision, variant: i64, history: bool) -> Self {
        let prior = std::array::from_fn(|i| start.shares[i]);
        let cost: [i64; 5] =
            std::array::from_fn(|i| start.rules.stocks[i].initial_price * prior[i]);
        Self {
            history: history.then(History::default),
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
        let lags = self.history.as_mut().map(|h| {
            h.observe(
                t,
                std::array::from_fn(|i| {
                    let b = &o.books[i];
                    public_price(
                        b.bids.first().map_or(0, |z| z.price),
                        b.asks.first().map_or(0, |z| z.price),
                        b.mark,
                    )
                }),
            )
        });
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
            if let Some(lags) = &lags {
                [x.h30, x.h90, x.h300, x.h900] = lags[i];
            }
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

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn public_history_matches_only_past_personal_observations() {
        let mut h = History::default();
        let mut all = Vec::new();
        for t in (0..4_000).filter(|t| t % 113 < 43 && !(970..2100).contains(t)) {
            let now = std::array::from_fn(|i| 980 + (t * (i as i64 + 1)) % 230);
            let lags = h.observe(t, now);
            for (k, dt) in [30, 90, 300, 900].into_iter().enumerate() {
                let prior: Option<&(i64, [i64; 5])> = all.iter().rev().find(|(x, _)| *x <= t - dt);
                for i in 0..5 {
                    let l = lags[i][k];
                    if let Some((past, prices)) = prior {
                        let dif: Vec<_> = (0..5)
                            .map(|j| (now[j] - prices[j]) * 10000 / prices[j])
                            .collect();
                        assert_eq!(l.age, t - past);
                        assert_eq!(l.delta, now[i] - prices[i]);
                        assert_eq!(l.bps, dif[i]);
                        assert_eq!(l.basket, dif.iter().sum::<i64>() / 5);
                        assert_eq!(
                            l.rank,
                            1 + dif.iter().filter(|&&z| z > dif[i]).count() as i64
                        );
                        assert_eq!(l.adv, dif.iter().filter(|&&z| z > 0).count() as i64);
                    } else {
                        assert_eq!(
                            (l.age, l.delta, l.rank, l.adv, l.bps, l.basket),
                            (0, 0, 0, 0, 0, 0)
                        );
                    }
                }
            }
            all.push((t, now));
            assert!(h.observations.len() <= 902);
        }
        assert_eq!(public_price(100, 103, 98), 101);
        assert_eq!(public_price(0, 103, 98), 98);
    }
}
