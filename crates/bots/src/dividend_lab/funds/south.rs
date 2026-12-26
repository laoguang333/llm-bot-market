//! 回澜. Infer near-term demand from anonymous quotes. A broad bid and
//! a rotation confined to one stock have different holding periods.
//! Use both to size the position and to decide whether to take a quote.
//! Only realized public price changes update the online regressions.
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

#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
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
    fn allow(&mut self, printed: Qty, appetite: f64) -> Qty {
        let outside = printed - self.filled;
        self.credit = (self.credit + outside as f64 * (0.251 + 0.153 * appetite)
            - self.filled as f64)
            .min(CLIP as f64);
        self.filled = 0;
        self.credit.max(0.0) as Qty
    }
}

// Holdings, cash and cancellations are only updated by the exchange.
// Limit the sum of absolute trades needed to restore the opening basket.
#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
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

// A directional score for each peer. The signs describe a forecast of
// that peer's net purchases during the next 40 ticks, starting five
// ticks ahead. Input is only the five public quotes as seen by this desk.
const LEVELS: usize = 9;
const NAMES: usize = 5;
const TIDE: usize = 0;
const NORTH: usize = 1;

// The fitted durations refer to an open day of 960 ticks. Each price
// regression takes 24 samples per open session, excluding the closure.
const REFERENCE_TICKS: f64 = 960.0;
const SAMPLES_PER_DAY: Tick = 24;
const QUARTER: usize = 6;
const THREE_QUARTERS: usize = 18;
const DAY_AND_HALF: usize = 36;

fn sample_spacing(open: Tick) -> Tick {
    (open / SAMPLES_PER_DAY).max(1)
}

// Each move is the difference of adjacent log prices, from the
// current quote minus the fastest EMA to the slowest pair of EMAs.
type Curve = [f64; LEVELS];

// Columns are EMA duration in open ticks, common and stock-specific
// dispersion in parts per thousand, then two pairs of response weights
// (common Tide/North, relative Tide/North). Coefficients for both the
// price moves and the style terms below come from regularized logistic
// fits to the released v3 net flow signs. The fit pooled all names over
// the first 300 group sessions and 120 solo sessions per peer. Opposing
// trades got extra weight. There are no stock or date features.
const RESPONSE: [[f64; 7]; LEVELS] = [
    [10.0, 1.1, 2.0, 0.42, 0.58, -0.03, -0.13],
    [30.0, 2.1, 3.7, 0.67, 0.67, -0.03, -0.43],
    [80.0, 4.5, 5.9, 0.46, 1.31, -0.28, -0.47],
    [165.0, 6.1, 5.5, -0.21, -0.17, -0.41, -0.56],
    [310.0, 8.2, 5.6, -0.60, -1.11, -0.19, 0.03],
    [650.0, 13.8, 8.8, 0.62, -1.01, -0.03, 0.51],
    [1550.0, 23.1, 14.9, -1.02, -0.15, 0.01, -0.66],
    [4400.0, 38.7, 21.6, -0.17, 0.24, -0.05, 0.23],
    [15500.0, 58.9, 25.2, 0.14, 0.02, -0.10, 0.46],
];

// Learn basket moves separately for the fast and patient trading styles.
// This is a price model. Anonymous prints never tell us either peer's
// actual position or fill. Only completed price changes can update it.
type Features = [f64; LEVELS - 1];

fn dot(a: &Features, b: &Features) -> f64 {
    a.iter().zip(b).map(|(u, v)| u * v).sum()
}

// Recursive least squares with exponential forgetting.
#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
struct Regression {
    coefficients: Features,
    inverse: [Features; LEVELS - 1],
}

impl Regression {
    fn new() -> Self {
        let mut inverse = [[0.0; LEVELS - 1]; LEVELS - 1];
        for (k, row) in inverse.iter_mut().enumerate() {
            row[k] = 1.0 / 50.0;
        }
        Self {
            coefficients: [0.0; LEVELS - 1],
            inverse,
        }
    }

    fn predict(&self, x: &Features) -> f64 {
        dot(&self.coefficients, x)
    }

