//! 潮汐 — trade the common move, rotate towards laggards and trim crowded swings.
//! Both the signal clock and the volume budget advance from public observations.
use bot_api::{Action, BookView, Money, Observation, Qty, Rules, Side, Start, Tick};

const N: usize = 5;
const CLIP: Qty = 40;
// EMA time constants expressed in open ticks of a 960-tick session.
const SPEEDS: [f64; 8] = [12., 48., 120., 300., 760., 1800., 6400., 20000.];
type References = [f64; 8];

struct Line {
    refs: References,
    base: Qty,
    credit: f64,
    daily: f64,
}

impl Line {
    fn new(base: Qty, price: Money) -> Self {
        Self {
            refs: [(price.max(1) as f64).ln(); 8],
            base,
            credit: 0.,
            daily: base as f64 * 10.,
        }
    }

    fn observe(&mut self, book: &BookView, rates: &References, external: Qty, elapsed: f64) {
        let mark = book.mark.max(1) as f64;
        let mid = match (book.best_bid(), book.best_ask()) {
            (Some(b), Some(a)) if b < a => (a + b) as f64 * 0.5,
            _ => mark,
        };
        // An isolated quote can only move the input a quarter percent.
        let price = (0.75 * mark + 0.25 * mid.clamp(0.99 * mark, 1.01 * mark)).ln();
        for (avg, k) in self.refs.iter_mut().zip(rates) {
            *avg += (price - *avg) * k;
        }
        self.daily += (external as f64 - self.daily * elapsed) / (2. + elapsed);
        // Public prints may be truncated. Do not carry a day's quota into a quiet book.
        self.credit = (self.credit + 0.42 * external as f64).clamp(-80., 85.);
    }

    fn signal(&self, avg: References, direction: f64, capital: Money, mark: Money) -> Signal {
        let r: References = std::array::from_fn(|j| self.refs[j] - avg[j]);
        let premium = r[0] - 0.40 * r[6] - 0.60 * r[7];
        let pulse = (r[0] - r[1]) - 0.42 * (r[1] - r[2]) - 0.25 * (r[2] - r[3]);
        let score =
            direction - 0.45 * premium.clamp(-0.19, 0.19) + 0.9 * pulse.clamp(-0.010, 0.010);
        // Keep single-name size below both recent turnover and the risk budget.
        let capacity = (0.50 * capital.max(0) as f64 / mark.max(1) as f64)
            .min(0.85 * self.daily)
            .min(8. * self.base as f64) as Qty;
        Signal {
            score,
            pulse,
            capacity,
        }
    }
}

// Forecast a move over the time needed to turn a large position. The opening coefficients describe
// a typical market wave; they are updated from realized index movements only.
// No daily close, other account, or future dividend is needed.
const WIDTH: usize = 7;
type Features = [f64; WIDTH];
const UNITS: Features = [0.008, 0.014, 0.028, 0.045, 0.04, 0.043, 0.052];

fn sample(avg: References) -> Features {
    std::array::from_fn(|j| ((avg[j] - avg[j + 1]) / UNITS[j]).clamp(-4., 4.))
}

fn dot(v: Features, w: Features) -> f64 {
    v.iter().zip(w).map(|(x, y)| x * y).sum()
}

struct Wave {
    weights: Features,
    inverse: [Features; WIDTH],
    pending: std::collections::VecDeque<(Tick, f64, Features)>,
    horizon: Tick,
    stride: Tick,
    next: Tick,
}

impl Wave {
    fn new(open: Tick) -> Self {
        let forecast = [2.35, -1.85, 0.85, 0.70, -4.55, 0.78, 0.];
        Self {
            weights: std::array::from_fn(|j| forecast[j] * UNITS[j]),
            inverse: std::array::from_fn(|i| {
                std::array::from_fn(|j| if i == j { 1. / 32. } else { 0. })
            }),
            pending: std::collections::VecDeque::with_capacity(39),
            horizon: open + open / 2,
            stride: (open / 24).max(1),
            next: 0,
        }
    }

    fn train(&mut self, x: Features, y: f64) {
        let estimate = dot(self.weights, x);
        let residual = (y - estimate).clamp(-0.18, 0.18);
        let column: Features = self.inverse.map(|row| dot(row, x));
        let discount = 0.997;
        let denom = discount + dot(column, x).max(0.);
        let mut largest = 0.0_f64;
        for i in 0..WIDTH {
            let gain = column[i] / denom;
            self.weights[i] += gain * residual;
            for (v, z) in self.inverse[i].iter_mut().zip(column) {
                *v = (*v - gain * z) / discount;
            }
            largest = largest.max(self.inverse[i][i]);
        }
        // Limit uncertainty during flat periods without clipping individual
        // correlations in a positive definite covariance matrix.
        if largest > 0.40 {
            for v in self.inverse.iter_mut().flatten() {
                *v *= 0.40 / largest;
            }
        }
    }

