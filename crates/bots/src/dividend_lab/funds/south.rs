//! 回澜. Trade broad pressure and rotate on two horizons. Keep today's
//! dislocation separate from the slower relative discount, and accelerate
//! only when a broad change is moving against the current basket.
use bot_api::{Action, BookView, Money, Observation, Price, Qty, Rules, Side, Start, Tick};

const CLIP: Qty = 40;

#[derive(Clone, Copy, Default)]
struct Averages {
    fast: f64,
    swing: f64,
    middle: f64,
    long: f64,
}

impl Averages {
    fn new(mark: Price) -> Self {
        let p = (mark.max(1) as f64).ln();
        Self {
            fast: p,
            swing: p,
            middle: p,
            long: p,
        }
    }

    // Log prices, with dt and all smoothing horizons in open sessions.
    fn observe(&mut self, price: f64, dt: f64) {
        let update = |v: &mut f64, h: f64| *v += (price - *v) * (dt / h).min(1.0);
        update(&mut self.fast, 0.018);
        update(&mut self.swing, 0.27);
        update(&mut self.middle, 1.25);
        update(&mut self.long, 17.0);
    }

    fn accumulate(&mut self, x: Self, w: f64) {
        self.fast += w * x.fast;
        self.swing += w * x.swing;
        self.middle += w * x.middle;
        self.long += w * x.long;
    }

    // Common moves tend to persist. Discount the older leg of the move
    // so a rally losing speed can release stock while it still has bids.
    fn pressure(&self) -> f64 {
        2.65 * (self.fast - self.swing)
            - 0.54 * (self.swing - self.middle)
            - 0.07 * (self.middle - self.long)
    }

    // Measure short and long discounts relative to the geometric index.
    // A common move leaves both stock-selection terms unchanged.
    fn rotation(&self, index: Self) -> f64 {
        let rel = self.fast - index.fast;
        let slow = (self.long - index.long - rel).clamp(-0.20, 0.20);
        let local = (self.swing - index.swing - rel).clamp(-0.075, 0.075);
        1.14 * slow + 1.26 * local
    }
}

struct Line {
    base: Qty,
    avg: Averages,
    spot: f64,
    filled: Qty,
    credit: f64,
}

impl Line {
    fn new(base: Qty, price: Price) -> Self {
        let avg = Averages::new(price);
        Self {
            base,
            avg,
            spot: avg.fast,
            filled: 0,
            credit: 0.0,
        }
    }

    // Receipts are complete. The public tape can be truncated. Debit
    // missing prints against future participation credit.
    fn allow(&mut self, printed: Qty, turn: f64) -> Qty {
        let outside = printed - self.filled;
        self.credit = (self.credit + outside as f64 * (0.35 + 0.17 * turn) - self.filled as f64)
            .min(CLIP as f64);
        self.filled = 0;
        self.credit.max(0.0) as Qty
    }
}

// Holdings, cash and cancellations are only updated by the exchange.
// Limit the sum of absolute trades needed to restore the opening basket.
struct Balance {
    free: Money,
    expansion: Money,
    buy: Qty,
    room: Qty,
}

impl Balance {
    // A reduction releases exposure. A reversal uses room for the amount
    // beyond the baseline, with deficit buybacks always separated first.
    fn limit(&self, risk: Qty, gap: Qty, sellable: Qty) -> (Qty, Money) {
        let toward = if gap.signum() != risk.signum() {
            risk.abs()
        } else {
            0
        };
        let size = (toward + self.room).min(gap.abs()).min(CLIP);
        if gap < 0 {
            (size.min(sellable), 0)
        } else if risk < 0 {
            (size.min(self.buy).min(-risk), self.free)
        } else {
            (size.min(self.buy), self.expansion)
        }
    }
}

pub(super) struct Desk {
    lines: Vec<Line>,
    rules: Rules,
    open: Tick,
    period: Tick,
    previous: Tick,
    base: Qty,
    opening_cash: Money,
}

impl Desk {
    // The released v3 desk abstains. Replace in the private entry.
    pub(super) fn forecast(&self) -> super::Forecast {
        [[0.0; 5]; 3]
    }

    pub(super) fn new(start: &Start, period: Tick, closed: Tick) -> Self {
        let lines = start
            .shares
            .iter()
            .zip(&start.rules.stocks)
            .map(|(&q, s)| Line::new(q, s.initial_price))
            .collect();
        Self {
            lines,
            rules: start.rules.clone(),
            open: period.saturating_sub(closed).max(1),
            period: period.max(1),
            previous: 0,
            base: start.shares.iter().sum(),
            opening_cash: start.cash,
        }
    }

