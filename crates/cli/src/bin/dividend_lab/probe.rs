//! Optional single-worker, audited probes. Only the decisions of the three
//! real fund accounts are replaced. Exchange constraints and clocks are shared.
use anyhow::{ensure, Result};
use bot_api::{Action, Money, Observation, Side, Tick};
use bots::dividend_lab::{activity::Sessions, funds};
use market::config::Config;
use serde::Serialize;

#[derive(Debug, Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Order {
    Buy,
    Sell,
    Drop,
}

#[derive(Debug, Clone, Copy, Serialize)]
pub struct Pulse {
    pub order: Order,
    pub stock: usize,
    pub first: Tick,
    pub last: Tick,
    // Buy/sell cap in cents excluding fees, or target drop in basis points.
    pub amount: i64,
}

#[derive(Debug, Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Probe {
    Hold,
    Solo(&'static str),
    Pulse(Pulse),
}

impl Probe {
    pub fn parse(spec: &str, cfg: &Config, sessions: Sessions, calendar: Tick) -> Result<Self> {
        if spec == "hold" {
            return Ok(Self::Hold);
        }
        if let Some(key) = spec.strip_prefix("solo:") {
            let name = market::dividend_lab::FUND_NAMES
                .into_iter()
                .find(|n| n.strip_prefix("fund_") == Some(key))
                .ok_or_else(|| anyhow::anyhow!("use --fund-probe solo:tide|north|south"))?;
            return Ok(Self::Solo(name));
        }
        let syntax =
            "use --fund-probe hold, solo:tide|north|south or buy|sell|drop:S1:FIRST:LAST:CENTS_PER_FUND_OR_DROP_BPS";
        let f: Vec<_> = spec.split(':').collect();
        let [kind, name, first, last, amount] = f.as_slice() else {
            anyhow::bail!(syntax)
        };
        let order = match *kind {
            "buy" => Order::Buy,
            "sell" => Order::Sell,
            "drop" => Order::Drop,
            _ => anyhow::bail!(syntax),
        };
        let pulse = Pulse {
            order,
            stock: cfg.stock_index(name)?,
            first: first.parse()?,
            last: last.parse()?,
            amount: amount.parse()?,
        };
        ensure!(
            pulse.amount > 0 && (!matches!(order, Order::Drop) || pulse.amount < 10000),
            "invalid fund probe amount"
        );
        ensure!(
            pulse.first <= pulse.last
                && pulse.last < cfg.ticks
                && pulse.first / sessions.period == pulse.last / sessions.period
                && pulse.last % sessions.period < sessions.open_ticks().saturating_sub(1),
            "fund probe must fit within a trading session before the last open tick"
        );
        let available = |t: Tick| {
            t / sessions.period * sessions.open_ticks()
                + (t % sessions.period).min(sessions.open_ticks())
        };
        ensure!(
            calendar > cfg.ticks
                && available(calendar).saturating_sub(available(cfg.ticks))
                    >= funds::exit_ticks(sessions, calendar),
            "a trade probe needs a short prefix ending before the common unwind"
        );
        Ok(Self::Pulse(pulse))
    }

    // None leaves the selected seat on its normal, unmodified strategy.
    pub fn substitute(self, name: &str) -> Option<funds::Decision> {
        match self {
            Self::Solo(active) if name == active => None,
            Self::Pulse(plan) => {
                let mut trader = Trader::default();
                Some(Box::new(move |o| {
                    trader.order(&plan, o).into_iter().collect()
                }))
            }
            Self::Solo(_) | Self::Hold => Some(Box::new(|_| Vec::new())),
        }
    }
}

#[derive(Default)]
struct Trader {
    anchor: Option<Money>,
    spent: Money,
    done: bool,
}

impl Trader {
    fn order(&mut self, plan: &Pulse, o: &Observation) -> Option<Action> {
        if self.done || !(plan.first..=plan.last).contains(&o.tick) {
            return None;
        }
        let s = plan.stock;
        let book = &o.books[s];
        let anchor = *self.anchor.get_or_insert(book.mark);
        let side = if matches!(plan.order, Order::Buy) {
            Side::Buy
        } else {
            Side::Sell
        };
        let touch = match side {
            Side::Buy => book.best_ask(),
            Side::Sell => book.best_bid(),
        };
        let qty = if matches!(plan.order, Order::Drop) {
            // A target controls when the seller stops. Only matching can move prices.
            if book.mark * 10000 <= anchor * (10000 - plan.amount) {
                self.done = true;
                return None;
            }
            40
        } else {
            for f in &o.fills {
                if f.stock == s && f.side == side {
                    self.spent += f.price * f.qty;
                }
            }
            (plan.amount - self.spent) / touch?.max(1)
        };
        (qty > 0).then_some(Action::ioc(s, side, touch?, qty.min(40)))
    }
}