    fn update(&mut self, t: Tick, avg: References) -> f64 {
        let x = sample(avg);
        if t >= self.next {
            self.next = t + self.stride;
            while let Some(&(due, price, features)) = self.pending.front() {
                if due > t {
                    break;
                }
                self.pending.pop_front();
                if t - due < self.stride {
                    self.train(features, avg[0] - price);
                }
            }
            self.pending.push_back((t + self.horizon, avg[0], x));
        }
        let impulse =
            1.25 * (avg[0] - avg[1]) + 1.65 * (avg[1] - avg[2]) + 0.70 * (avg[2] - avg[3]);
        (1.6 * dot(self.weights, x) + 1.65 * impulse).clamp(-0.32, 0.32)
    }
}

struct Signal {
    score: f64,
    pulse: f64,
    capacity: Qty,
}

impl Signal {
    fn weight(score: f64) -> f64 {
        (score / 0.115).clamp(0., 1.)
    }

    fn gap(&self, base: Qty, risk: Qty, scale: f64, fee: f64) -> Qty {
        let upper = (self.capacity as f64 * scale) as Qty;
        let target = |score: f64| {
            if score > 0. {
                (upper as f64 * Self::weight(score)).round() as Qty
            } else {
                (base as f64 * (score / 0.070).max(-1.)).round() as Qty
            }
        };
        // Require a move beyond fees on both legs before rebalancing again.
        let band = 0.022 + 2. * fee;
        risk.clamp(target(self.score - band), target(self.score + band)) - risk
    }
}

struct Budget {
    free: Money,
    expansion: Money,
    room: Qty,
}

impl Budget {
    fn clip(&self, risk: Qty, gap: Qty, credit: f64) -> Qty {
        // An order can always reduce the deviation from the opening basket.
        // A pending cancellation never releases room or cash.
        let toward = if gap.signum() != risk.signum() {
            risk.abs()
        } else {
            0
        };
        gap.abs()
            .min(CLIP)
            .min(credit as Qty)
            .min(self.room + toward)
    }
}

pub(super) struct Desk {
    wave: Wave,
    period: Tick,
    open: Tick,
    last: Tick,
    rates: References,
    lines: [Line; N],
    rules: Rules,
    reserve: Money,
    limit: Qty,
}

impl Desk {
    // The released v3 desk abstains. Replace in the private entry.
    pub(super) fn forecast(&self) -> super::Forecast {
        [[0.0; 5]; 3]
    }

    pub(super) fn new(start: &Start, period: Tick, closed: Tick) -> Self {
        let open = period - closed;
        // In a full five-day unwind this budget needs at most 8.8 shares
        // per open tick on average. Executability still depends on the book.
        let limit = (3 * start.shares.iter().sum::<Qty>()).min(44 * Qty::from(open));
        Self {
            wave: Wave::new(open),
            period,
            open,
            last: 0,
            limit,
            rates: SPEEDS.map(|n| 1. / (1. + open as f64 * n / 960.)),
            lines: std::array::from_fn(|i| {
                Line::new(start.shares[i], start.rules.stocks[i].initial_price)
            }),
            rules: start.rules.clone(),
            reserve: start.cash / 10,
        }
    }

    fn observe(&mut self, o: &Observation) -> (References, Money, Budget) {
        let now = o.tick / self.period * self.open + (o.tick % self.period).min(self.open);
        let dt = now.saturating_sub(self.last).max(1);
        self.last = now;
        let rates = if dt == 1 {
            self.rates
        } else {
            self.rates.map(|a| 1. - (1. - a).powf(dt as f64))
        };
        let mut own = [0; N];
        for f in &o.fills {
            own[f.stock] += f.qty;
            self.lines[f.stock].credit -= f.qty as f64;
        }

        let mut avg = [0.; 8];
        let mut capital = o.account.cash;
        let mut cover = 0;
        let mut used: Qty = o.open_orders.iter().map(|x| x.remaining).sum();
        for (s, line) in self.lines.iter_mut().enumerate() {
            let book = &o.books[s];
            let traded: Qty = o.trades[s].iter().map(|f| f.qty).sum();
            line.observe(
                book,
                &rates,
                (traded - own[s]).max(0),
                dt as f64 / self.open as f64,
            );
            for (x, r) in avg.iter_mut().zip(line.refs) {
                *x += r / N as f64;
            }
            let risk = o.account.shares[s] - line.base;
            used += risk.abs();
            capital += risk * book.mark;
            if risk < 0 {
                cover -= risk * self.rules.buy_reserve_per_share(book.mark);
            }
        }
        let free = (o.account.cash - o.account.reserved_buy).min(o.account.buying_power);
        let budget = Budget {
            free,
            expansion: free - self.reserve - cover,
            room: (self.limit - used).max(0),
        };
        (avg, capital, budget)
    }

