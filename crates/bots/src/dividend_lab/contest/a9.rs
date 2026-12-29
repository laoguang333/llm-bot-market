//! A9 watches the cost basis of recent public prints. A strong bid that
//! would let recent buyers get out at or above their average execution
//! price signals support. A strong offer below that basis signals supply.
use bot_api::{Action, BookView, Bot, Level, Observation, Qty, Rules, Side, Start, Tick, Trade};

struct Acceptance {
    stocks: Vec<Position>,
    rules: Rules,
    confirmations: i8,
    cooldown: Tick,
    interval: Tick,
}

#[derive(Default)]
struct Position {
    value: f64,
    volume: f64,
    seen: Tick,
    printed: Tick,
    votes: i8,
    held: Qty,
    target: Qty,
    rearm: Tick,
    next: Tick,
}

pub(super) fn build(start: &Start) -> Box<dyn Bot> {
    let id = start.account_index;
    Box::new(Acceptance {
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
        confirmations: 2 + (id * 7 % 3) as i8,
        cooldown: 160 + (id * 19 % 121) as Tick,
        interval: 2 + (id / 3 % 3) as Tick,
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
    fn observe(&mut self, tick: Tick, held: Qty, book: &BookView, tape: &[Trade]) {
        let elapsed = tick.saturating_sub(self.seen);
        self.seen = tick;
        if elapsed > 4 || tick.saturating_sub(self.printed) > 10 {
            self.value = 0.0;
            self.volume = 0.0;
            self.votes = 0;
        }
        // The capped tape can include our IOC. Ignore both it and the
        // depleted book until another observation arrives.
        if self.held != held {
            self.held = held;
            return;
        }
        let bids = depth(&book.bids);
        let asks = depth(&book.asks);
        let direction = if self.volume == 0.0 {
            0
        } else if bids >= 2 * asks + 40
            && book
                .best_bid()
                .is_some_and(|p| p as f64 * self.volume >= self.value)
        {
            1
        } else if asks >= 2 * bids + 40
            && book
                .best_ask()
                .is_some_and(|p| p as f64 * self.volume <= self.value)
        {
            -1
        } else {
            0
        };
        if direction == 0 {
            self.votes -= self.votes.signum();
        } else {
            self.votes = direction * ((self.votes * direction).max(0) + 1).min(6);
        }
        // Test the previous basis first, then incorporate the new batch.
        let decay = 9.0 / (9.0 + elapsed as f64);
        self.value *= decay;
        self.volume *= decay;
        for trade in tape.iter().filter(|t| tick.saturating_sub(t.tick) <= 4) {
            self.value += trade.price as f64 * trade.qty as f64;
            self.volume += trade.qty as f64;
            self.printed = tick;
        }
    }
}

impl Bot for Acceptance {
    fn on_tick(&mut self, o: &Observation) -> Vec<Action> {
        let mut cash = o.account.cash.min(o.account.buying_power).max(0);
        let mut actions = Vec::new();
        for (i, (s, book)) in self.stocks.iter_mut().zip(&o.books).enumerate() {
            s.observe(o.tick, o.account.shares[i], book, &o.trades[i]);
            if s.target > 0 && s.votes <= -self.confirmations {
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
            if s.target == 0 && o.tick >= s.rearm && s.votes >= self.confirmations {
                s.target = (o.account.equity.max(0) / 4 / cost).min(350);
            }
            let gap = s.target - s.held;
            let (side, level, available) = if gap > 0 {
                if s.votes <= 0 || depth(&book.bids) <= depth(&book.asks) {
                    continue;
                }
                (Side::Buy, ask, cash / cost)
            } else {
                (Side::Sell, bid, o.account.sellable[i])
            };
            let qty = gap.abs().min(available).min(30).min((level.qty + 1) / 2);
            if qty > 0 {
                if side == Side::Buy {
                    cash -= cost * qty;
                }
                actions.push(Action::ioc(i, side, level.price, qty));
                s.next = o.tick.saturating_add(self.interval);
            }
        }
        actions
    }
}
