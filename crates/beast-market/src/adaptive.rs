use crate::{
    exchange::{fee, Exchange},
    model::{Account, Asset, Order, KINDS},
};
use bot_api::Side;
use market::book::StockMarket;
use serde::Serialize;

#[derive(Default)]
pub struct SideDepth {
    pub orders: usize,
    pub units: i64,
    pub near_orders: usize,
    pub near_units: i64,
    pub best: Option<i64>,
}

impl SideDepth {
    pub fn read(book: &StockMarket, side: Side, threshold: i64, own: Option<&Order>) -> Self {
        let [(units, orders), (near_units, near_orders)] = book.range_depth(side, threshold);
        let mut found = Self {
            units,
            orders,
            near_units,
            near_orders,
            best: book.best(side),
        };
        if let Some(o) = own.filter(|o| o.side == side) {
            found.units -= o.qty;
            found.orders -= 1;
            if match side {
                Side::Buy => o.price >= threshold,
                Side::Sell => o.price <= threshold,
            } {
                found.near_units -= o.qty;
                found.near_orders -= 1;
            }
            if found.best == Some(o.price) {
                let mut levels = book.price_levels(side);
                let mut next = || match side {
                    Side::Buy => levels.next_back(),
                    Side::Sell => levels.next(),
                };
                if next().is_some_and(|(_, _, count)| count == 1) {
                    found.best = next().map(|level| level.0);
                }
            }
        }
        found
    }

    fn weight(&self) -> f64 {
        // A block order offers real liquidity, but one owner can cancel it all.
        (self.near_orders as f64 * self.near_units as f64).sqrt()
    }
}

#[derive(Clone, Copy)]
pub struct AskFill {
    pub tick: u32,
    pub delay: u32,
    pub price: i64,
}

impl AskFill {
    pub fn recent_fast(self, tick: u32) -> bool {
        self.delay <= 1 && tick - self.tick <= 24
    }
}

#[derive(Serialize)]
pub struct RaisedFill {
    pub seller: usize,
    pub asset: String,
    pub previous_ask_tick: u32,
    pub previous_fill_tick: u32,
    pub previous_cents: i64,
    pub next_ask_tick: u32,
    pub next_fill_tick: u32,
    pub next_cents: i64,
}

#[derive(Default, Serialize)]
pub struct QuoteStats {
    pub volume_probes: u64,
    pub volume_probe_fills: u64,
    pub volume_probe_fills_within_two: u64,
    pub volume_probe_example: Option<RaisedFill>,
    pub passive_project_units: i64,
    pub locked_maker_units: i64,
    pub raised_orders: u64,
    pub raised_units_offered: i64,
    pub raised_units_filled: i64,
    pub raised_units_cancelled: i64,
    pub fast_ask_units: i64,
    pub gear_examples: Vec<RaisedFill>,
}

pub struct View {
    pub bids: SideDepth,
    pub asks: SideDepth,
}
impl View {
    pub fn read(ex: &Exchange, id: usize, asset: Asset, anchor: i64) -> Self {
        let orders = &ex.accounts[id].orders;
        let Some(book) = ex.books.get(&asset) else {
            return Self {
                bids: SideDepth::default(),
                asks: SideDepth::default(),
            };
        };
        let bids = SideDepth::read(
            book,
            Side::Buy,
            (anchor * 9 / 10).max(1),
            orders.get(&(asset, Side::Buy)),
        );
        let asks = SideDepth::read(
            book,
            Side::Sell,
            (anchor * 11 / 10).max(1),
            orders.get(&(asset, Side::Sell)),
        );
        Self { bids, asks }
    }

    pub fn pressure(&self) -> f64 {
        let b = self.bids.weight();
        let a = self.asks.weight();
        (b - a) / (4. + b + a)
    }

