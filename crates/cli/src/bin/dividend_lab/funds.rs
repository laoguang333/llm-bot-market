//! The three extra accounts have identical real cash and shares, and no
//! dividend entitlement. Only an audit reconstructs their daily receipts.
use anyhow::{ensure, Context, Result};
use bot_api::{Side, Tick};
use bots::dividend_lab::activity::Sessions;
use market::{config::Config, dividend_lab::FUND_NAMES, engine::Shared};
use serde::Serialize;
use serde_json::{json, Value};
use std::path::Path;

// Each desk writes only its own scores after choosing its action. There is no
// handle to the tape or to other desks' reports in the bot's observation.
use bots::dividend_lab::funds::{Forecast, Reporter, FORECAST_DELAY, FORECAST_STRIDE};
use std::sync::{Arc, Mutex};

type Record = Arc<Mutex<Vec<(Tick, Forecast)>>>;

#[derive(Default)]
pub struct Predictions([Record; FUND_NAMES.len()]);

impl Predictions {
    pub fn reporter(&self, name: &str) -> Reporter {
        let i = FUND_NAMES.iter().position(|&n| n == name).unwrap();
        let out = Arc::clone(&self.0[i]);
        Box::new(move |t, f| out.lock().unwrap().push((t, f)))
    }

    pub fn save(&self, dir: market::dividend_lab::Reports<'_>, audit: bool) -> Result<()> {
        let mut samples = serde_json::Map::new();
        for (i, name) in FUND_NAMES.into_iter().enumerate() {
            let rows = self.0[i].lock().unwrap();
            if audit {
                ensure!(
                    rows.iter().all(|(_, f)| {
                        f[i] == [0.; 5] && f.iter().flatten().all(|v| (-1.0..=1.0).contains(v))
                    }),
                    "invalid {name} forecasts"
                );
            }
            samples.insert(name.into(), serde_json::to_value(&*rows)?);
        }
        let data = json!({
            "order": FUND_NAMES,
            "stride": FORECAST_STRIDE,
            "delay": FORECAST_DELAY,
            "horizon": FORECAST_STRIDE,
            "samples": samples,
        });
        dir.json("fund_forecasts.json", &data)?;
        Ok(())
    }
}

pub fn append(cfg: &mut Config, multiple: u32, rotation: usize) -> Result<()> {
    ensure!(
        rotation < FUND_NAMES.len() && (multiple > 0 || rotation == 0),
        "--fund-rotation needs active funds and a seat offset of 0, 1 or 2"
    );
    ensure!(
        !cfg.bots
            .iter()
            .any(|g| FUND_NAMES.contains(&g.bot.as_str())),
        "fund seats are managed by --fund-size"
    );
    if multiple == 0 {
        return Ok(());
    }
    let mut template = cfg
        .bots
        .iter()
        .find(|g| g.bot == "learner")
        .context("funds need an ordinary opening portfolio")?
        .clone();
    ensure!(
        template.cash > 0
            && template.shares_each > 0
            && template.shares.is_empty()
            && cfg
                .bots
                .iter()
                .filter(|g| g.bot == "learner")
                .all(|g| g.cash == template.cash
                    && g.shares_each == template.shares_each
                    && g.shares.is_empty()),
        "funds require uniform learner portfolios"
    );
    template.count = 1;
    template.cash = template
        .cash
        .checked_mul(multiple.into())
        .context("fund cash overflow")?;
    template.shares_each = template
        .shares_each
        .checked_mul(multiple.into())
        .context("fund shares overflow")?;
    template.params.clear();
    let mut names = FUND_NAMES;
    names.rotate_left(rotation);
    for name in names {
        template.bot = name.into();
        template.owner = Some(name.into());
        cfg.bots.push(template.clone());
    }
    Ok(())
}

pub fn score(
    summary: &mut Value,
    multiple: u32,
    rotation: usize,
    s: Sessions,
    calendar: Tick,
) -> Result<()> {
    let accounts = summary["funds"]["accounts"]
        .as_array()
        .context("missing fund accounts")?;
    ensure!(accounts.len() == FUND_NAMES.len(), "missing participant");
    let mut board = Vec::new();
    for a in accounts {
        let group = a["group"].as_str().unwrap();
        let g = &summary["groups"][group];
        let complete = a["residual_abs_shares"] == 0
            && a["bad_debt"] == 0
            && g["liquidations"] == 0
            && summary["ticks"] == calendar;
        let net = a["excess"].as_i64().unwrap();
        let initial = a["initial"].as_i64().unwrap();
        board.push(
            json!({"group":group,"complete":complete,"score":complete.then_some(net),
            "excess":net,"return_vs_hold":net as f64 / initial as f64,
            "fees":a["fees"],"trades":a["trades"],"residual_abs_shares":a["residual_abs_shares"]}),
        );
    }
    board.sort_by_key(|v| std::cmp::Reverse(v["score"].as_i64()));
    let mut prev = None;
    let mut rank = 0;
    for (i, row) in board.iter_mut().enumerate() {
        if let Some(score) = row["score"].as_i64() {
            if prev != Some(score) {
                rank = i + 1;
                prev = Some(score);
            }
            row["rank"] = rank.into();
        }
    }
    let f = &mut summary["funds"];
    f["multiple"] = multiple.into();
    f["rotation"] = rotation.into();
    f["exit_open_ticks"] = bots::dividend_lab::funds::exit_ticks(s, calendar).into();
    f["standings"] = board.into();
    Ok(())
}