    fn quote(
        &self,
        o: &Observation,
        s: usize,
        gap: Qty,
        signal: &Signal,
        budget: &Budget,
    ) -> Option<(f64, Action)> {
        let line = &self.lines[s];
        let risk = o.account.shares[s] - line.base;
        let mut qty = budget.clip(risk, gap, line.credit);
        if qty < 6 {
            return None;
        }
        let book = &o.books[s];
        let (bid, ask) = (book.bids.first()?, book.asks.first()?);
        let mark = book.mark.max(1);
        let tick = self.rules.tick_size;
        if ask.price <= bid.price || ask.price - bid.price > (mark / 70).max(4 * tick) {
            return None;
        }
        let (side, sign, touch, passive) = if gap > 0 {
            (Side::Buy, 1., ask, (bid.price + tick).min(ask.price - tick))
        } else {
            (
                Side::Sell,
                -1.,
                bid,
                (ask.price - tick).max(bid.price + tick),
            )
        };
        let urgency = (gap.abs() as f64 / line.base.max(1) as f64).min(3.);
        let pulse = (signal.pulse * sign).clamp(-0.012, 0.012);
        let cost = sign * (touch.price - mark) as f64 / mark as f64;
        // Cross a single level when waiting is costly. Any remainder queues there.
        let cross =
            urgency > 0.35 && cost < (0.001 + 0.002 * urgency + 0.40 * pulse).clamp(-0.001, 0.004);
        let price = if cross { touch.price } else { passive };
        if side == Side::Buy {
            let cash = if risk < 0 {
                budget.free
            } else {
                budget.expansion
            };
            qty = qty.min(cash / self.rules.buy_reserve_per_share(price));
            if risk < 0 {
                qty = qty.min(-risk);
            }
        } else {
            qty = qty.min(o.account.sellable[s]);
        }
        if qty <= 0 || sign * (price - mark) as f64 > mark as f64 * 0.009 {
            return None;
        }
        let edge = (sign * signal.score).clamp(-0.08, 0.40);
        let immediate = if cross {
            qty.min(touch.qty) as f64 / CLIP as f64
        } else {
            0.
        };
        let reducing = risk != 0 && risk.signum() != gap.signum();
        let priority = 0.60 * urgency.sqrt() + 47. * pulse - 26. * cost
            + 1.8 * edge
            + 0.38 * (qty as f64 / CLIP as f64)
            + 0.21 * immediate
            + 0.36 * (line.refs[1] - line.refs[6]).clamp(-0.12, 0.12)
            + if reducing { 0.26 } else { 0. };
        Some((priority, Action::limit(s, side, price, qty)))
    }

