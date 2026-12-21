//! Strategies exclusively for the private-dividend study. No dependency on the
//! engine, scheduled shocks, group identities, latent individual paths or seeds.
use bot_api::{Action, Bot, DividendPanel, Observation, Price, Qty, Side, Start, Tick, Tif};

pub fn factory(name: &str, start: &Start) -> Option<Box<dyn Bot>> {
    match name {
        "learner" => Some(Box::new(Learner::new(start))),
        "chart" | "oracle" => Some(Box::new(Trader::new(start))),
        _ => None,
    }
}

#[derive(Clone, Copy)]
struct Belief {
    mean: f64,
    anchor: f64,
    initial: Qty,
    opening: Price,
}

impl Belief {
    fn target(&self, equity: i64, mark: Price, stocks: usize, capital: bool) -> f64 {
        if capital {
            // Equal-weight half the portfolio. A fall in price allows a larger
            // position without increasing exposure as a share of net worth.
            (equity.max(0) as f64 / (2 * stocks) as f64 / mark as f64).max(1.)
        } else {
            self.initial as f64
        }
    }
    fn limit(&self, equity: i64, bid: Price, stocks: usize, capital: bool) -> Qty {
        if capital {
            (equity.max(0) as i128 * 2 / stocks as i128 / i128::from(bid)) as Qty
        } else {
            4 * self.initial
        }
    }
}

struct Learner {
    assets: Vec<Belief>,
    alpha: f64,
    horizon: f64,
    every: Tick,
    phase: Tick,
    lot: Qty,
    hurdle: f64,
    fee: i64,
    min_fee: i64,
    scale: f64,
    capital: bool,
    yield_hurdle: bool,
}

impl Learner {
    fn new(s: &Start) -> Self {
        let hurdle = s.param("hurdle", 25.0);
        let every = s.param("every", 3.0) as Tick;
        let assets = s
            .rules
            .stocks
            .iter()
            .zip(&s.shares)
            .map(|(stock, &q)| Belief {
                mean: hurdle,
                anchor: stock.initial_price as f64,
                initial: q.max(1),
                opening: stock.initial_price,
            })
            .collect();
        Self {
            assets,
            alpha: 1.0 / s.param("memory", 40.0),
            horizon: s.param("horizon", 500.0),
            every,
            phase: s.account_index as Tick,
            lot: s.param("lot", 8.0) as Qty,
            hurdle,
            scale: s.rules.dividend_scale as f64,
            fee: s.rules.trade_fee_bps,
            min_fee: s.rules.min_fee_per_share,
            capital: s.param("value_inventory", 0.) == 1.,
            yield_hurdle: s.param("yield_hurdle", 0.) == 1.,
        }
    }
}

impl Bot for Learner {
    fn dividend_estimate(&self, stock: usize) -> Option<f64> {
        self.assets.get(stock).map(|b| b.mean)
    }
    fn on_tick(&mut self, o: &Observation) -> Vec<Action> {
        // Learning happens even when the bot has no shares or chooses not to quote.
        for (b, book) in self.assets.iter_mut().zip(&o.books) {
            b.mean += self.alpha * (book.dividend as f64 - b.mean);
            b.anchor += (book.mark as f64 - b.anchor) / 150.0;
        }
        let t = o.tick + self.phase % self.every;
        if !t.is_multiple_of(self.every) {
            return Vec::new();
        }
        let s = ((t / self.every + self.phase / self.every) as usize) % self.assets.len();
        let b = self.assets[s];
        let book = &o.books[s];
        let q = o.account.shares[s];
        // A forecast of resale plus privately estimated carry, less a charge for
        // concentration. No order is guaranteed a counterparty at that value.
        let inventory =
            q as f64 / b.target(o.account.equity, book.mark, self.assets.len(), self.capital) - 1.0;
        let hurdle = if self.yield_hurdle {
            self.hurdle * b.anchor / b.opening as f64
        } else {
            self.hurdle
        };
        let fair =
            b.anchor * (1.0 - inventory * 0.028) + (b.mean - hurdle) * self.horizon / self.scale;
        let edge = fair - book.mark as f64;
        let old = o.open_orders.iter().find(|ord| ord.stock == s);
        let mut actions = Vec::new();
        let mut replace = |side, p, qty| {
            if let Some(order) = old {
                if order.side == side && order.price == p && qty > 0 {
                    return;
                }
                actions.push(Action::Cancel {
                    order_id: order.order_id,
                });
            }
            if qty > 0 {
                actions.push(Action::limit(s, side, p, qty));
            }
        };
        let tolerance = 1.5_f64.max(0.0015 * b.anchor);
        let cap = (book.mark / 40).max(2);
        if edge > tolerance {
            let p = ((fair - 1.).floor() as Price)
                .min(book.mark + cap)
                .min(book.best_ask().unwrap_or(book.mark + cap))
                .clamp(1, 100_000_000);
            let reserve =
                |price: Price| price + self.min_fee.max((price * self.fee + 9999) / 10000);
            let release = old
                .filter(|ord| ord.side == Side::Buy)
                .map_or(0, |ord| reserve(ord.price) * ord.remaining);
            let afford = (o.account.buying_power + release) / reserve(p);
            let limit = b.limit(o.account.equity, p, self.assets.len(), self.capital);
            replace(Side::Buy, p, self.lot.min(afford).min(limit - q));
        } else if edge < -tolerance && q > 0 {
            let p = ((fair + 1.).ceil() as Price)
                .max(book.mark - cap)
                .max(book.best_bid().unwrap_or(book.mark - cap))
                .clamp(1, 100_000_000);
            replace(Side::Sell, p, self.lot.min(q));
        } else if let Some(order) = old {
            actions.push(Action::Cancel {
                order_id: order.order_id,
            });
        }
        actions
    }
}