    fn update(&mut self, x: &Features, gain: f64, keep: f64) {
        // Bound surprise and the gain after a long quiet market.
        let error = (gain - self.predict(x)).clamp(-0.18, 0.18);
        let projected = self.inverse.map(|row| dot(&row, x));
        let divisor = keep + dot(x, &projected).max(0.0);
        let mut largest = 0.0_f64;
        for (i, row) in self.inverse.iter_mut().enumerate() {
            let weight = projected[i] / divisor;
            self.coefficients[i] += weight * error;
            for (a, d) in row.iter_mut().zip(projected) {
                *a = (*a - weight * d) / keep;
            }
            largest = largest.max(row[i]);
        }
        if largest > 0.65 {
            for v in self.inverse.iter_mut().flatten() {
                *v *= 0.65 / largest;
            }
        }
    }
}

#[derive(Clone, Copy)]
struct PriceSample {
    tick: Tick,
    log_index: f64,
    x: Features,
}

#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
struct PeerStyles {
    history: std::collections::VecDeque<PriceSample>,
    trend: [Regression; 2],
    smoothed: [[f64; 2]; NAMES],
}

impl PeerStyles {
    fn new() -> Self {
        Self {
            history: std::collections::VecDeque::with_capacity(DAY_AND_HALF),
            trend: [Regression::new(), Regression::new()],
            smoothed: [[0.22; 2]; NAMES],
        }
    }

    fn learn(&mut self, t: Tick, open: Tick, common: Curve, index: f64) -> ([f64; 2], f64) {
        let step = sample_spacing(open);
        let x: Features =
            std::array::from_fn(|k| (1000.0 * common[k + 1] / RESPONSE[k + 1][1]).clamp(-3.0, 3.0));
        let elapsed = self
            .history
            .back()
            .map_or(step, |p| t.saturating_sub(p.tick));
        let mut speed = 0.0;
        if elapsed >= step {
            // Tide responds to a longer wave. North tends to turn sooner.
            // At 24 samples per session the two horizons are 1.5 and 0.75 days.
            for (reg, lag) in self.trend.iter_mut().zip([DAY_AND_HALF, THREE_QUARTERS]) {
                if self.history.len() >= lag {
                    let old = self.history[self.history.len() - lag];
                    let due = lag as Tick * step;
                    if (due..due + step).contains(&t.saturating_sub(old.tick)) {
                        reg.update(&old.x, index - old.log_index, 0.997);
                    }
                }
            }
            if self.history.len() == DAY_AND_HALF {
                self.history.pop_front();
            }
            self.history.push_back(PriceSample {
                tick: t,
                log_index: index,
                x,
            });
            speed = 1.0 - (-(elapsed as f64) * REFERENCE_TICKS / (490.0 * open as f64)).exp();
        }
        let [_, a, b, c, d, e, f, g, h] = common;
        let tide = 1.55 * self.trend[TIDE].predict(&x)
            + 2.05 * a
            + 2.45 * b
            + 2.1 * c
            + 1.35 * d
            + 0.1 * e;
        let north = 0.95 * self.trend[NORTH].predict(&x) + 6.0 * (a + b)
            - 0.8 * (c + d)
            - 1.2 * e
            - 0.55 * f
            - 0.06 * (g + h);
        ([tide, north], speed)
    }

    // A sustained signal can exhaust the need for a new trade. Each
    // style gets a lagged, dimensionless demand estimate for that name.
    fn pressure(&mut self, stock: usize, relative: Curve, bias: [f64; 2], speed: f64) -> [f64; 2] {
        let [_, a, b, c, d, e, f, g, h] = relative;
        let tide = bias[TIDE] - 0.46 * (a + b + c + d + e + f + g + 0.65 * h)
            + (0.75 * a + 0.1 * b - 0.45 * c - 0.25 * d).clamp(-0.01, 0.01);
        let north = bias[NORTH] - 0.83 * (a + b + c + d + e + f + g + 0.81 * h) + 0.5 * (a + b)
            - 1.9 * (c + d)
            + 0.9 * e
            - 0.23 * f
            - 0.12 * (g + h);
        let mut residual = [0.0; 2];
        for (k, edge) in [tide, north].into_iter().enumerate() {
            let target = (0.22 + 6.5 * edge).clamp(0.0, 1.0);
            let lag = &mut self.smoothed[stock][k];
            *lag += (target - *lag) * speed;
            residual[k] = 2.0 * (target - *lag);
        }
        let [t, n] = [tide, north].map(|v| (v / 0.14).clamp(-2.0, 2.0));
        let [delta_t, delta_n] = residual;
        [
            0.52 * t + 1.90 * delta_t - 0.42 * n - 0.13 * delta_n,
            0.56 * t - 0.18 * delta_t + 0.73 * n + 0.79 * delta_n,
        ]
    }
}

