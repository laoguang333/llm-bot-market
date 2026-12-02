//! Private holding contracts for the four-dealer inventory market.
use crate::config::Config;
use anyhow::{bail, Result};
use bot_api::{Money, Qty, Tick};
use rand::{Rng, SeedableRng};
use rand_chacha::ChaCha8Rng;
use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct InventoryMarket {
    pub dealers: Vec<String>,
    /// Fixed cash per share per tick, in units of 1/dividend_scale cent.
    #[serde(rename = "dealer_dividend_units", alias = "dealer_rates")]
    pub dealer_rates: (Money, Money),
    #[serde(rename = "retail_dividend_units", alias = "retail_rates")]
    pub retail_rates: (Money, Money),
    pub reset_ticks: Tick,
    /// Minimum legal limit price (cents) in this scenario only.
    #[serde(default)]
    pub min_quote_cents: Money,
}

impl InventoryMarket {
    pub fn validate(&self, cfg: &Config) -> Result<()> {
        let news = &cfg.world.news;
        let (lo, hi) = cfg.terminal_payments_range();
        if self.reset_ticks == 0
            || lo != hi
            || lo == 0
            || hi > i64::from(Tick::MAX)
            || cfg.terminal_payment_ticks() != 1
            || cfg.world.dividend_period != 1
            || !cfg.combos.is_empty()
            || cfg.fees.idle_rate != 0.0
            || cfg.market.opening_spread.is_some()
            || cfg.world.dragon.enabled
            || cfg.world.dividend_risk.is_some()
            || [&news.market, &news.sector, &news.stock]
                .iter()
                .any(|n| n.events_per_1000_ticks != 0.0)
        {
            bail!("inventory_market requires a positive reset interval, fixed positive tail in ticks, per-tick private dividends, fixed opening prices and no public dividend events, combos or idle charges");
        }
        if self.dealers.is_empty()
            || self.dealers.iter().enumerate().any(|(i, name)| {
                self.dealers[..i].contains(name)
                    || !cfg.bots.iter().any(|g| g.owner.as_ref() == Some(name))
            })
        {
            bail!("inventory_market.dealers must name distinct configured owners");
        }
        if cfg.capital_redistribution.is_some() {
            bail!("inventory_market specifies dealer endowments directly");
        }
        let mut opening = None;
        for g in &cfg.bots {
            let dealer = g.owner.as_ref().is_some_and(|n| self.dealers.contains(n));
            let shares: Vec<_> = cfg
                .stocks
                .iter()
                .map(|s| *g.shares.get(&s.name).unwrap_or(&g.shares_each))
                .collect();
            if dealer {
                let endowment = (g.cash, shares);
                if endowment.1.contains(&0) || opening.as_ref().is_some_and(|v| *v != endowment) {
                    bail!("dealers require equal opening cash and equal positive allocations per stock");
                }
                opening = Some(endowment);
            } else if shares.iter().any(|&q| q != 0) {
                bail!("retail accounts must start with cash only");
            }
        }
        if self.min_quote_cents < 0
            || self.min_quote_cents > crate::config::MAX_PRICE
            || self.min_quote_cents % cfg.market.tick_size != 0
            || cfg
                .stocks
                .iter()
                .any(|s| s.initial_price < self.min_quote_cents)
        {
            bail!("inventory minimum quote must be a valid tick at or below all opening prices");
        }
        // A fraction released from carry was already earned by the account.
        // Percentage-only contracts compare the actual accrual for this tick.
        let cheapest = self.min_quote_cents.max(cfg.market.tick_size);
        let scale = i128::from(cfg.world.dividend_scale);
        let percentage = i128::from(cheapest) * i128::from(cfg.fees.trade_fee_bps) * scale;
        let cash_floor = i128::from(cfg.fees.min_fee_per_share - 1) * scale;
        for (low, high) in [self.dealer_rates, self.retail_rates] {
            let magnitude = i128::from(low).abs().max(i128::from(high).abs());
            let below_fee = if cfg.fees.min_fee_per_share == 0 {
                magnitude * 10_000 < percentage
            } else {
                // Historical contracts bound even the rounded cash release.
                magnitude <= cash_floor
            };
            if low > high || !below_fee {
                bail!("per-share dividend bounds must be ordered and below a single side's fee");
            }
        }
        Ok(())
    }

    pub fn holder(&self, cfg: &Config, seed: u64, idx: usize, owner: &str) -> Holder {
        let dealer = self.dealers.iter().any(|name| name == owner);
        let (lo, hi) = if dealer {
            self.dealer_rates
        } else {
            self.retail_rates
        };
        let mut rng = ChaCha8Rng::seed_from_u64(
            seed ^ 0x938b_af55_4e17_c61d ^ (idx as u64).wrapping_mul(0x517c_c1b7_2722_0a95),
        );
        let epochs = (0..cfg.ticks.div_ceil(self.reset_ticks))
            .map(|_| {
                (0..cfg.stocks.len())
                    .map(|_| rng.gen_range(lo..=hi))
                    .collect()
            })
            .collect();
        Holder {
            dealer,
            reset_ticks: self.reset_ticks,
            epochs,
            remainder: vec![0; cfg.stocks.len()],
        }
    }
}