    // Quiet ticks do not advance the filters or consume the exit allowance.
    fn open_time(&self, t: Tick) -> Tick {
        t / self.period * self.open + (t % self.period).min(self.open)
    }

    fn observe(&mut self, o: &Observation, dt: f64) -> (Averages, Balance) {
        let mut index = Averages::default();
        let weight = 1.0 / self.lines.len().max(1) as f64;
        let mut used: Qty = o.open_orders.iter().map(|x| x.remaining).sum();
        let queued: Qty = o
            .open_orders
            .iter()
            .filter(|x| x.side == Side::Buy)
            .map(|x| x.remaining)
            .sum();
        let mut buy = 3 * self.base - queued;
        let mut cover = 0;
        for x in &o.fills {
            self.lines[x.stock].filled += x.qty;
        }
        for (i, line) in self.lines.iter_mut().enumerate() {
            line.spot = (o.books[i].mark.max(1) as f64).ln();
            line.avg.observe(line.spot, dt);
            index.accumulate(line.avg, weight);
            let held = o.account.shares[i];
            buy -= held;
            used += (held - line.base).abs();
            cover += (line.base - held).max(0)
                * self.rules.buy_reserve_per_share(o.books[i].mark.max(1));
        }
        let free = (o.account.cash - o.account.reserved_buy)
            .min(o.account.buying_power)
            .max(0);
        // Keep part of the replacement cost in cash. Selling overweights
        // can fund the remaining shortfall when the book permits.
        let reserve = (cover / 2).max(o.account.equity / 25);
        // The standard 37,500-share cap needs just under eight shares per
        // open tick over the exchange exit period. Fills are never assumed.
        let room = (5 * self.base / 2).min(40 * Qty::from(self.open)) - used;
        (
            index,
            Balance {
                free,
                expansion: (free - reserve).max(0),
                buy: buy.max(0),
                room: room.max(0),
            },
        )
    }

    fn gap(
        &self,
        i: usize,
        o: &Observation,
        index: Averages,
        signal: f64,
        step_down: f64,
    ) -> (Qty, f64) {
        let line = &self.lines[i];
        let mark = o.books[i].mark.max(1);
        let held = o.account.shares[i];
        let unit =
            (0.48 * o.account.equity.max(1) as f64 / mark as f64).min(6.5 * line.base as f64);
        let fee = (self.rules.buy_reserve_per_share(mark) - mark) as f64 / mark as f64;
        // Require the price advantage to cover both fees and a buffer.
        // A sharp one-stock move defers trading into it.
        let edge = 2.65 * signal + line.avg.rotation(index);
        let cushion = 0.017 + 2.0 * fee;
        let shock = (line.spot - line.avg.fast).clamp(-0.04, 0.04);
        // A sharply extended basket can turn before the trend clock.
        // Bank part of a rally and cover shortfalls into a deep decline,
        // but leave the other side free to follow a confirmed turn.
        let stretch = index.fast - index.middle;
        let mature = ((stretch.abs() - 0.085) / 0.15).clamp(0.0, 0.75);
        let target = |v: f64| {
            let raw = (0.24 + v / 0.17).clamp(0.0, 1.0) * unit;
            let risk = raw - line.base as f64;
            let raw = if risk * stretch > 0.0 {
                raw - mature * risk
            } else {
                raw
            };
            (raw * (1.0 - step_down) + line.base as f64 * step_down).round() as Qty
        };
        let low = target(edge - cushion + 1.2 * shock.min(0.0));
        let high = target(edge + cushion + 1.2 * shock.max(0.0));
        let gap = held.clamp(low, high) - held;
        (gap, gap.abs() as f64 / unit.max(1.0))
    }

    // Accelerate a shift against existing exposure and monitor how much
    // cash would remain after restoring the initial shares at current marks.
    fn sizing(&self, o: &Observation, signal: f64) -> (f64, f64) {
        let opening: Money = self
            .lines
            .iter()
            .zip(&o.books)
            .map(|(line, b)| line.base * b.mark)
            .sum();
        let balanced = (1.5 * opening as f64)
            .min(0.62 * o.account.equity as f64)
            .max(1.0);
        let excess = o.account.gross as f64 / balanced - 1.0;
        let turn = (-excess * signal / 0.008).clamp(0.0, 1.0);
        // If less than half the original cushion is left, pull the risk
        // bands towards the opening basket while it is still affordable.
        let cushion = (o.account.equity - opening) as f64 / self.opening_cash.max(1) as f64;
        (turn, ((0.50 - cushion) / 0.25).clamp(0.0, 1.0))
    }