    pub fn ask(&self, a: &Account, asset: Asset, tick: u32, floor: i64, cash_buffer: i64) -> i64 {
        let bid = self.bids.best.unwrap_or(0);
        let pressure = self.pressure();
        let patient = a.cash >= cash_buffer;
        let old = a.orders.get(&(asset, Side::Sell));
        let fresh_fill = a.last_ask_fill.get(&asset).filter(|s| s.recent_fast(tick));
        // Lock in an unusually good executable price before it is withdrawn.
        let premium = 0.04 + 0.12 * a.patience;
        if bid as f64 >= floor as f64 * (1. + premium) {
            return bid;
        }
        let crowded = self.asks.near_orders > self.bids.near_orders + 2;
        if let Some(order) = old.filter(|o| tick - o.posted >= 3) {
            let step = (order.price / 25).max(1);
            return floor.max(bid).max(order.price - step).min(
                self.asks
                    .best
                    .map_or(i64::MAX, |p| (p - 1).max(floor).max(bid)),
            );
        }
        let probe = patient && !crowded && (fresh_fill.is_some() || pressure * a.patience > 0.22);
        if probe {
            let step = 0.025 + 0.05 * a.patience;
            let anchor = bid.max(floor);
            let book_target = bid + (bid as f64 * step * pressure.max(0.)) as i64;
            // Personal experience expires, and cannot drag the new quote far
            // from current demand and the owner's valuation.
            let learned = fresh_fill.map_or(0, |s| {
                ((s.price as f64 * (1. + step)).round() as i64).min(anchor + anchor / 8 + 1)
            });
            let target = floor.max(bid + 1).max(book_target).max(learned);
            return self
                .asks
                .best
                .map_or(target, |ask| target.min((ask - 1).max(bid + 1).max(floor)));
        }
        floor.max(bid)
    }
}

#[derive(Default)]
pub struct DropHistory {
    previous: [u64; 5],
    fast: [f64; 5],
    slow: [f64; 5],
}
impl DropHistory {
    pub fn observe(&mut self, settled: [u64; 5]) {
        for (i, total) in settled.into_iter().enumerate() {
            let new = (total - self.previous[i]) as f64;
            self.fast[i] = self.fast[i] * 0.80 + new;
            self.slow[i] = self.slow[i] * 0.96 + new;
        }
        self.previous = settled;
    }

    pub fn values(&self, bids: [i64; 5]) -> [f64; 2] {
        [&self.fast, &self.slow].map(|counts| {
            let total = counts.iter().sum::<f64>() + 5.;
            counts
                .iter()
                .zip(bids)
                .map(|(&n, bid)| (n + 1.) * bid as f64 / total)
                .sum()
        })
    }
}

pub fn drop_bids(ex: &Exchange) -> [i64; 5] {
    KINDS.map(|k| {
        ex.best(Asset::Gear(ex.recipe.base(k)), Side::Buy)
            .unwrap_or(0)
    })
}

pub fn cargo_prices(ex: &Exchange) -> [i64; 5] {
    KINDS.map(|k| {
        let asset = Asset::Gear(ex.recipe.base(k));
        ex.best(asset, Side::Buy)
            .or_else(|| {
                ex.books
                    .get(&asset)
                    .filter(|b| !b.tape.is_empty())
                    .map(|b| b.last)
            })
            .unwrap_or(ex.base_prices[k as usize] * 3 / 4)
    })
}

#[derive(Default)]
pub struct HarvestHistory {
    previous_units: [i64; 5],
    previous_duels: u32,
    units: [f64; 5],
    duels: f64,
}
impl HarvestHistory {
    pub fn observe(&mut self, units: [i64; 5], duels: u32) {
        for (i, n) in units.into_iter().enumerate() {
            self.units[i] = 0.9 * self.units[i] + (n - self.previous_units[i]) as f64;
        }
        self.duels = 0.9 * self.duels + f64::from(duels - self.previous_duels);
        self.previous_units = units;
        self.previous_duels = duels;
    }
    pub fn value_per_duel(&self, prices: [i64; 5]) -> f64 {
        self.units
            .iter()
            .zip(prices)
            .map(|(n, p)| (n + 0.2) * p as f64)
            .sum::<f64>()
            / (1. + self.duels)
    }
}

pub fn expected_drop(values: [f64; 2], patience: f64) -> f64 {
    values[0] + (values[1] - values[0]) * patience
}

// After the last playable table, the bot can still profit from an economical
// conversion. Use its observed marks, including the value of loose change.
pub fn worth_processing(output: i64, inputs: i64, charge: i64) -> bool {
    output - inputs > charge
}

pub fn gross_ask(net: i64) -> i64 {
    let gross = net + fee(net);
    gross + i64::from(gross - fee(gross) < net)
}
