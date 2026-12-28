//! Types shared by the market engine and bots.
//!
//! Money and prices are integer cents, quantities integer shares. Dividend
//! samples use `Rules::dividend_scale` units per cent. Stocks are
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
pub struct Rules {
    pub stocks: Vec<StockInfo>,
    pub sectors: Vec<String>,
    pub combos: Vec<ComboRule>,
    pub ticks_total: Tick,
    pub tick_size: Price,
    pub dividend_period: Tick,
    /// Private dividend units per cent. Settlement keeps signed account/stock remainders.
    pub dividend_scale: i64,
    pub combo_period: Tick,
    /// Combo units per cent, with a separate signed remainder for each account/rule.
    #[serde(default = "default_combo_scale")]
    pub combo_scale: i64,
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
    pub max_tick_skew: Tick,
    pub skip_decision_lag: Tick,
    /// A lagging bot is skipped only when six of its last eight calls exceed this
    /// many microseconds. 0 selects the legacy lag-only policy. Not a hard timeout.
    pub decision_budget_us: u64,
    /// For the private dividend market this is marked_excess_vs_hold.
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
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Start {
    pub account: String,
    pub owner: String,
    pub account_index: usize,
    pub n_accounts: usize,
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

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Observation {
    pub tick: Tick,
    pub ticks_total: Tick,
    pub reference_tick: Tick,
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
    pub income: Vec<Income>,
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
