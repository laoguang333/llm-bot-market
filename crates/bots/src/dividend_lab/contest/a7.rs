//! A7 trades a change in which side can absorb a block. Record the cheapest
//! block offered while flat and the highest block bid while long. A reversal
//! needs the opposite side to defend that price, even in a one-sided book.
use bot_api::{Action, Bot, Level, Observation, Price, Qty, Rules, Side, Start, Tick};

struct BlockTurn {
    stocks: Vec<Position>,
    rules: Rules,
    block: Qty,
    patience: u8,
    cooldown: Tick,
    spacing: Tick,
}

struct Position {
    anchor: Option<Price>,
    votes: u8,
    last: Tick,
    held: Qty,
    target: Qty,
    rearm: Tick,
    next: Tick,
}

pub(super) fn build(start: &Start) -> Box<dyn Bot> {
    let id = start.account_index;
    Box::new(BlockTurn {
        stocks: start
            .shares
            .iter()
            .zip(&start.rules.stocks)
            .map(|(&held, stock)| Position {
                anchor: Some(stock.initial_price),
                votes: 0,
                last: 0,
                held,
                target: held,
                rearm: 0,
                next: 0,
            })
            .collect(),
        rules: start.rules.clone(),
        block: 45 + (id * 13 % 76) as Qty,
        patience: 2 + (id * 7 % 3) as u8,
        cooldown: 120 + (id * 23 % 131) as Tick,
        spacing: 2 + (id % 3) as Tick,
    })
}

// Marginal price for the hypothetical block, ignoring distant quotes.
// No actual order walks the book.
fn capacity(levels: &[Level], block: Qty) -> (Option<Price>, Qty) {
    let mut price = None;
    let mut total = 0;
    for level in levels {
        if (level.price - levels[0].price).abs() > 2 {
            break;
        }
        total += level.qty;
        if price.is_none() && total >= block {
            price = Some(level.price);
        }
    }
    (price, total)
}

impl Bot for BlockTurn {
    fn on_tick(&mut self, o: &Observation) -> Vec<Action> {
        let mut budget = o.account.cash.min(o.account.buying_power).max(0);
        let mut actions = Vec::new();
        for (i, (s, book)) in self.stocks.iter_mut().zip(&o.books).enumerate() {
            let (bid, bids) = capacity(&book.bids, self.block);
            let (ask, asks) = capacity(&book.asks, self.block);
            let held = o.account.shares[i];
            let filled = held != s.held;
            s.held = held;
            if o.tick.saturating_sub(s.last) > 4 {
                s.votes = 0;
            }
            s.last = o.tick;
            let long = s.target > 0;
            let (same, opposing, stronger) = if long {
                (bid, ask, asks > 2 * bids)
            } else {
                (ask, bid, bids > 2 * asks)
            };
            // An IOC can erase the opposing queue. Do not let its immediate
            // aftermath establish a reference price or confirm a reversal.
            if !filled {
                if let Some(p) = same {
                    let old = s.anchor.unwrap_or(p);
                    s.anchor = Some(if long { old.max(p) } else { old.min(p) });
                }
                let defended =
                    opposing
                        .zip(s.anchor)
                        .is_some_and(|(p, a)| if long { p <= a } else { p >= a });
                if defended && stronger {
                    s.votes = s.votes.saturating_add(1);
                } else {
                    s.votes = s.votes.saturating_sub(1);
                }
                if defended && stronger && s.votes >= self.patience && (long || o.tick >= s.rearm) {
                    if long {
                        s.target = 0;
                        s.rearm = o.tick.saturating_add(self.cooldown);
                    } else if let Some(p) = bid {
                        s.target =
                            (o.account.equity.max(0) / 4 / self.rules.buy_reserve_per_share(p))
                                .min(300);
                    }
                    s.anchor = opposing;
                    s.votes = 0;
                    s.next = o.tick;
                }
            }
            if o.tick < s.next || actions.len() >= self.rules.max_actions_per_tick {
                continue;
            }
            let (Some(&buy), Some(&sell)) = (book.bids.first(), book.asks.first()) else {
                continue;
            };
            if !(1..=3).contains(&(sell.price - buy.price)) {
                continue;
            }
            let cost = self.rules.buy_reserve_per_share(sell.price);
            let gap = s.target - held;
            let (side, level, available) = if gap > 0 {
                if bid.is_none() || bids <= asks || s.votes > 0 {
                    continue;
                }
                (Side::Buy, sell, budget / cost)
            } else {
                (Side::Sell, buy, o.account.sellable[i])
            };
            let qty = gap.abs().min(available).min(24).min((level.qty + 2) / 3);
            if qty > 0 {
                if side == Side::Buy {
                    budget -= cost * qty;
                }
                actions.push(Action::ioc(i, side, level.price, qty));
                s.next = o.tick.saturating_add(self.spacing);
            }
        }
        actions
    }
}