pub fn print(summary: &Value) {
    let Some(rows) = summary["funds"]["standings"].as_array() else {
        return;
    };
    println!(
        "大资金对战   每家 {} 倍普通户，恢复开局股数后按扣费超额排名",
        summary["funds"]["multiple"]
    );
    for r in rows {
        let name = match r["group"].as_str().unwrap() {
            "fund_tide" => "潮汐",
            "fund_north" => "北辰",
            "fund_south" => "回澜",
            other => other,
        };
        let place = r["rank"]
            .as_u64()
            .map_or_else(|| "未完成".to_string(), |n| format!("第{n}名"));
        println!("  {place}  {name}  超额 {:+.2} 元 ({:+.2}%)  手续费 {:.2} 元  成交 {} 笔  偏离原仓 {} 股",
            r["excess"].as_i64().unwrap() as f64 / 100., 100. * r["return_vs_hold"].as_f64().unwrap(),
            r["fees"].as_i64().unwrap() as f64 / 100., r["trades"], r["residual_abs_shares"]);
    }
}

#[derive(Default, Clone, Serialize)]
struct Receipts {
    trades: i64,
    buy_qty: i64,
    sell_qty: i64,
    bought: i64,
    sold: i64,
    fees: i64,
    maker_qty: i64,
    vs_funds_qty: i64,
}

pub fn audit(shared: &Shared<'_>, summary: &Value, dir: Option<&Path>, period: Tick) -> Result<()> {
    let accounts = summary["funds"]["accounts"].as_array().unwrap();
    let mut agents = vec![None; shared.n_accounts()];
    let days = shared.cfg.ticks.div_ceil(period) as usize;
    let mut data =
        vec![vec![vec![Receipts::default(); shared.markets.len()]; days]; accounts.len()];
    for (i, a) in accounts.iter().enumerate() {
        agents[a["id"].as_u64().unwrap() as usize] = Some(i);
    }
    // Read authoritative match receipts, including the passive side and any
    // last-tick delivery. Never use requested quantities as executions.
    for (s, market) in shared.markets.iter().enumerate() {
        for trade in &market.read().tape {
            let taker = agents[trade.taker as usize];
            let maker = agents[trade.maker as usize];
            if taker.is_none() && maker.is_none() {
                continue;
            }
            let fee = shared.rules.fill_fee(trade.price, trade.qty);
            for (owner, side, passive) in [
                (taker, trade.aggressor, false),
                (maker, trade.aggressor.opposite(), true),
            ] {
                let Some(i) = owner else { continue };
                let r = &mut data[i][(trade.tick / period) as usize][s];
                r.trades += 1;
                r.fees += fee;
                if passive {
                    r.maker_qty += trade.qty;
                }
                if taker.is_some() && maker.is_some() {
                    r.vs_funds_qty += trade.qty;
                }
                match side {
                    Side::Buy => {
                        r.buy_qty += trade.qty;
                        r.bought += trade.qty * trade.price;
                    }
                    Side::Sell => {
                        r.sell_qty += trade.qty;
                        r.sold += trade.qty * trade.price;
                    }
                }
            }
        }
    }
    let mut result = serde_json::Map::new();
    for (a, receipts) in accounts.iter().zip(data) {
        let mut changes = vec![0; shared.markets.len()];
        let (mut cash, mut fees, mut trades, mut notional) = (0, 0, 0, 0);
        for day in &receipts {
            for (net, stock) in changes.iter_mut().zip(day) {
                *net += stock.buy_qty - stock.sell_qty;
                cash += stock.sold - stock.bought - stock.fees;
                fees += stock.fees;
                trades += stock.trades;
                notional += stock.sold + stock.bought;
            }
        }
        let rebate = a
            .get("statement")
            .and_then(|v| v["rebates"].as_i64())
            .unwrap_or(0);
        ensure!(
            a["inventory_change"] == json!(changes)
                && a["cash_change"] == cash + rebate
                && a["trades"] == trades
                && a["fees"] == fees
                && a["notional"] == notional,
            "fund receipts disagree with settled account {}",
            a["group"]
        );
        if dir.is_some() {
            result.insert(
                a["group"].as_str().unwrap().to_owned(),
                serde_json::to_value(receipts)?,
            );
        }
    }
    if let Some(dir) = dir {
        std::fs::write(dir.join("fund_days.json"), serde_json::to_vec(&result)?)?;
    }
    Ok(())
}