pub struct Holder {
    pub dealer: bool,
    pub reset_ticks: Tick,
    pub epochs: Vec<Vec<Money>>,
    remainder: Vec<Money>,
}

impl Holder {
    pub fn objective(&self) -> &'static str {
        if self.dealer {
            "dealer_close_cash"
        } else {
            "retail_tail_cash"
        }
    }

    pub fn rates(&self, tick: Tick) -> &[Money] {
        &self.epochs[(tick / self.reset_ticks) as usize]
    }

    pub fn pay(&mut self, stock: usize, tick: Tick, qty: Qty, scale: i64) -> Money {
        let accrued = i128::from(qty) * i128::from(self.rates(tick)[stock])
            + i128::from(self.remainder[stock]);
        self.remainder[stock] = (accrued % i128::from(scale)) as Money;
        (accrued / i128::from(scale)) as Money
    }

    /// Freeze positions and the last effective rates at the close. With no further
    /// orders, an aggregate settlement equals stepping the signed carry every tick.
    pub fn tail(&self, shares: &[Qty], ticks: i64, scale: i64) -> Result<Money> {
        let rates = self.epochs.last().unwrap();
        let mut sum = 0_i128;
        for ((&qty, &rate), &carry) in shares.iter().zip(rates).zip(&self.remainder) {
            let earned = i128::from(qty) * i128::from(rate) * i128::from(ticks);
            sum += (earned + i128::from(carry)) / i128::from(scale);
        }
        Ok(Money::try_from(sum)?)
    }
}

#[derive(Clone, Debug, Serialize)]
pub struct HolderResult {
    pub dealer: bool,
    pub cash_after_tail: Money,
    pub score: Money,
}

/// Post-match only. Reconstruct dealer inventories from both sides of each fill.
/// Bucket by the taker's reported tick, even when different workers interleave.
pub(crate) fn write_evidence(shared: &crate::engine::Shared, dir: &std::path::Path) -> Result<()> {
    use std::fmt::Write;
    let stocks = &shared.cfg.stocks;
    let mut csv = String::from("account,stock,effective_tick,rate_units\n");
    let mut dealers = Vec::new();
    for (idx, acc) in shared.accounts.iter().enumerate() {
        let a = acc.lock();
        let h = a.holder.as_ref().unwrap();
        if h.dealer {
            dealers.push(idx);
        }
        for (epoch, rates) in h.epochs.iter().enumerate() {
            for (stock, rate) in stocks.iter().zip(rates) {
                writeln!(
                    csv,
                    "{},{},{},{}",
                    a.owner,
                    stock.name,
                    epoch * h.reset_ticks as usize,
                    rate
                )?;
            }
        }
    }
    std::fs::write(dir.join("holder_rates.csv"), csv)?;
    const WIDTH: Tick = 100;
    let bins = shared.cfg.ticks.div_ceil(WIDTH) as usize;
    let mut csv = String::from("tick_end,stock,dealer,shares_close,retail_shares_close,bought_from_retail,sold_to_retail,bought_from_dealers,sold_to_dealers,paid_to_retail,received_from_retail,paid_to_dealers,received_from_dealers\n");
    let mut slot = vec![None; shared.accounts.len()];
    for (i, &a) in dealers.iter().enumerate() {
        slot[a] = Some(i);
    }
    for (s, stock) in stocks.iter().enumerate() {
        let mut changes = vec![vec![[0i64; 8]; dealers.len()]; bins];
        for fill in &shared.markets[s].read().tape {
            let (buyer, seller) = match fill.aggressor {
                bot_api::Side::Buy => (fill.taker, fill.maker),
                bot_api::Side::Sell => (fill.maker, fill.taker),
            };
            let bin = &mut changes[(fill.tick / WIDTH) as usize];
            for (account, other, side) in [(buyer, seller, 0), (seller, buyer, 1)] {
                if let Some(i) = slot[account as usize] {
                    let col = side + 2 * usize::from(slot[other as usize].is_some());
                    bin[i][col] += fill.qty;
                    bin[i][4 + col] += fill.qty * fill.price;
                }
            }
        }
        let mut positions: Vec<_> = dealers
            .iter()
            .map(|&idx| shared.accounts[idx].lock().initial_shares[s])
            .collect();
        for (bucket, flows) in changes.iter().enumerate() {
            for (q, f) in positions.iter_mut().zip(flows) {
                *q += f[0] - f[1] + f[2] - f[3];
            }
            let retail = shared.initial_shares[s] - positions.iter().sum::<Qty>();
            let tick =
                ((bucket as u64 + 1) * u64::from(WIDTH)).min(u64::from(shared.cfg.ticks)) - 1;
            for ((&idx, q), f) in dealers.iter().zip(&positions).zip(flows) {
                write!(
                    csv,
                    "{tick},{},{},{q},{retail}",
                    stock.name,
                    shared.accounts[idx].lock().owner
                )?;
                for v in f {
                    write!(csv, ",{v}")?;
                }
                writeln!(csv)?;
            }
        }
        for (idx, qty) in dealers.iter().zip(positions) {
            anyhow::ensure!(
                shared.accounts[*idx].lock().shares[s] == qty,
                "dealer flow ledger mismatch"
            );
        }
    }
    std::fs::write(dir.join("inventory_flows.csv"), csv)?;
    Ok(())
}
