//! Three independent large desks. This wrapper owns the common exchange
//! constraints and the only shared rule for exiting the competition.
//! The desks do not share data or synchronize with each other.
mod north;
mod south;
mod tide;

use super::activity::{Clock, Recorder, Sessions, Settings};
use bot_api::{Action, Bot, Observation, Qty, Rules, Side, Start, Tick, Tif};
use std::sync::Arc;

const MAX_CLIP: Qty = 40;

pub type Decision = Box<dyn FnMut(&Observation) -> Vec<Action> + Send>;

/// Signed views of *other* desks' next net purchases. Rows match FUND_NAMES,
/// columns are S1..S5. Only the runner owns the output. No desk can read it.
pub type Forecast = [[f32; 5]; 3];
pub type Reporter = Box<dyn FnMut(Tick, Forecast) + Send>;
pub const FORECAST_STRIDE: Tick = 40;
pub const FORECAST_DELAY: Tick = 5;

fn bind<D: Send + 'static>(
    mut desk: D,
    decide: fn(&mut D, &Observation) -> Vec<Action>,
    forecast: fn(&D) -> Forecast,
    reporter: Option<Reporter>,
    sessions: Sessions,
) -> Decision {
    let Some(mut emit) = reporter else {
        return Box::new(move |o| decide(&mut desk, o));
    };
    Box::new(move |o| {
        let actions = decide(&mut desk, o);
        let t = o.tick % sessions.period;
        // Skip the current five-tick candle. Never straddle a session break.
        if t.is_multiple_of(FORECAST_STRIDE)
            && t + FORECAST_DELAY + FORECAST_STRIDE <= sessions.open_ticks()
        {
            emit(o.tick, forecast(&desk));
        }
        actions
    })
}

trait Strategy: Send + 'static {
    fn plan(&mut self, o: &Observation) -> Vec<Action>;
    #[cfg(feature = "dividend-branch-audit")]
    fn fork(&self) -> Option<Self>
    where
        Self: Sized,
    {
        None
    }
}

impl Strategy for Decision {
    fn plan(&mut self, o: &Observation) -> Vec<Action> {
        self(o)
    }
}

#[cfg(feature = "dividend-branch-audit")]
mod branch;

#[cfg(feature = "dividend-branch-audit")]
pub use branch::branch_seat;

struct Fund<D> {
    clock: Clock,
    sessions: Sessions,
    end: Tick,
    exit: Tick,
    base: Vec<Qty>,
    rules: Rules,
    cursor: usize,
    decide: D,
}

pub fn seat(
    name: &str,
    start: &Start,
    timing: Settings,
    seats: &Arc<Recorder>,
    calendar: Tick,
    reporter: Option<Reporter>,
) -> Option<Box<dyn Bot>> {
    let sessions = timing.sessions?;
    let (period, closed) = (sessions.period, sessions.closed);
    let decide: Decision = match name {
        "fund_tide" => bind(
            tide::Desk::new(start, period, closed),
            tide::Desk::decide,
            tide::Desk::forecast,
            reporter,
            sessions,
        ),
        "fund_north" => bind(
            north::Desk::new(start, period, closed),
            north::Desk::decide,
            north::Desk::forecast,
            reporter,
            sessions,
        ),
        "fund_south" => bind(
            south::Desk::new(start, period, closed),
            south::Desk::decide,
            south::Desk::forecast,
            reporter,
            sessions,
        ),
        _ => return None,
    };
    with_decision(start, timing, seats, calendar, decide)
}

/// Reuse the same account, order limits, trading clock and exit when the
/// audit runner substitutes a controlled sequence of orders.
pub fn with_decision(
    start: &Start,
    timing: Settings,
    seats: &Arc<Recorder>,
    calendar: Tick,
    decide: Decision,
) -> Option<Box<dyn Bot>> {
    wrap(start, timing, seats, calendar, decide)
}

fn wrap<D: Strategy>(
    start: &Start,
    mut timing: Settings,
    seats: &Arc<Recorder>,
    calendar: Tick,
    decide: D,
) -> Option<Box<dyn Bot>> {
    let sessions = timing.sessions?;
    timing.continuous_seats = true;
    Some(Box::new(Fund {
        clock: Clock::new(start, timing, true, Arc::clone(seats)),
        sessions,
        end: open_time(sessions, calendar),
        exit: exit_ticks(sessions, calendar),
        base: start.shares.clone(),
        rules: start.rules.clone(),
        cursor: 0,
        decide,
    }))
}

// Elapsed tradable ticks. Quiet time doesn't consume the exit budget.
fn open_time(s: Sessions, tick: Tick) -> Tick {
    let open = s.open_ticks();
    tick / s.period * open + (tick % s.period).min(open)
}

pub fn exit_ticks(s: Sessions, calendar: Tick) -> Tick {
    (5 * s.open_ticks()).min(open_time(s, calendar) / 4)
}