    pub(super) fn decide(&mut self, o: &Observation) -> Vec<Action> {
        let now = self.open_time(o.tick);
        let dt = now.saturating_sub(self.previous).max(1) as f64 / self.open as f64;
        self.previous = now;
        let (index, balance) = self.observe(o, dt);
        let signal = index.pressure().clamp(-0.045, 0.045);
        let (turn, defense) = self.sizing(o, signal);
        // The exchange reserves five open sessions or a quarter of a short
        // game. Start tapering earlier to reduce the final orders.
        let total = self.open_time(o.ticks_total);
        let left = total.saturating_sub(now);
        let exit = (5 * self.open).min(total / 4);
        let available = left.saturating_sub(exit);
        let step_down = (1.0 - available as f64 / (1.8 * self.open as f64)).clamp(defense, 1.0);
        let mut order = None;
        let mut cancel = None;
        let mut best = 0.0;
        for s in 0..self.lines.len() {
            let (gap, urgency) = self.gap(s, o, index, signal, step_down);
            let line = &mut self.lines[s];
            let rush = if gap as f64 * signal > 0.0 { turn } else { 0.0 };
            let volume = o.trades[s].iter().map(|t| t.qty).sum();
            let size = line.allow(volume, rush);
            let side = if gap > 0 { Side::Buy } else { Side::Sell };
            if let Some(x) = o.open_orders.iter().find(|x| x.stock == s) {
                if gap == 0
                    || x.side != side
                    || o.tick.saturating_sub(x.placed_tick) >= 12 - (6.0 * rush) as Tick
                {
                    cancel.get_or_insert(Action::Cancel {
                        order_id: x.order_id,
                    });
                }
                continue;
            }
            if gap == 0 || o.open_orders.len() >= self.rules.max_open_orders {
                continue;
            }
            let risk = o.account.shares[s] - line.base;
            let (qty, cash) = balance.limit(risk, gap, o.account.sellable[s]);
            let qty = qty.min(size);
            if qty <= 0 || (step_down == 0.0 && qty < 18 + (12.0 * rush) as Qty) {
                continue;
            }
            let urgency = urgency * (1.0 + 0.7 * rush);
            // On a countertrend trim, offer liquidity first. The calendar
            // and a depleted cash cushion both override this preference.
            let passive = step_down == 0.0
                && (index.fast - index.middle) * (gap.signum() as f64) < -0.085
                && gap as f64 * signal < 0.0;
            let crossing = if passive { 0.0 } else { urgency };
            if let Some((value, ticket)) = self.ticket(s, &o.books[s], side, qty, cash, crossing) {
                let priority = urgency * value;
                if priority > best {
                    best = priority;
                    order = Some(ticket);
                }
            }
        }
        cancel.into_iter().chain(order).collect()
    }