// Keep the two named predictions separate from the return earned by
// following them. Fit that second question to public prices in this game.
#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
struct ReturnSample {
    at: Tick,
    relative: [f64; NAMES],
    index: f64,
    regime: Features,
    inputs: [Features; NAMES],
}

#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
struct ReturnModel {
    fit: Regression,
    market: Regression,
    wave: f64,
    pending: std::collections::VecDeque<ReturnSample>,
    excess: [f64; NAMES],
}

impl ReturnModel {
    fn new() -> Self {
        Self {
            fit: Regression::new(),
            market: Regression::new(),
            wave: 0.0,
            pending: std::collections::VecDeque::with_capacity(THREE_QUARTERS),
            excess: [0.0; NAMES],
        }
    }

    fn apply(&mut self, point: ReturnSample, step: Tick, record: bool) {
        // Test whether this game rewards following the expected crowd.
        // A broad price impulse matures sooner than a relative discount.
        if record && self.pending.len() >= QUARTER {
            let old = &self.pending[self.pending.len() - QUARTER];
            let due = QUARTER as Tick * step;
            if (due..due + step).contains(&point.at.saturating_sub(old.at)) {
                self.market
                    .update(&old.regime, point.index - old.index, 0.998);
            }
        }
        self.wave = self.market.predict(&point.regime).clamp(-0.045, 0.045);
        if record && self.pending.len() == THREE_QUARTERS {
            let old = self.pending.pop_front().unwrap();
            let due = THREE_QUARTERS as Tick * step;
            if (due..due + step).contains(&point.at.saturating_sub(old.at)) {
                // Pool all five names with the same weights. Every label is a
                // return relative to this desk's observed geometric basket.
                for s in 0..NAMES {
                    self.fit
                        .update(&old.inputs[s], point.relative[s] - old.relative[s], 0.9994);
                }
            }
        }
        self.excess = point
            .inputs
            .map(|x| self.fit.predict(&x).clamp(-0.045, 0.045));
        if record {
            self.pending.push_back(point);
        }
    }
}

#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
struct Peers {
    calibration: ReturnModel,
    styles: PeerStyles,
    last: Option<Tick>,
    avg: [Curve; NAMES],
    view: super::Forecast,
    market: Curve,
    relative: [Curve; NAMES],
    mean: [f64; 2],
}

impl Peers {
    fn new(start: &Start) -> Self {
        let mut avg = [[0.0; LEVELS]; NAMES];
        for (row, stock) in avg.iter_mut().zip(&start.rules.stocks) {
            row.fill((stock.initial_price.max(1) as f64).ln());
        }
        Self {
            styles: PeerStyles::new(),
            calibration: ReturnModel::new(),
            last: None,
            avg,
            view: [[0.0; NAMES]; 3],
            market: [0.0; LEVELS],
            relative: [[0.0; LEVELS]; NAMES],
            mean: [0.0; 2],
        }
    }