// Never spend an unconfirmed cancellation or fill. The engine remains the
// final authority, including matching, reservation and per-fill rounding.
fn constrain(r: &Rules, o: &Observation, actions: &mut Vec<Action>) {
    let mut cancel = false;
    let mut sent = false;
    actions.retain_mut(|a| match a {
        Action::Cancel { order_id } if !cancel && !sent => {
            cancel = o.open_orders.iter().any(|x| x.order_id == *order_id);
            cancel
        }
        Action::CancelAll { stock } if !cancel && !sent => {
            cancel = o
                .open_orders
                .iter()
                .any(|x| stock.is_none_or(|s| s == x.stock));
            cancel
        }
        Action::Limit {
            stock,
            price,
            qty,
            side,
            tif,
            ..
        } if !sent => {
            if *stock >= o.books.len()
                || !(1..=100_000_000).contains(price)
                || *price % r.tick_size != 0
                || (*tif == Tif::Gtc && o.open_orders.len() >= r.max_open_orders)
                || o.open_orders.iter().any(|x| x.stock == *stock)
            {
                return false;
            }
            let free = match *side {
                Side::Buy => {
                    (o.account.cash - o.account.reserved_buy).min(o.account.buying_power)
                        / r.buy_reserve_per_share(*price)
                }
                Side::Sell => o.account.sellable[*stock],
            };
            *qty = (*qty).min(MAX_CLIP).min(free);
            sent = *qty > 0;
            sent
        }
        _ => false,
    });
}

impl<D> Fund<D> {
    // Rebuild the opening basket through the public book. A deficit is
    // never forgiven, and blocked names cannot starve the rest of the exit.
    fn unwind(&mut self, o: &Observation, left: Tick) -> Vec<Action> {
        if !o.open_orders.is_empty() {
            return vec![Action::CancelAll { stock: None }];
        }
        let total: Qty = self
            .base
            .iter()
            .zip(&o.account.shares)
            .map(|(base, held)| (base - held).abs())
            .sum();
        if total == 0 {
            return Vec::new();
        }
        let clip = (1 + 2 * total / Qty::from(left.max(1))).clamp(2, MAX_CLIP);
        for _ in 0..self.base.len() {
            let s = self.cursor;
            self.cursor = (s + 1) % self.base.len();
            let gap = self.base[s] - o.account.shares[s];
            if gap == 0 {
                continue;
            }
            let (side, levels) = if gap > 0 {
                (Side::Buy, &o.books[s].asks)
            } else {
                (Side::Sell, &o.books[s].bids)
            };
            let Some(top) = levels.first() else { continue };
            let qty = gap.abs().min(clip);
            let mut price = top.price;
            if qty > top.qty && levels.len() > 1 {
                price = levels[1].price;
            }
            if side == Side::Buy && o.account.buying_power < self.rules.buy_reserve_per_share(price)
            {
                price = top.price;
                if o.account.buying_power < self.rules.buy_reserve_per_share(price) {
                    continue;
                }
            }
            return vec![Action::ioc(s, side, price, qty)];
        }
        Vec::new()
    }
}

impl<D: Strategy> Bot for Fund<D> {
    #[cfg(feature = "dividend-branch-audit")]
    fn dividend_fork(&self) -> Option<Box<dyn Bot>> {
        Some(Box::new(Self {
            clock: self.clock.clone(),
            sessions: self.sessions,
            end: self.end,
            exit: self.exit,
            base: self.base.clone(),
            rules: self.rules.clone(),
            cursor: self.cursor,
            decide: self.decide.fork()?,
        }))
    }

    fn dividend_waiting(&mut self, tick: Tick) -> bool {
        self.clock.waiting(tick)
    }

    fn on_tick(&mut self, o: &Observation) -> Vec<Action> {
        let Some(budget) = self.clock.enter(o.tick) else {
            return Vec::new();
        };
        let left = self.end.saturating_sub(open_time(self.sessions, o.tick));
        let mut actions = if left <= self.exit {
            self.unwind(o, left)
        } else if self.clock.last_of_session(o.tick, budget) {
            vec![Action::CancelAll { stock: None }]
        } else {
            self.decide.plan(o)
        };
        constrain(&self.rules, o, &mut actions);
        self.clock
            .record(o.tick, !actions.is_empty(), actions.len() > 1);
        actions
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn common_limits_do_not_reuse_pending_cancel_or_unsettled_cash() {
        use crate::news_test_support::{observation, start};
        let mut rules = start().rules;
        rules.tick_size = 1;
        rules.min_fee_per_share = 1;
        let mut o = observation(300, true);
        o.account.cash = 1100;
        o.account.reserved_buy = 100;
        o.account.buying_power = 1000;
        o.account.sellable[0] = 100;
        let mut buy = vec![
            Action::ioc(0, Side::Buy, 100, 50),
            Action::ioc(0, Side::Sell, 100, 50),
        ];
        constrain(&rules, &o, &mut buy);
        assert_eq!(buy, [Action::ioc(0, Side::Buy, 100, 9)]);
        let mut sell = vec![Action::ioc(0, Side::Sell, 100, 50)];
        constrain(&rules, &o, &mut sell);
        assert_eq!(sell, [Action::ioc(0, Side::Sell, 100, 40)]);
        o.open_orders.push(bot_api::OpenOrder {
            stock: 0,
            order_id: 7,
            ..Default::default()
        });
        let mut replace = vec![
            Action::Cancel { order_id: 7 },
            Action::ioc(0, Side::Sell, 100, 50),
        ];
        constrain(&rules, &o, &mut replace);
        assert_eq!(replace, [Action::Cancel { order_id: 7 }]);
    }

    #[test]
    fn exit_budget_handles_breaks_and_partial_days() {
        let s = Sessions {
            period: 1200,
            closed: 240,
            limited_pct: 70,
        };
        assert_eq!(open_time(s, 1200), 960);
        assert_eq!(open_time(s, 1000), 960);
        assert_eq!(open_time(s, 1230), 990);
        assert_eq!(exit_ticks(s, 8 * 1200), 2 * 960);
        assert_eq!(exit_ticks(s, 500 * 1200), 5 * 960);
    }
}