/// The control and informed seats use the same budget, clock and execution.
/// The extra input is a cross-sectional mean of current centers or realized
/// samples. No access to who has cash, shares or outstanding orders.
struct Trader {
    initial: Vec<Qty>,
    fast: Vec<f64>,
    slow: Vec<f64>,
    normal: Vec<f64>,
    scale: f64,
    offset: usize,
    fee: i64,
    min_fee: i64,
    max_actions: usize,
    use_samples: bool,
}

impl Trader {
    fn new(s: &Start) -> Self {
        let slow: Vec<f64> = s
            .rules
            .stocks
            .iter()
            .map(|x| x.initial_price as f64)
            .collect();
        Self {
            initial: s.shares.clone(),
            fast: slow.clone(),
            slow,
            normal: vec![0.; s.shares.len()],
            scale: s.rules.dividend_scale as f64,
            offset: s.param("offset", 0.) as usize,
            fee: s.rules.trade_fee_bps,
            min_fee: s.rules.min_fee_per_share,
            max_actions: s.rules.max_actions_per_tick,
            use_samples: s.param("use_samples", 0.) == 1.,
        }
    }
    fn decide(&mut self, o: &Observation, panel: Option<DividendPanel<'_>>) -> Vec<Action> {
        let s = (o.tick as usize + self.offset) % o.books.len();
        let mut surprise = 0.;
        for (i, b) in o.books.iter().enumerate() {
            self.fast[i] += (b.mark as f64 - self.fast[i]) / 8.;
            self.slow[i] += (b.mark as f64 - self.slow[i]) / 64.;
            if let Some(p) = &panel {
                let totals = &p.totals[i];
                let sum = if self.use_samples {
                    totals.realized
                } else {
                    totals.centers
                };
                let signal = sum as f64 / p.earners as f64;
                if o.tick == 0 {
                    self.normal[i] = signal;
                }
                if i == s {
                    surprise = (signal - self.normal[i]) / self.scale;
                }
                self.normal[i] += (signal - self.normal[i]) / 120.;
            }
        }
        let wind_down = o.ticks_total - o.tick <= 120;
        // Both strategies try to restore every opening position through real
        // IOC orders in the closing window. Do not assume a successful exit.
        let mut orders = Vec::new();
        let mut power = o.account.buying_power;
        let scan = if wind_down { o.books.len() } else { 1 };
        for j in 0..scan {
            if orders.len() >= self.max_actions {
                break;
            }
            let stock = (s + j) % o.books.len();
            let book = &o.books[stock];
            let base = self.initial[stock];
            let signal =
                (self.fast[stock] - self.slow[stock] + surprise * 600.) / self.slow[stock].max(1.);
            let target = if wind_down {
                base
            } else if signal.abs() < 0.003 {
                continue;
            } else {
                base + (base as f64 * (signal * 70.).clamp(-1., 1.)) as i64
            };
            let diff = target - o.account.shares[stock];
            if diff == 0 {
                continue;
            }
            let size = diff.abs().min((base / 6).max(1));
            let (side, price, qty) = if diff > 0 {
                let Some(p) = book.best_ask() else {
                    continue;
                };
                let reserve = p + self.min_fee.max((p * self.fee + 9999) / 10000);
                let qty = size.min(power / reserve);
                power -= reserve * qty;
                (Side::Buy, p, qty)
            } else {
                let Some(p) = book.best_bid() else {
                    continue;
                };
                (Side::Sell, p, size.min(o.account.sellable[stock]))
            };
            if qty > 0 && (wind_down || (price - book.mark).abs() * 100 <= book.mark * 2) {
                orders.push(Action::Limit {
                    stock,
                    side,
                    price,
                    qty,
                    tif: Tif::Ioc,
                    cid: 0,
                });
            }
        }
        orders
    }
}
impl Bot for Trader {
    fn on_tick(&mut self, o: &Observation) -> Vec<Action> {
        self.decide(o, None)
    }
    fn on_dividend_panel(&mut self, o: &Observation, panel: DividendPanel<'_>) -> Vec<Action> {
        self.decide(o, Some(panel))
    }
}

#[test]
fn value_budget_matches_opening_then_follows_capital_and_bid_price() {
    let b = Belief {
        mean: 25.,
        anchor: 1200.,
        initial: 100,
        opening: 1200,
    };
    for enabled in [false, true] {
        assert_eq!(b.target(2_400_000, 1200, 10, enabled), 100.);
        assert_eq!(b.limit(2_400_000, 1200, 10, enabled), 400);
    }
    assert_eq!(b.limit(2_400_000, 120, 10, false), 400);
    assert_eq!(b.limit(2_400_000, 120, 10, true), 4000);
    assert_eq!(b.target(2_400_000, 120, 10, true), 1000.);
    assert_eq!(b.limit(1_200_000, 120, 10, true), 2000);
    assert_eq!(b.limit(-1, 1, 10, true), 0);
}