    fn observe(&mut self, now: Tick, open: Tick, books: &[BookView]) {
        if books.len() != NAMES {
            return;
        }
        // Refresh the public price filters every five tradable ticks.
        // The execution loop still sees every quote, fill and cancellation.
        let elapsed = self.last.map_or(1, |t| now.saturating_sub(t));
        if self.last.is_some() && elapsed < 5 {
            return;
        }
        self.last = Some(now);
        let dt = elapsed as f64 * REFERENCE_TICKS / open.max(1) as f64;
        let decay = RESPONSE.map(|r| 1.0 - (-dt / r[0]).exp());
        let mut moves = [[0.0; LEVELS]; NAMES];
        let mut common = [0.0; LEVELS];
        for ((avg, row), b) in self.avg.iter_mut().zip(&mut moves).zip(books) {
            let mark = b.mark.max(1) as f64;
            let last = (b.last as f64).clamp(0.987 * mark, 1.013 * mark);
            let price = (0.6 * mark + 0.4 * last).ln();
            let mut fast = price;
            for j in 0..LEVELS {
                avg[j] += (price - avg[j]) * decay[j];
                row[j] = fast - avg[j];
                common[j] += row[j] / NAMES as f64;
                fast = avg[j];
            }
        }
        let squash = |x: f64, scale: f64| (0.65 * (1000.0 * x / scale).clamp(-4.0, 4.0)).tanh();
        let mut bias = [0.0; 2];
        for (j, [_, scale, _, tide, north, _, _]) in RESPONSE.into_iter().enumerate() {
            let f = squash(common[j], scale);
            bias[TIDE] += tide * f;
            bias[NORTH] += north * f;
        }
        // Use the fastest EMA for the style regressions. For realized
        // returns add back the current quote's first EMA difference.
        let index = self.avg.iter().map(|r| r[0]).sum::<f64>() / NAMES as f64;
        let (targets, speed) = self.styles.learn(now, open, common, index);
        self.market = common;
        self.mean = [0.0; 2];
        for (s, row) in moves.iter().enumerate() {
            self.relative[s] = std::array::from_fn(|j| row[j] - common[j]);
            let [mut tide, mut north] = bias;
            for (j, [_, _, scale, _, _, t, n]) in RESPONSE.into_iter().enumerate() {
                let f = squash(self.relative[s][j], scale);
                tide += t * f;
                north += n * f;
            }
            let [a, b] = self.styles.pressure(s, self.relative[s], targets, speed);
            tide += a;
            north += b;
            self.view[TIDE][s] = tide.tanh() as f32;
            self.view[NORTH][s] = north.tanh() as f32;
            self.mean[TIDE] += self.view[TIDE][s] as f64 / NAMES as f64;
            self.mean[NORTH] += self.view[NORTH][s] as f64 / NAMES as f64;
        }
        self.price_response(now, open, index, speed > 0.0);
    }

    fn price_response(&mut self, now: Tick, open: Tick, index: f64, record: bool) {
        let relative = std::array::from_fn(|s| self.avg[s][0] - index + self.relative[s][0]);
        // Condition the next relative return on predicted peer pressure,
        // price changes at several speeds and the current relative discount.
        let inputs = std::array::from_fn(|s| {
            let [a, b, c, d, e, f, g, h, i] = self.relative[s];
            let (tide, north) = self.read(s);
            let prior = 0.82 * self.tilt(s)
                - 0.42 * (1.14 * (b + c + d + e + f + g + h + i) + 1.26 * (b + c + d + e));
            [
                tide - self.mean[TIDE],
                north - self.mean[NORTH],
                (a + b) / 0.005,
                (c + d) / 0.012,
                (e + f) / 0.015,
                g / 0.016,
                (h + i) / 0.05,
                prior / 0.08,
            ]
            .map(|v| v.clamp(-4.0, 4.0))
        });
        let [tide, north] = self.mean;
        let [a, b, c, d, e, f, g, h, i] = self.market;
        let regime = [
            tide,
            north,
            (a + b) / 0.003,
            c / 0.0045,
            d / 0.006,
            (e + f) / 0.018,
            g / 0.024,
            (h + i) / 0.05,
        ]
        .map(|v| v.clamp(-3.0, 3.0));
        let point = ReturnSample {
            at: now,
            relative,
            inputs,
            index: index + a,
            regime,
        };
        self.calibration.apply(point, sample_spacing(open), record);
    }

    // Each name competes with the other four for the same cash.
    // Subtract common demand before pricing the stock-specific rotation.
    fn tilt(&self, s: usize) -> f64 {
        let (tide, north) = self.read(s);
        let peers = 0.029 * (tide - self.mean[TIDE]) + 0.022 * (north - self.mean[NORTH]);
        let [a, b, c, d, e, f, g, h, i] = self.relative[s];
        let spread = -0.25 * a - 1.00 * b - 1.96 * c - 1.62 * d + 0.69 * e + 1.14 * f
            - 0.58 * g
            - 0.9 * h
            - 0.83 * i;
        spread.clamp(-0.23, 0.23) + peers
    }

