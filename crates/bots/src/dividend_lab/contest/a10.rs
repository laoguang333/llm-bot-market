//! A10 looks for passive absorption. When market sellers repeatedly hit
//! a large bid and it still stands, buy from the next available offer.
//! Reverse the test for supply. A retreat invalidates the tested price.
use bot_api::{Action, Bot, Level, Observation, Price, Qty, Rules, Side, Start, Tick, Trade};

struct Absorption {
    stocks: Vec<Position>,
    rules: Rules,
    threshold: Qty,
    cooldown: Tick,
    spacing: Tick,
}

#[derive(Default)]
struct Position {
    test: Option<Test>,
    seen: Tick,
    held: Qty,
    target: Qty,
    next: Tick,
    rearm: Tick,
}

struct Test {
    side: Side,
    price: Price,
    volume: Qty,
    batches: u8,
    last: Tick,
}

pub(super) fn build(start: &Start) -> Box<dyn Bot> {
    let id = start.account_index;
    Box::new(Absorption {
        stocks: start
            .shares
            .iter()
            .map(|&held| Position {
                held,
                target: held,
                ..Default::default()
            })
            .collect(),
        rules: start.rules.clone(),
        threshold: 22 + (id * 13 % 47) as Qty,
        cooldown: 160 + (id * 23 % 127) as Tick,
        spacing: 2 + (id * 7 % 3) as Tick,
    })
}

fn nearby(levels: &[Level]) -> Qty {
    levels
        .iter()
        .take_while(|l| (l.price - levels[0].price).abs() <= 2)
        .map(|l| l.qty)
        .sum()
}

fn holds(side: Side, quote: Price, tested: Price) -> bool {
    match side {
        Side::Buy => quote >= tested,
        Side::Sell => quote <= tested,
    }
}

impl Position {
    fn observe(
        &mut self,
        now: Tick,
        held: Qty,
        strong: Option<(Side, Price)>,
        tape: &[Trade],
        threshold: Qty,
    ) -> Option<Side> {
        if now.saturating_sub(self.seen) > 4 {
            self.test = None;
        }
        self.seen = now;
        // Skip both the depleted book and the tape containing our own IOC.
        if self.held != held {
            self.held = held;
            return None;
        }
        let Some((side, quote)) = strong else {
            self.test = None;
            return None;
        };
        let test = self.test.take().filter(|t| {
            t.side == side && holds(side, quote, t.price) && now.saturating_sub(t.last) <= 3
        });
        let t = self.test.insert(test.unwrap_or(Test {
            side,
            price: quote,
            volume: 0,
            batches: 0,
            last: now,
        }));
        // The tape is capped. Count only observed aggressors that hit
        // the strong side and whose execution price it still defends.
        let volume: Qty = tape
            .iter()
            .filter(|p| {
                p.aggressor != side
                    && now.saturating_sub(p.tick) <= 3
                    && holds(side, quote, p.price)
            })
            .map(|p| p.qty)
            .sum();
        if volume > 0 {
            t.price = quote;
            t.last = now;
            t.batches = t.batches.saturating_add(1);
            t.volume = (t.volume + volume.min(threshold)).min(threshold);
        }
        (t.batches >= 2 && t.volume >= threshold).then_some(side)
    }
}

impl Bot for Absorption {
    fn on_tick(&mut self, o: &Observation) -> Vec<Action> {
        let mut cash = o.account.cash.min(o.account.buying_power).max(0);
        let mut actions = Vec::new();
        for (i, (s, book)) in self.stocks.iter_mut().zip(&o.books).enumerate() {
            let bids = nearby(&book.bids);
            let asks = nearby(&book.asks);
            let strong = if bids >= 2 * asks + 40 {
                book.best_bid().map(|p| (Side::Buy, p))
            } else if asks >= 2 * bids + 40 {
                book.best_ask().map(|p| (Side::Sell, p))
            } else {
                None
            };
            let signal = s.observe(
                o.tick,
                o.account.shares[i],
                strong,
                &o.trades[i],
                self.threshold,
            );
            if s.target > 0 && signal == Some(Side::Sell) {
                s.target = 0;
                s.next = o.tick;
                s.rearm = o.tick.saturating_add(self.cooldown);
            }
            if o.tick < s.next || actions.len() >= self.rules.max_actions_per_tick {
                continue;
            }
            let (Some(&bid), Some(&ask)) = (book.bids.first(), book.asks.first()) else {
                continue;
            };
            if !(1..=3).contains(&(ask.price - bid.price)) {
                continue;
            }
            let cost = self.rules.buy_reserve_per_share(ask.price);
            if s.target == 0 && o.tick >= s.rearm && signal == Some(Side::Buy) {
                s.target = (o.account.equity.max(0) / 4 / cost).min(350);
            }
            let gap = s.target - s.held;
            let (side, level, available) = if gap > 0 {
                if signal != Some(Side::Buy) {
                    continue;
                }
                (Side::Buy, ask, cash / cost)
            } else {
                (Side::Sell, bid, o.account.sellable[i])
            };
            let qty = gap.abs().min(available).min(32).min((level.qty + 1) / 2);
            if qty > 0 {
                if side == Side::Buy {
                    cash -= cost * qty;
                }
                actions.push(Action::ioc(i, side, level.price, qty));
                s.next = o.tick.saturating_add(self.spacing);
            }
        }
        actions
    }
}