    pub(super) fn decide(&mut self, o: &Observation) -> Vec<Action> {
        let (avg, capital, budget) = self.observe(o);
        if self.last < self.open / 32 {
            return Vec::new();
        }
        let bias = self.wave.update(self.last, avg);
        let signals: [Signal; N] =
            std::array::from_fn(|s| self.lines[s].signal(avg, bias, capital, o.books[s].mark));
        let mut desired = 0.;
        let mut shares = 0.;
        for (v, b) in signals.iter().zip(&o.books) {
            let q = Signal::weight(v.score) * v.capacity as f64;
            desired += q * b.mark as f64;
            shares += q;
        }
        let scale = ((capital - self.reserve).max(0) as f64 / desired.max(1.))
            .min(self.limit as f64 / shares.max(1.))
            .min(1.);
        let mut best = None;
        let mut cancel = None;
        let mut priority = 0.;
        for (s, signal) in signals.iter().enumerate() {
            let base = self.lines[s].base;
            let risk = o.account.shares[s] - base;
            let mark = o.books[s].mark.max(1);
            let fee = (self.rules.buy_reserve_per_share(mark) - mark) as f64 / mark as f64;
            let gap = signal.gap(base, risk, scale, fee);
            if let Some(order) = o.open_orders.iter().find(|x| x.stock == s) {
                if gap == 0
                    || (gap > 0) != (order.side == Side::Buy)
                    || o.tick.saturating_sub(order.placed_tick) >= 5
                    || (order.price - mark).abs() * 1000 > 8 * mark
                {
                    cancel.get_or_insert(Action::Cancel {
                        order_id: order.order_id,
                    });
                }
                continue;
            }
            if let Some((score, order)) = self.quote(o, s, gap, signal, &budget) {
                if score > priority {
                    priority = score;
                    best = Some(order);
                }
            }
        }
        cancel.into_iter().chain(best).collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::news_test_support::{observation, start};

    fn setup() -> (Desk, Observation) {
        let mut entry = start();
        entry.rules.stocks.resize(N, entry.rules.stocks[0].clone());
        for stock in &mut entry.rules.stocks {
            stock.initial_price = 1200;
        }
        entry.cash = 18_000_000;
        entry.shares = vec![3000; N];
        entry.rules.min_fee_per_share = 1;
        let mut o = observation(0, true);
        o.books.resize(N, o.books[0].clone());
        o.trades.resize(N, o.trades[0].clone());
        o.account.shares = entry.shares.clone();
        o.account.sellable = entry.shares.clone();
        o.account.cash = entry.cash;
        o.account.buying_power = entry.cash;
        (Desk::new(&entry, 1200, 240), o)
    }

    fn set_prices(o: &mut Observation, tick: Tick, price: Money) {
        o.tick = tick;
        for (b, t) in o.books.iter_mut().zip(&mut o.trades) {
            b.bids[0].price = price - 1;
            b.asks[0].price = price + 1;
            b.mark = price;
            b.last = price;
            t[0].price = price;
            t[0].tick = tick;
            t[0].qty = 70;
        }
    }

    #[test]
    fn follows_a_broad_turn_in_both_directions() {
        let (mut desk, mut o) = setup();
        for t in 0..60 {
            set_prices(&mut o, t, 1200);
            assert!(desk.decide(&o).is_empty());
        }
        for (tick, price, expected) in [(100, 1250, Side::Buy), (195, 1170, Side::Sell)] {
            set_prices(&mut o, tick, price);
            let actions = desk.decide(&o);
            assert!(
                matches!(actions.as_slice(),[Action::Limit{side,qty:1..=CLIP,..}] if *side==expected)
            );
        }
    }

    #[test]
    fn a_missing_stock_is_covered_before_new_risk() {
        let (mut desk, mut o) = setup();
        o.account.cash = desk.reserve + 50_000;
        o.account.shares[0] -= 300;
        set_prices(&mut o, 100, 1250);
        o.books[0].asks.clear();
        assert!(desk.decide(&o).is_empty());
        o.books[0].asks = o.books[1].asks.clone();
        set_prices(&mut o, 101, 1250);
        assert!(matches!(
            desk.decide(&o).as_slice(),
            [Action::Limit {
                stock: 0,
                side: Side::Buy,
                ..
            }]
        ));
    }

    #[test]
    fn own_fills_do_not_refill_the_participation_budget() {
        let (mut desk, mut o) = setup();
        set_prices(&mut o, 100, 1250);
        o.trades.iter_mut().for_each(Vec::clear);
        o.trades[0].push(bot_api::Trade {
            tick: 100,
            price: 1250,
            qty: 22,
            aggressor: Side::Buy,
        });
        o.fills.push(bot_api::Fill {
            order_id: 4,
            stock: 0,
            side: Side::Buy,
            price: 1250,
            qty: 22,
            fee: 22,
            maker: false,
            tick: 100,
        });
        assert!(desk.decide(&o).is_empty());
        assert_eq!(desk.lines[0].credit, -22.);
    }

    #[test]
    fn outstanding_orders_consume_exit_capacity_but_do_not_block_reductions() {
        let (mut desk, mut o) = setup();
        set_prices(&mut o, 40, 1200);
        o.account.shares[0] += desk.limit - 20;
        o.open_orders.push(bot_api::OpenOrder {
            order_id: 8,
            stock: 1,
            side: Side::Buy,
            price: 1199,
            remaining: 20,
            placed_tick: 32,
        });
        let (_, _, budget) = desk.observe(&o);
        assert_eq!(budget.room, 0);
        assert_eq!(budget.clip(0, 90, 40.), 0);
        assert_eq!(budget.clip(65, -90, 40.), 40);
        assert_eq!(budget.clip(-12, 90, 40.), 12);
    }

    #[test]
    fn an_extended_rally_can_trigger_profit_taking_while_prices_are_still_rising() {
        let early = [0.034, 0.027, 0.011, 0.004, 0., 0., 0., 0.];
        let stretched = [0.264, 0.257, 0.241, 0.224, 0.152, 0.048, 0., 0.];
        let mut wave = Wave::new(960);
        assert!(wave.update(1, early) > 0.);
        assert!(wave.update(31, stretched) < 0.);
    }

    #[test]
    fn coefficients_only_change_after_the_observed_horizon() {
        let mut wave = Wave::new(960);
        let original = wave.weights;
        let start = [0.034, 0.027, 0.011, 0.004, 0., 0., 0., 0.];
        wave.update(1, start);
        for t in 2..=1440 {
            wave.update(t, [0.04; 8]);
            assert_eq!(wave.weights, original);
        }
        wave.update(1441, [0.12; 8]);
        assert_ne!(wave.weights, original);
        assert!(wave.pending.len() <= 37);
    }
}
