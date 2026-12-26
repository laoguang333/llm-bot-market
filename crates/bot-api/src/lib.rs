//! Types shared by the market engine and bots.
//!
//! Money and prices are integer cents, quantities integer shares. Dividend
//! rates and news changes use `Rules::dividend_scale` units per cent. Stocks are
//! referred to by index into `Rules::stocks`.

use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

pub type Money = i64;
pub type Price = i64;
pub type Qty = i64;
pub type OrderId = u64;
pub type Tick = u32;

#[derive(
    Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord, Serialize, Deserialize, Default,
)]
pub enum Side {
    #[default]
    Buy,
    Sell,
}

impl Side {
    pub fn opposite(self) -> Side {
        match self {
            Side::Buy => Side::Sell,
            Side::Sell => Side::Buy,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub enum Tif {
    /// Rests on the book until filled or cancelled.
    Gtc,
    /// Fills what it can immediately; the rest is cancelled.
    Ioc,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub enum Action {
    Limit {
        stock: usize,
        side: Side,
        price: Price,
        qty: Qty,
        tif: Tif,
        cid: u64,
    },
    /// Unpriced IOC. Buys are capped by buying power.
    Market {
        stock: usize,
        side: Side,
        qty: Qty,
        cid: u64,
    },
    Cancel {
        order_id: OrderId,
    },
    CancelAll {
        stock: Option<usize>,
    },
}

impl Action {
    pub fn limit(stock: usize, side: Side, price: Price, qty: Qty) -> Action {
        Action::Limit {
            stock,
            side,
            price,
            qty,
            tif: Tif::Gtc,
            cid: 0,
        }
    }
    pub fn ioc(stock: usize, side: Side, price: Price, qty: Qty) -> Action {
        Action::Limit {
            stock,
            side,
            price,
            qty,
            tif: Tif::Ioc,
            cid: 0,
        }
    }
    pub fn market(stock: usize, side: Side, qty: Qty) -> Action {
        Action::Market {
            stock,
            side,
            qty,
            cid: 0,
        }
    }
}

// ---- rules -------------------------------------------------------------

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct StockInfo {
    pub name: String,
    pub sector: usize,
    pub shares_outstanding: Qty,
    /// Rate units per ordinary payment (one tick in per-tick scenarios).
    pub initial_dividend: Money,
    pub initial_price: Price,
    pub market_loading: f64,
    pub sector_loading: f64,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct ComboRule {
    pub a: usize,
    pub a_units: Qty,
    pub b: usize,
    pub b_units: Qty,
    /// Rate units per complete set per combo period; divide by Rules::combo_scale
    /// for cents. Negative values are charged.
    pub bonus: Money,
    pub start_tick: Tick,
    pub end_tick: Tick,
}

impl ComboRule {
    pub fn sets(&self, shares: &[Qty]) -> Qty {
        (shares[self.a] / self.a_units)
            .min(shares[self.b] / self.b_units)
            .max(0)
    }
    pub fn active(&self, tick: Tick) -> bool {
        tick >= self.start_tick && tick <= self.end_tick
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct NewsLayerRules {
    pub events_per_1000_ticks: f64,
    pub change_sd: f64,
}

/// Public distribution only. Candidate identities and realized paths remain hidden.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DragonModel {
    #[default]
    Pulses,
    Trend,
    /// Persistent, phased business growth; market prices are still endogenous.
    Growth,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct TrendRules {
    pub events_per_1000_ticks: f64,
    /// Trend: hidden drift amplitude over a full game. Growth: latent log growth
    /// range near the late peak, before business cycles and disclosure lag.
    /// Neither is a guaranteed realized dividend or market-price target.
    pub growth_log_bias: (f64, f64),
    pub step_sd: f64,
    pub max_step: f64,
}

impl Default for TrendRules {
    fn default() -> Self {
        Self {
            events_per_1000_ticks: 20.0,
            growth_log_bias: (1.0, 1.5),
            step_sd: 0.018,
            max_step: 0.04,
        }
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct DragonRules {
    #[serde(default)]
    pub model: DragonModel,
    #[serde(default)]
    pub trend: Option<TrendRules>,
    pub probability: f64,
    pub candidates: usize,
    /// No news depending on the selected winner is disclosed before this tick.
    pub divergence_tick: Tick,
    /// Legacy Pulses only: peak additional dividend in initial-rate multiples.
    /// Trend has no fixed peak and ignores this compatibility field.
    pub peak_extra: (f64, f64),
}

/// Public dividend-process distribution. Realized retention and suspension paths
/// are private world state, never company labels in an observation.
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct DividendRiskRules {
    /// Independent review spacing as fractions of the game length.
    pub review_fraction: (f64, f64),
    pub impairment_probability: f64,
    pub suspension_probability: f64,
    pub recovery_probability: f64,
    /// Fraction of the last unimpaired level retained after a cut / recovery.
    pub impaired_retention: (f64, f64),
    pub recovered_retention: (f64, f64),
    /// Release a changed level in four dividend updates over this duration.
    pub adjustment_fraction: f64,
}

impl Default for DividendRiskRules {
    fn default() -> Self {
        Self {
            review_fraction: (0.12, 0.28),
            impairment_probability: 0.22,
            suspension_probability: 0.06,
            recovery_probability: 0.18,
            impaired_retention: (0.02, 0.30),
            recovered_retention: (0.35, 0.85),
            adjustment_fraction: 0.025,
        }
    }
}

/// Known distribution for this holder. Each reset independently draws a rate
/// for each stock. Last effective rates persist throughout the post-close tail.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct HolderContract {
    /// Fixed cash amount per share per tick, in dividend_scale units per cent.
    pub rate_range: (Money, Money),
    #[serde(default)]
    pub min_quote_cents: Price,
    pub reset_ticks: Tick,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Rules {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub holder_contract: Option<HolderContract>,
    pub stocks: Vec<StockInfo>,
    pub sectors: Vec<String>,
    pub combos: Vec<ComboRule>,
    pub ticks_total: Tick,
    pub tick_size: Price,
    pub dividend_period: Tick,
    /// Ordinary dividend/news rate units per cent. No per-account remainder is kept.
    pub dividend_scale: i64,
    pub combo_period: Tick,
    /// Combo rate units per cent. Round each account/rule total, without carry.
    #[serde(default = "default_combo_scale")]
    pub combo_scale: i64,
    /// Duration of one terminal-payment unit used by the hidden range and hints.
    pub terminal_payment_ticks: Tick,
    pub min_dividend: Money,
    pub trade_fee_bps: i64,
    /// Cents per share per side, including fills at the lowest permitted price.
    #[serde(default)]
    pub min_fee_per_share: Money,
    pub idle_period: Tick,
    pub idle_rate: f64,
    pub credit_ratio: f64,
    /// "both" | "maker" | "taker"
    pub credit_side: String,
    pub max_leverage: f64,
    pub maintenance_leverage: f64,
    pub loan_rate: f64,
    pub interest_period: Tick,
    pub mark_window: Tick,
    pub max_actions_per_tick: usize,
    pub max_open_orders: usize,
    pub book_depth: usize,
    pub news_market: NewsLayerRules,
    pub news_sector: NewsLayerRules,
    pub news_stock: NewsLayerRules,
    pub news_lead_ticks: Tick,
    /// [offset from first reveal, cumulative fraction informed]
    pub news_stages: Vec<(Tick, f64)>,
    /// Range width at each private stage, in units of the event's uncertainty scale.
    /// Legacy normal news uses `max(dividend, initial / 2) * loading * change_sd * size_mult`;
    /// legacy pulse news uses `max(abs(delta) / 2, initial * news_stock.change_sd)`.
    /// Trend updates use the same uncertainty formula as ordinary stock news.
    /// With dividend_risk, ordinary shocks use their lognormal standard deviation,
    /// scaled by retention; retention updates use max(half absolute change,
    /// max(previous, next dividend) * stock change_sd).
    /// The true change sits at a uniformly random position inside each account's range.
    pub news_range_widths: Vec<f64>,
    #[serde(default)]
    pub dragon: Option<DragonRules>,
    /// When present, ordinary shocks are multiplicative and persistent dividend
    /// impairment/suspension scales the entire path, including dragon growth.
    #[serde(default)]
    pub dividend_risk: Option<DividendRiskRules>,
    pub season_calm_to_turbulent: f64,
    pub season_turbulent_to_calm: f64,
    pub season_turbulent_rate_mult: f64,
    pub season_turbulent_size_mult: f64,
    pub max_tick_skew: Tick,
    pub skip_decision_lag: Tick,
    /// A lagging bot is skipped only when six of its last eight calls exceed this
    /// many microseconds. 0 selects the legacy lag-only policy. Not a hard timeout.
    pub decision_budget_us: u64,
    /// Liquidation period length in ticks after trading ends.
    pub terminal_ticks: Tick,
    /// The number of terminal-payment units (each `terminal_payment_ticks` long) is drawn uniformly from
    /// `terminal_payments_min..=terminal_payments_max` at the start and not announced.
    pub terminal_payments_min: i64,
    pub terminal_payments_max: i64,
    /// (tick, width): at each of these ticks every account privately receives its own range
    /// `[low, low + width]` that contains the true number of terminal payments, with the
    /// truth at a random position. Ranges are delivered in `Observation::terminal_hints`.
    pub terminal_hints: Vec<(Tick, i64)>,
    /// Inventory-market accounts receive their own dealer_close_cash or retail_tail_cash objective.
    pub objective: String,
}

fn default_combo_scale() -> i64 {
    1
}

/// Round positive payouts and negative charges symmetrically, halves away from zero.
fn rounded_combo(amount: i128, scale: i64) -> Money {
    let magnitude = (amount.abs() + i128::from(scale / 2)) / i128::from(scale);
    (amount.signum() * magnitude) as Money
}

impl Rules {
    /// Cents per share per ordinary payment, before rounding an account's total.
    pub fn dividend_cents(&self, rate: Money) -> f64 {
        rate as f64 / self.dividend_scale as f64
    }

    /// Single payment estimate to the nearest cent. Private contracts keep
    /// fractional carry on the account/stock ledger across ticks and sales.
    pub fn dividend_payment(&self, shares: Qty, rate: Money) -> Money {
        rounded_combo(i128::from(shares) * i128::from(rate), self.dividend_scale)
    }

    pub fn terminal_dividend_payments(&self, units: f64) -> f64 {
        units * (self.terminal_payment_ticks / self.dividend_period) as f64
    }

    pub fn combo_cents(&self, rate: Money) -> f64 {
        rate as f64 / self.combo_scale as f64
    }

    /// Round the entire position in this combo, not each individual set.
    pub fn combo_payment(&self, sets: Qty, rate: Money) -> Money {
        if sets == 0 || rate == 0 {
            return 0;
        }
        rounded_combo(i128::from(sets) * i128::from(rate), self.combo_scale)
    }

    pub fn terminal_combo_payments(&self, units: f64) -> f64 {
        units * (self.terminal_payment_ticks / self.combo_period) as f64
    }

    /// The final executed tick. Trading and world settlement use 0..ticks_total.
    pub fn last_tick(&self) -> Tick {
        self.ticks_total.saturating_sub(1)
    }

    /// Percentage component only. Use fill_fee for the full charge.
    pub fn trade_fee(&self, notional: Money) -> Money {
        ((notional as i128 * self.trade_fee_bps as i128 + 9_999) / 10_000) as Money
    }
    /// Single-side charge for one execution.
    pub fn fill_fee(&self, price: Price, qty: Qty) -> Money {
        self.trade_fee(price * qty)
            .max(self.min_fee_per_share * qty)
    }

    /// Cash reserved per share by a buy order (price plus worst-case fee).
    pub fn buy_reserve_per_share(&self, price: Price) -> Money {
        price + ((price * self.trade_fee_bps + 9_999) / 10_000).max(self.min_fee_per_share)
    }
    /// Value at the end of the game of holding these shares with the given dividends and
    /// `n` terminal-payment units. Ordinary and combo cash flows use their own periods.
    pub fn terminal_value(&self, shares: &[Qty], dividends: &[Money], n: i64) -> Money {
        let payments = n as i128 * (self.terminal_payment_ticks / self.dividend_period) as i128;
        let mut v: Money = shares
            .iter()
            .zip(dividends)
            .map(|(s, d)| {
                rounded_combo(
                    i128::from(*s) * i128::from(*d) * payments,
                    self.dividend_scale,
                )
            })
            .sum();
        for c in &self.combos {
            if c.active(self.last_tick()) {
                // Round terminal cash flow once after aggregating future periods.
                v += rounded_combo(
                    i128::from(c.sets(shares))
                        * i128::from(c.bonus)
                        * i128::from(n)
                        * i128::from(self.terminal_payment_ticks / self.combo_period),
                    self.combo_scale,
                );
            }
        }
        v
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Start {
    pub account: String,
    pub owner: String,
    pub account_index: usize,
    pub n_accounts: usize,
    /// This account's multiplier of the global private news-stage probabilities.
    /// Public delivery and the precision/timing of every stage stay unchanged.
    #[serde(default = "default_news_multiplier")]
    pub news_multiplier: f64,
    #[serde(default)]
    pub forecast_access: ForecastAccess,
    /// Deterministic bot RNG seed, not a security boundary. Reviewed bots must
    /// not use its relation to the world seed to reconstruct hidden information.
    pub seed: u64,
    pub params: BTreeMap<String, f64>,
    pub cash: Money,
    pub shares: Vec<Qty>,
    pub rules: Rules,
}

impl Start {
    pub fn param(&self, key: &str, default: f64) -> f64 {
        self.params.get(key).copied().unwrap_or(default)
    }
}

fn default_news_multiplier() -> f64 {
    1.0
}

/// Optional extra private research. Independent of ordinary disclosure stages.
#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct ForecastAccess {
    /// Maximum ticks before the actual dividend change. Zero disables research.
    pub horizon: Tick,
    /// Probability of receiving each eligible event (not all future events).
    pub coverage: f64,
    /// Interval width in event standard deviations; zero means exact research.
    pub range_width: f64,
}

impl Default for ForecastAccess {
    fn default() -> Self {
        Self {
            horizon: 0,
            coverage: 0.0,
            range_width: 3.0,
        }
    }
}

// ---- observation -------------------------------------------------------

#[derive(Clone, Copy, Debug, Default, Serialize, Deserialize)]
pub struct Level {
    pub price: Price,
    pub qty: Qty,
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct BookView {
    /// Best first.
    pub bids: Vec<Level>,
    /// Best first.
    pub asks: Vec<Level>,
    /// Last trade price (initial price before any trade).
    pub last: Price,
    /// Mark price used for equity, leverage and the idle fee.
    pub mark: Price,
    /// Cash per share per ordinary payment, in dividend_scale units/cent, independent of price.
    pub dividend: Money,
}

impl BookView {
    pub fn best_bid(&self) -> Option<Price> {
        self.bids.first().map(|l| l.price)
    }
    pub fn best_ask(&self) -> Option<Price> {
        self.asks.first().map(|l| l.price)
    }
    pub fn mid(&self) -> Option<Price> {
        Some((self.best_bid()? + self.best_ask()?) / 2)
    }
}

#[derive(Clone, Copy, Debug, Serialize, Deserialize)]
pub struct Trade {
    pub tick: Tick,
    pub price: Price,
    pub qty: Qty,
    pub aggressor: Side,
}

#[derive(Clone, Copy, Debug, Serialize, Deserialize)]
pub struct Fill {
    pub order_id: OrderId,
    pub stock: usize,
    pub side: Side,
    pub price: Price,
    pub qty: Qty,
    pub fee: Money,
    /// True when this order was resting (passive side, delivered via mailbox).
    pub maker: bool,
    pub tick: Tick,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub enum AckStatus {
    Resting,
    PartialResting,
    Filled,
    PartialCancelled,
    NoFill,
    Cancelled,
    CancelledByLiquidation,
}

#[derive(Clone, Copy, Debug, Serialize, Deserialize)]
pub struct Ack {
    pub cid: u64,
    pub order_id: OrderId,
    pub status: AckStatus,
    pub remaining: Qty,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub enum RejectReason {
    TooManyActions,
    UnknownStock,
    BadQty,
    BadPrice,
    TooManyOpenOrders,
    InsufficientShares,
    InsufficientBuyingPower,
    SelfCross,
    UnknownOrder,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Reject {
    pub action: Action,
    pub reason: RejectReason,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub enum NewsLayer {
    Market,
    Sector,
    Stock,
}

/// What one account knows about a news item's effect on one stock: the change in dividend
/// rate per share is somewhere in `low..=high`, in dividend_scale units/cent.
/// Exact (`low == high`) once public; the rate changes only at effective_tick.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Change {
    pub stock: usize,
    pub low: Money,
    pub high: Money,
}

impl Change {
    pub fn mid(&self) -> f64 {
        (self.low + self.high) as f64 / 2.0
    }
}

/// A news item as delivered to one account. A privately informed account receives it again
/// at every later disclosure stage with a narrower range, and once more when it is public.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct NewsItem {
    pub id: u32,
    pub layer: NewsLayer,
    pub sector: Option<usize>,
    pub changes: Vec<Change>,
    /// Disclosure stage this delivery belongs to (index into `Rules::news_stages`).
    pub stage: usize,
    /// True for extra research; stage is then not an ordinary stage index.
    #[serde(default)]
    pub forecast: bool,
    /// Earliest ordinary disclosure, possibly AFTER this forecast was received.
    pub first_reveal_tick: Tick,
    pub public_tick: Tick,
    pub effective_tick: Tick,
    pub public: bool,
}

#[derive(Clone, Copy, Debug, Serialize, Deserialize)]
pub struct Season {
    pub turbulent: bool,
    pub rate_mult: f64,
    pub size_mult: f64,
}

#[derive(Clone, Copy, Debug, Serialize, Deserialize)]
pub enum Income {
    Dividend {
        stock: usize,
        amount: Money,
    },
    Combo {
        rule: usize,
        amount: Money,
    },
    IdleFee {
        paid: Money,
        gross: Money,
        credit: Money,
    },
    Interest {
        amount: Money,
    },
    Liquidation,
    BadDebtWrittenOff {
        amount: Money,
    },
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct OpenOrder {
    pub order_id: OrderId,
    pub stock: usize,
    pub side: Side,
    pub price: Price,
    /// Remaining quantity as this account knows it (fills from the mailbox may be pending).
    pub remaining: Qty,
    pub placed_tick: Tick,
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct IdleEstimate {
    pub period_end_tick: Tick,
    pub avg_equity: Money,
    pub fee: Money,
    pub credit: Money,
    pub due: Money,
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct AccountView {
    /// Negative cash is a loan.
    pub cash: Money,
    pub shares: Vec<Qty>,
    pub sellable: Vec<Qty>,
    pub equity: Money,
    pub gross: Money,
    pub leverage: f64,
    /// Remaining notional this account may add in buy orders.
    pub buying_power: Money,
    pub reserved_buy: Money,
    pub idle: IdleEstimate,
    pub interest_estimate: Money,
}

/// Optional, opt-in sharing within one named group. Latest settled observations,
/// without an artificial delay or global synchronization. No identities or news.
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct SocialView {
    /// Exponential profit memory, in personal ticks (not a delivery delay).
    pub memory_ticks: f64,
    pub peers: usize,
    /// Recent stock P&L / initial account equity, including paid dividends and
    /// actual trade fees, excluding non-trading share burns and cash idle fees.
    pub own_stock: Vec<f64>,
    /// Equally weighted mean of OTHER group members, including inactive members.
    pub peer_stock: Vec<f64>,
    /// Recent whole-account equity change / initial equity, net of all costs.
    /// Debt forgiveness is excluded. Only this account's net result is exposed.
    pub own_net: f64,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Observation {
    pub tick: Tick,
    pub ticks_total: Tick,
    pub reference_tick: Tick,
    pub season: Season,
    pub account: AccountView,
    pub open_orders: Vec<OpenOrder>,
    pub books: Vec<BookView>,
    /// Public trades per stock since the last decision (capped).
    pub trades: Vec<Vec<Trade>>,
    /// Ticks skipped since the last decision (because this bot fell behind).
    pub skipped: u32,
    pub fills: Vec<Fill>,
    pub acks: Vec<Ack>,
    pub rejects: Vec<Reject>,
    pub news: Vec<NewsItem>,
    pub season_changes: Vec<(Tick, bool)>,
    pub income: Vec<Income>,
    /// Private ranges (low, high) for the number of terminal payments received this tick.
    pub terminal_hints: Vec<(i64, i64)>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub social: Option<SocialView>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct FinalResult {
    pub equity: Money,
    pub rank: usize,
    pub percentile: f64,
}

/// Current exogenous amount per share, in units of 1/dividend_scale cent.
/// The sample is generated even without shares. Neither field is a cash balance.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct DividendSample {
    pub center: i32,
    pub realized: i32,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct DividendTotals {
    pub positive: usize,
    pub centers: i64,
    pub realized: i64,
}

/// Borrowed by authorized zero-dividend seats for this decision only. The sums
/// exclude zero-contract seats. Rows include them (all zeros) in account order.
pub struct DividendPanel<'a> {
    pub tick: Tick,
    pub earners: usize,
    pub totals: &'a [DividendTotals],
    pub rows: &'a [DividendSample],
}

impl<'a> DividendPanel<'a> {
    pub fn account(&self, idx: usize) -> Option<&'a [DividendSample]> {
        let width = self.totals.len();
        let offset = idx.checked_mul(width)?;
        self.rows.get(offset..offset.checked_add(width)?)
    }
}

/// Private dividend strategies can opt out of building a full order book while
/// waiting. During these ticks only their signal filters run, with no actions.
/// This is independent of a slow strategy missing a tick altogether.
pub struct DividendRest<'a> {
    pub tick: Tick,
    pub marks: &'a [Price],
    pub samples: &'a [Money],
    pub panel: Option<DividendPanel<'a>>,
}

/// Public risk limits for the optional revolving mandates in dividend-lab.
/// Individual cutoffs, balances, and the roster are not strategy inputs.
#[derive(Clone, Copy, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct DividendTurnover {
    pub floor_pct: u32,
    pub loss_bps: [u32; 2],
    #[serde(default)]
    pub active_loss_bps: Option<[u32; 2]>,
    #[serde(default)]
    pub review_ticks: Option<[Tick; 2]>,
    #[serde(default)]
    pub retain_core: bool,
    pub unwind_pct: u32,
    pub min_tenure: Tick,
    pub confirm_ticks: Tick,
    pub unwind_ticks: Tick,
    pub vacancy_ticks: [Tick; 2],
}

/// Terminal status. Counts of missed windows are cumulative for the mandate.
#[derive(Clone, Copy, Debug, Serialize)]
pub struct DividendTenure {
    pub generation: u32,
    pub entered: Tick,
    pub initial_equity: Money,
    pub reviewed: Tick,
    pub review_equity: Money,
    pub loss_bps: u32,
    pub active_loss_bps: Option<u32>,
    pub state: &'static str,
    pub vacant: Tick,
    pub vacant_decisions: Tick,
}

/// A desk may only receive its own cumulative, already settled amounts.
/// Cash flows are in cents. No future terms or counterparty information.
#[derive(Clone, Copy, Debug, Default, Serialize)]
pub struct DividendStatement {
    /// This account's own scheduled principal repayment, including arrears.
    /// No other mandates, future deposits, or prices are disclosed.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub redemption: Option<Money>,
    pub deposited: Money,
    pub withdrawn: Money,
    pub rebates: Money,
    pub paid: Money,
    pub combo: Money,
    pub fees: Money,
    pub trades: u64,
    pub notional: Money,
    pub bad_debt: Money,
}

/// A completed session of public prints. No marks, private income or orders.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct DividendBar {
    pub high: Price,
    pub low: Price,
    pub close: Price,
}

/// Only sessions already published by the exchange are available. Day zero
/// is the first session. A day with no trades has no candle.
pub trait DividendHistory: Send + Sync {
    fn period(&self) -> Tick;
    fn bar(&self, stock: usize, day: Tick) -> Option<DividendBar>;
}

/// Private-market policy metadata for diagnostics. Price signals are private
/// to the policy during trading.
#[derive(Clone, Copy, Debug, Default, Serialize)]
pub struct DividendPolicy {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub opening_style: Option<&'static str>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub tenure: Option<DividendTenure>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub confirm_value: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub short_trend: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub classic_trail: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub turtle_reset: Option<bool>,
    pub style: &'static str,
    pub source: &'static str,
    pub trading_only: bool,
    pub price_memory: Tick,
    /// Personal cash-flow valuation horizon, never a forecast of rights expiry.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub income_horizon: Option<Tick>,
    pub valuation_interval: Tick,
    pub updates: Tick,
    pub entry_bps: u32,
    pub exit_bps: u32,
    pub drawdown_limit_bps: u32,
    pub relative_risk: bool,
    pub cooldown: Tick,
    pub worst_drawdown_bps: u32,
    pub risk_events: Tick,
    pub defensive_ticks: Tick,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub paced_sells: Option<Tick>,
    pub bid_ticks: Tick,
    pub ask_ticks: Tick,
}

/// A trading strategy. Created by a factory from `Start`.
pub trait Bot: Send {
    /// Only for isolated, single-worker dividend experiments. Unsupported
    /// strategies must stop the fork rather than restart with empty memory.
    #[cfg(feature = "dividend-branch-audit")]
    fn dividend_fork(&self) -> Option<Box<dyn Bot>> {
        None
    }

    fn on_tick(&mut self, obs: &Observation) -> Vec<Action>;
    /// Own current five-stock entitlements, on first observation or a change.
    /// Bit zero is stock 0. No dates or other accounts' rights are disclosed.
    fn on_dividend_rights(&mut self, _active: u8) {}
    /// Advance this account's own calendar to the actual personal tick.
    /// A true result replaces this decision by a passive update.
    fn dividend_waiting(&mut self, _tick: Tick) -> bool {
        false
    }
    /// An eligible vacant desk is about to start its next generation.
    fn dividend_admission(&self) -> Option<u32> {
        None
    }
    fn on_dividend_statement(&mut self, _statement: DividendStatement) {}
    fn on_dividend_rest(&mut self, _rest: DividendRest<'_>) {}
    fn on_dividend_panel(&mut self, obs: &Observation, _panel: DividendPanel<'_>) -> Vec<Action> {
        self.on_tick(obs)
    }
    /// Optional post-decision diagnostic. Only read by an opt-in audit.
    fn dividend_estimate(&self, _stock: usize) -> Option<f64> {
        None
    }
    fn dividend_policy(&self) -> Option<DividendPolicy> {
        None
    }
    fn on_end(&mut self, _result: &FinalResult) {}
}