    fn ticket(
        &self,
        s: usize,
        b: &BookView,
        side: Side,
        mut qty: Qty,
        cash: Money,
        urgency: f64,
    ) -> Option<(f64, Action)> {
        let bid = b.bids.first()?;
        let ask = b.asks.first()?;
        let step = self.rules.tick_size;
        let mark = b.mark.max(1);
        let spread = ask.price - bid.price;
        if spread < step || spread > (mark / 80).max(3 * step) {
            return None;
        }
        let adjust = if spread == step { 0 } else { step };
        let (touch, maker, edge) = match side {
            Side::Buy => (ask, bid.price + adjust, mark - ask.price),
            Side::Sell => (bid, ask.price - adjust, bid.price - mark),
        };
        if edge < -(mark / 110).max(4 * step) {
            return None;
        }
        let fee = self.rules.buy_reserve_per_share(touch.price) - touch.price;
        let chase = ((urgency - 0.45) * 2.0).clamp(0.0, 1.0);
        let cross = edge >= 2 * fee
            || (urgency >= 0.16
                && edge >= -fee - (mark as f64 * 0.003 * chase) as Money
                && spread <= ((mark as f64 * (0.0025 + 0.001 * chase)) as Money).max(2 * step));
        let price = if cross { touch.price } else { maker };
        if side == Side::Buy {
            qty = qty.min(cash / self.rules.buy_reserve_per_share(price));
        }
        if qty < 1 {
            return None;
        }
        // Cross a single visible level or improve the passive quote. Use
        // the current touch to prioritize similarly urgent orders.
        let quality = (1.0 + 50.0 * edge as f64 / mark as f64).clamp(0.7, 1.4);
        let value = quality * (0.85 + 0.15 * qty as f64 / CLIP as f64);
        Some((value, Action::limit(s, side, price, qty)))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::news_test_support::{observation, start};
    use bot_api::{OpenOrder, Trade};

    fn setup() -> (Desk, Observation) {
        let mut e = start();
        e.cash = 18_000_000;
        e.shares = vec![3000; 5];
        e.rules.ticks_total = 120_000;
        e.rules.min_fee_per_share = 1;
        e.rules.trade_fee_bps = 2;
        e.rules.stocks.resize(5, e.rules.stocks[0].clone());
        for s in &mut e.rules.stocks {
            s.initial_price = 1200;
        }
        let mut o = observation(0, true);
        o.ticks_total = e.rules.ticks_total;
        o.books.resize(5, o.books[0].clone());
        o.trades.resize(5, vec![]);
        o.account.cash = e.cash;
        o.account.buying_power = e.cash;
        o.account.equity = 2 * e.cash;
        o.account.gross = e.cash;
        o.account.shares = e.shares.clone();
        o.account.sellable = e.shares.clone();
        price(&mut o, 1200);
        (Desk::new(&e, 1200, 240), o)
    }

    fn price(o: &mut Observation, p: Price) {
        for (b, t) in o.books.iter_mut().zip(&mut o.trades) {
            b.mark = p;
            b.last = p;
            b.bids[0].price = p - 1;
            b.asks[0].price = p + 1;
            *t = vec![Trade {
                aggressor: Side::Buy,
                price: p,
                qty: 150,
                tick: o.tick,
            }];
        }
    }

    #[test]
    fn timing_uses_open_sessions_and_fades_back_to_the_opening_basket() {
        let (desk, mut o) = setup();
        assert_eq!(desk.open_time(959), 959);
        assert_eq!(desk.open_time(1180), 960);
        assert_eq!(desk.open_time(1205), 965);
        let idx = desk.lines[0].avg;
        for (held, signal) in [(0, -0.05), (3000, 0.05), (15000, 0.05)] {
            o.account.shares[0] = held;
            assert_eq!(desk.gap(0, &o, idx, signal, 1.0).0, 3000 - held);
        }
    }

    #[test]
    fn a_new_rally_and_a_stalled_one_have_opposite_signs() {
        let mut ix = Averages::new(1200);
        ix.fast += 0.04;
        assert!(ix.pressure() > 0.0);
        ix.swing = ix.fast;
        assert!(ix.pressure() < 0.0);
    }

    #[test]
    fn discounts_are_relative_to_the_index() {
        let (mut desk, o) = setup();
        let common = desk.lines[1].avg;
        desk.lines[0].avg.fast -= 0.09;
        let low = desk.gap(0, &o, common, 0.0, 0.0).0;
        let alone = desk.gap(0, &o, desk.lines[0].avg, 0.0, 0.0).0;
        desk.lines[0].avg.fast += 0.18;
        let high = desk.gap(0, &o, common, 0.0, 0.0).0;
        assert!(low > alone && alone > high);
    }

    #[test]
    fn fills_consume_capacity_even_when_the_tape_is_truncated() {
        let mut line = Line::new(3000, 1200);
        assert_eq!(line.allow(200, 0.0), CLIP);
        line.filled = 23;
        assert_eq!(line.allow(23, 1.0), CLIP - 23);
        line.filled = 17;
        assert_eq!(line.allow(3, 1.0), 0);
        assert_eq!(line.allow(5, 0.0), 0);
        assert_eq!(line.allow(200, 0.0), CLIP);
    }

    #[test]
    fn increasing_the_discount_over_one_horizon_matters_at_fixed_index() {
        let i = Averages::new(1200);
        let mut lag = i;
        lag.swing += 0.05;
        assert!(lag.rotation(i) > 0.0);
        assert_eq!(lag.rotation(lag), 0.0);
        lag.long -= 0.10;
        assert!(lag.rotation(i) < 0.0);
    }

    #[test]
    fn acceleration_requires_exposure_against_the_new_direction() {
        let (d, mut o) = setup();
        o.account.gross = 0;
        assert_eq!(d.sizing(&o, -0.01).0, 0.0);
        assert!(d.sizing(&o, 0.01).0 > 0.0);
        o.account.gross = o.account.equity;
        assert_eq!(d.sizing(&o, 0.01).0, 0.0);
        assert!(d.sizing(&o, -0.01).0 > 0.0);
    }

    #[test]
    fn orders_reserve_both_limits_but_do_not_block_reductions() {
        let (mut desk, mut o) = setup();
        o.account.shares[0] += 37_480;
        o.open_orders.push(OpenOrder {
            order_id: 7,
            stock: 1,
            side: Side::Buy,
            remaining: 20,
            ..OpenOrder::default()
        });
        let (_, b) = desk.observe(&o, 1.0 / 960.0);
        assert_eq!((b.buy, b.room), (0, 0));
        assert_eq!(b.limit(0, 40, 1000).0, 0);
        assert_eq!(b.limit(0, -40, 1000).0, 0);
        assert_eq!(b.limit(90, -80, 60).0, CLIP);
        assert_eq!(b.limit(12, -80, 60).0, 12);
        assert_eq!(b.limit(90, -80, 5).0, 5);
    }

    #[test]
    fn a_large_move_can_submit_one_slice_even_while_cancelling_another() {
        for (p, side) in [(1300, Side::Buy), (1100, Side::Sell)] {
            let (mut desk, mut o) = setup();
            o.tick = 150;
            price(&mut o, p);
            o.open_orders.push(OpenOrder {
                order_id: 9,
                stock: 0,
                side: side.opposite(),
                remaining: 5,
                price: p,
                placed_tick: 100,
            });
            let actions = desk.decide(&o);
            assert!(matches!(
                actions.as_slice(),
                [
                    Action::Cancel { order_id: 9 },
                    Action::Limit { stock, side: s, qty: 1..=CLIP, .. }
                ] if *s == side && *stock != 0
            ));
        }
    }

    #[test]
    fn trading_requires_depth_and_affordable_fees() {
        let (desk, mut o) = setup();
        let price = o.books[0].asks[0].price;
        let cost = desk.rules.buy_reserve_per_share(price);
        let (_, action) = desk
            .ticket(0, &o.books[0], Side::Buy, 40, 5 * cost - 1, 2.0)
            .unwrap();
        assert!(matches!(action, Action::Limit { qty: 4, .. }));
        o.books[0].asks.clear();
        assert!(desk
            .ticket(0, &o.books[0], Side::Buy, 40, 40 * cost, 2.0)
            .is_none());
    }

    #[test]
    fn loss_limits_depend_on_cash_after_buying_back_the_opening_basket() {
        let (mut d, mut o) = setup();
        let basket: Money = o.books.iter().map(|b| b.mark * 3000).sum();
        assert_eq!(d.sizing(&o, 0.05).1, 0.0);
        o.account.equity = basket + d.opening_cash * 3 / 8;
        assert_eq!(d.sizing(&o, -0.05).1, 0.5);
        o.account.equity = basket + d.opening_cash / 4;
        assert_eq!(d.sizing(&o, 0.05).1, 1.0);
        o.tick = 120;
        o.account.shares[2] += 1000;
        o.account.cash = d.opening_cash / 4 - 1_200_000;
        o.account.buying_power = o.account.cash;
        o.account.gross = basket + 1_200_000;
        o.account.sellable[2] += 1000;
        assert!(matches!(
            d.decide(&o).as_slice(),
            [Action::Limit {
                stock: 2,
                side: Side::Sell,
                ..
            }]
        ));
    }

    #[test]
    fn extension_only_trims_the_exposed_side() {
        let (d, o) = setup();
        let index = d.lines[0].avg;
        let mut rally = index;
        rally.middle -= 0.18;
        let mut drop = index;
        drop.middle += 0.18;
        let gap = |idx: Averages, signal: f64| d.gap(0, &o, idx, signal, 0.0).0;
        assert!(gap(rally, 0.04) < gap(index, 0.04));
        assert_eq!(gap(rally, -0.04), gap(index, -0.04));
        assert!(gap(drop, -0.04) > gap(index, -0.04));
        assert_eq!(gap(drop, 0.04), gap(index, 0.04));
    }

    #[test]
    fn replacement_cash_cannot_fund_new_overweights() {
        let b = Balance {
            buy: 1000,
            room: 1000,
            free: 6000,
            expansion: 0,
        };
        assert_eq!(b.limit(-5, 80, 0), (5, 6000));
        assert_eq!(b.limit(0, 80, 0), (CLIP, 0));
        assert_eq!(b.limit(5, 80, 0), (CLIP, 0));
    }

    #[test]
    fn any_name_can_be_the_only_liquid_stock() {
        for slot in 0..5 {
            let (mut d, mut o) = setup();
            o.tick = 100;
            price(&mut o, 1280);
            for (s, trades) in o.trades.iter_mut().enumerate() {
                if s != slot {
                    trades.clear();
                }
            }
            let actions = d.decide(&o);
            assert!(matches!(
                actions.as_slice(),
                [Action::Limit { stock, side: Side::Buy, qty: 1..=CLIP, .. }] if *stock == slot
            ));
        }
    }
}