    // The two peers can disagree. Give the slower one more weight for
    // overall direction, while the faster one helps identify a rotation.
    fn direction(&self) -> f64 {
        let [a, b, c, d, e, f, g, h, i] = self.market;
        let impulses = 4.6 * a + 5.8 * b + 2.45 * c
            - 0.61 * d
            - 0.33 * e
            - 0.10 * f
            - 0.23 * g
            - 0.24 * h
            - 0.19 * i;
        impulses + 0.024 * self.mean[TIDE] + 0.013 * self.mean[NORTH]
    }

    fn read(&self, s: usize) -> (f64, f64) {
        (self.view[TIDE][s] as f64, self.view[NORTH][s] as f64)
    }
}

#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
pub(super) struct Desk {
    peers: Peers,
    lines: Vec<Line>,
    rules: Rules,
    open: Tick,
    period: Tick,
    previous: Tick,
    base: Qty,
    opening_cash: Money,
}

impl Desk {
    pub(super) fn forecast(&self) -> super::Forecast {
        self.peers.view
    }

    pub(super) fn new(start: &Start, period: Tick, closed: Tick) -> Self {
        let lines = start
            .shares
            .iter()
            .zip(&start.rules.stocks)
            .map(|(&q, s)| Line::new(q, s.initial_price))
            .collect();
        Self {
            peers: Peers::new(start),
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
        let rotation = 0.82 * self.peers.tilt(i) + 0.42 * line.avg.rotation(index);
        let evidence = self.peers.calibration.excess[i];
        let edge = 2.65 * signal + 0.94 * rotation + 2.95 * evidence;
        let cushion = 0.019 + 2.0 * fee;
        let shock = (line.spot - line.avg.fast).clamp(-0.04, 0.04);
        // A sharply extended basket can turn before the trend clock.
        // Bank part of a rally and cover shortfalls into a deep decline,
        // but leave the other side free to follow a confirmed turn.
        let stretch = index.fast - index.middle;
        let mature = ((stretch.abs() - 0.085) / 0.15).clamp(0.0, 0.75);
        let target = |v: f64| {
            let raw = (0.305 + v / 0.16).clamp(0.0, 1.0) * unit;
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
        self.peers.observe(now, self.open, &o.books);
        let (index, balance) = self.observe(o, dt);
        let raw = 0.28 * index.pressure() + self.peers.direction() / 2.65;
        let signal = (0.84 * raw + 0.72 * self.peers.calibration.wave).clamp(-0.075, 0.075);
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
            let (tide, north) = self.peers.read(s);
            let contest = gap.signum() as f64 * (0.55 * tide + 0.45 * north);
            // Spend participation credit faster when the competing
            // demand is on our side and the quote might disappear.
            let quota = (0.66 * rush + 0.34 * contest.max(0.0)).min(1.0);
            let size = line.allow(volume, quota);
            let side = if gap > 0 { Side::Buy } else { Side::Sell };
            if let Some(x) = o.open_orders.iter().find(|x| x.stock == s) {
                if gap == 0
                    || x.side != side
                    || o.tick.saturating_sub(x.placed_tick) >= 10 - (4.0 * rush) as Tick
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
            if qty <= 0 || (step_down == 0.0 && qty < 15 + (9.0 * rush) as Qty) {
                continue;
            }
            let urgency = urgency * (1.0 + 0.7 * rush);
            // On a countertrend trim, offer liquidity first. The calendar
            // and a depleted cash cushion both override this preference.
            let passive = step_down == 0.0
                && (index.fast - index.middle) * (gap.signum() as f64) < -0.085
                && gap as f64 * signal < 0.0;
            // Compete for a cheap quote before same-side flow gets there.
            // Disagreement or opposing flow favors a patient quote.
            // Restoration takes priority near exit. A quote that pays
            // both fees can be taken even with little urgency.
            let urgency = urgency * (1.0 + 0.23 * contest);
            let disagree = (-tide * north).max(0.0);
            let crossing = if step_down > 0.0 {
                urgency
            } else if passive || contest < -0.28 || disagree > 0.35 {
                0.0
            } else {
                urgency + 0.08 * contest.max(0.0)
            };
            // One ticket is capped in shares. Weight its cash impact too.
            let currency = (0.58 * (line.avg.fast - index.fast))
                .exp()
                .clamp(0.72, 1.55);
            if let Some((value, ticket)) = self.ticket(s, &o.books[s], side, qty, cash, crossing) {
                let priority = currency * urgency * value;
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
        let limit = (0.0002 + 0.0022 * urgency).min(0.004);
        let cross = edge >= 2 * fee
            || (urgency >= 0.19
                && -(edge as f64) <= limit * mark as f64
                && spread <= ((mark as f64 * 0.0032) as Money).max(2 * step));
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
        let fillable = if cross { touch.qty.min(qty) } else { 0 };
        let value = quality
            * (0.76 + 0.24 * qty as f64 / CLIP as f64 + 0.15 * fillable as f64 / CLIP as f64);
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

    #[test]
    fn public_price_changes_generate_distinct_bounded_peer_views() {
        let (mut desk, mut o) = setup();
        let _ = desk.decide(&o);
        assert_eq!(desk.forecast(), [[0.0; NAMES]; 3]);
        for t in 1..=100 {
            o.tick = t;
            price(&mut o, 1200);
            o.books[1].mark += i64::from(t / 2);
            o.books[1].last = o.books[1].mark;
            o.books[3].mark -= i64::from(t / 2);
            o.books[3].last = o.books[3].mark;
            let _ = desk.decide(&o);
        }
        let v = desk.forecast();
        assert!(v.iter().flatten().all(|x| x.is_finite() && x.abs() <= 1.0));
        assert_eq!(v[2], [0.0; NAMES]);
        assert_ne!(v[0], v[1]);
        for row in &v[..2] {
            assert!(row[3] > row[1]);
        }
    }

    #[test]
    fn each_peer_can_change_the_order_given_the_same_book() {
        // Hold the quote, cash and position fixed. The two branches use
        // the stored peer view between consecutive public filter updates.
        let orders = |tide: f32, north: f32| {
            let (mut d, mut o) = setup();
            // Start just inside the lower edge of the no-trade interval.
            let index = d.lines[2].avg;
            o.tick = 1;
            o.account.shares[2] = 0;
            let qty = d.gap(2, &o, index, 0.0, 0.0).0;
            o.account.shares[2] = qty;
            o.account.sellable[2] = qty;
            let value = (qty - 3000) * 1200;
            o.account.gross += value;
            o.account.cash -= value;
            o.account.buying_power = o.account.cash;
            for (i, t) in o.trades.iter_mut().enumerate() {
                if i != 2 {
                    t.clear();
                }
            }
            d.peers.last = Some(0);
            d.peers.view[0][2] = tide;
            d.peers.view[1][2] = north;
            d.peers.mean = [tide as f64 / NAMES as f64, north as f64 / NAMES as f64];
            d.decide(&o)
        };
        let buys = |a, b| {
            matches!(
                orders(a, b).as_slice(),
                [Action::Limit {
                    stock: 2,
                    side: Side::Buy,
                    ..
                }]
            )
        };
        assert!(!buys(0.0, 0.0));
        assert!(buys(1.0, 0.0) && !buys(-1.0, 0.0));
        assert!(buys(0.0, 1.0) && !buys(0.0, -1.0));
        // Equal aggregate, opposite identities.
        assert_ne!(buys(1.0, -1.0), buys(-1.0, 1.0));
    }

    #[test]
    fn projected_inventory_only_uses_completed_basket_returns() {
        let mut style = PeerStyles::new();
        let update = |style: &mut PeerStyles, j: u32| {
            let mut legs = [0.0; LEVELS];
            legs[2] = 0.004;
            style.learn(40 * j, 960, legs, 7. + j as f64 * 0.001);
        };
        for j in 0..18 {
            update(&mut style, j);
        }
        assert!(style
            .trend
            .iter()
            .all(|f| f.coefficients == [0.0; LEVELS - 1]));
        update(&mut style, 18);
        assert_eq!(style.trend[0].coefficients, [0.0; LEVELS - 1]);
        assert!(style.trend[1].coefficients[1] > 0.0);
        for j in 19..=36 {
            update(&mut style, j);
        }
        assert!(style.trend[0].coefficients[1] > 0.0);
        for j in 37..200 {
            update(&mut style, j);
        }
        assert_eq!(style.history.len(), 36);
    }

    #[test]
    fn relative_calibration_waits_for_an_observed_price_change() {
        let mut fit = ReturnModel::new();
        for sample in 0..=18 {
            let mut prices = [0.0; NAMES];
            prices[1] = 0.001 * sample as f64;
            prices[3] = -prices[1];
            let mut inputs = [[0.0; LEVELS - 1]; NAMES];
            inputs[1][0] = 1.0;
            inputs[3][0] = -1.0;
            let snapshot = ReturnSample {
                at: sample * 40,
                relative: prices,
                inputs,
                index: 0.001 * sample as f64,
                regime: [1.0; LEVELS - 1],
            };
            fit.apply(snapshot, 40, true);
            if sample < 18 {
                assert_eq!(fit.excess, [0.0; NAMES]);
            }
        }
        assert!(fit.excess[1] > 0.0 && fit.excess[3] < 0.0);
        assert_eq!(fit.pending.len(), 18);
    }

    #[test]
    fn opposing_pressure_moves_a_buy_back_inside_the_spread() {
        let buy_price = |north: f32| {
            let (mut d, mut o) = setup();
            o.tick = 1;
            o.account.shares[2] = 0;
            o.account.sellable[2] = 0;
            o.account.cash += 3000 * 1200;
            o.account.gross -= 3000 * 1200;
            o.account.buying_power = o.account.cash;
            for (j, t) in o.trades.iter_mut().enumerate() {
                if j != 2 {
                    t.clear();
                }
            }
            d.peers.last = Some(0);
            d.peers.view[TIDE][2] = 1.0;
            d.peers.view[NORTH][2] = north;
            d.peers.mean = [1.0 / NAMES as f64, north as f64 / NAMES as f64];
            match d.decide(&o).as_slice() {
                [Action::Limit {
                    stock: 2,
                    side: Side::Buy,
                    price,
                    ..
                }] => *price,
                other => panic!("expected a buy, got {other:?}"),
            }
        };
        // The same quote and account in both cases. Meet the ask on
        // agreement, improve the bid when the competing orders diverge.
        assert_eq!(buy_price(1.0), 1201);
        assert_eq!(buy_price(-1.0), 1200);
    }

    #[test]
    fn peer_views_move_with_the_quotes_when_names_are_reordered() {
        let (mut a, mut o) = setup();
        let (mut b, _) = setup();
        for tick in 0..=1000 {
            o.tick = tick;
            for (j, book) in o.books.iter_mut().enumerate() {
                book.mark = 1200 + ((i64::from(tick) * ((j + 1) as i64)) % 91) - 45;
                book.last = book.mark + 1;
            }
            let mut reordered = o.books.clone();
            reordered.reverse();
            a.peers.observe(tick, 960, &o.books);
            b.peers.observe(tick, 960, &reordered);
        }
        for row in [TIDE, NORTH] {
            for j in 0..NAMES {
                let lhs = a.forecast()[row][j];
                let rhs = b.forecast()[row][NAMES - 1 - j];
                assert!((lhs - rhs).abs() < 1e-5);
            }
        }
    }

    #[test]
    fn index_response_does_not_learn_from_an_unfinished_move() {
        let mut fit = ReturnModel::new();
        for t in 0..=20 {
            fit.apply(
                ReturnSample {
                    at: 40 * t,
                    relative: [0.0; NAMES],
                    inputs: [[0.0; LEVELS - 1]; NAMES],
                    index: 0.001 * t as f64,
                    regime: [1.0; LEVELS - 1],
                },
                40,
                true,
            );
            let fast = fit.market.coefficients[0];
            assert_eq!(fast > 0.0, t >= 6);
            assert_eq!(fit.wave > 0.0, t >= 6);
        }
    }
}
