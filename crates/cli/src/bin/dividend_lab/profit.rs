//! Optional post-trade study. The seller's own fills are consumed once, in
//! delivery order, and attributed to their match tick even across a rest.
//! A profitable disposal is not evidence of the trader's intention.
use anyhow::Result;
use bot_api::{Action, Fill, Money, Observation, Price, Qty, Side, Tick, Tif};
use bots::dividend_lab::styles::{EXIT_TAG, PROFIT_TAG, RELEASE_TAG, TRAIL_TAG};
use market::account::Account;
use serde::Serialize;
use std::{
    io::{BufWriter, Write},
    path::Path,
    sync::Mutex,
};

#[path = "profit_rights.rs"]
mod rights;
const SCALE: i128 = 1_000_000;

// The basis belongs to the funded account. Changing its operator is not a trade.
#[derive(Clone, Copy, Default)]
struct Basis {
    qty: Qty,
    average: i128,
}

impl Basis {
    fn add(&mut self, f: &Fill) {
        let total = self.average * i128::from(self.qty)
            + (i128::from(f.price) * i128::from(f.qty) + i128::from(f.fee)) * SCALE;
        self.qty += f.qty;
        let n = i128::from(self.qty);
        self.average = (total + n - 1) / n;
    }

    fn dispose(&mut self, f: &Fill) -> bool {
        assert!(self.qty >= f.qty && f.qty > 0);
        let gain = (i128::from(f.price) * SCALE - self.average) * i128::from(f.qty)
            - i128::from(f.fee) * SCALE;
        self.qty -= f.qty;
        if self.qty == 0 {
            self.average = 0;
        }
        gain > 0
    }
}

#[derive(Clone, Default, Serialize)]
struct Bar {
    bought: Qty,
    sold: Qty,
    active: Qty,
    at_gain: Qty,
    active_gain: Qty,
    trend_asks: Qty,
    trend_hits: Qty,
    trend_gains: Qty,
    recipient_hits: Qty,
    release: Qty,
    chase_exit: Qty,
    attempts: u64,
    offered: Qty,
    taken: Qty,
    trailing: Qty,
    net_floor_cents: i128,
    #[serde(skip_serializing_if = "Option::is_none")]
    rights_held: Option<Qty>,
    rights_net: Qty,
    rights_switch: Qty,
    loss_hits: Qty,
    grant_buys: Qty,
}

#[derive(Serialize)]
struct Ticket {
    trailing: bool,
    tick: Tick,
    stock: usize,
    account: usize,
    strategy: &'static str,
    held: Qty,
    cost: Money,
    bid: Price,
    offered: Qty,
    filled: Qty,
    turnover_cents: i128,
    fee_cents: Money,
    floor_cents: i128,
}

struct Data {
    windows: Option<rights::Windows>,
    accounts: Vec<[Basis; 5]>,
    bars: [Vec<Bar>; 5],
    tickets: Vec<Ticket>,
    fills: Vec<u64>,
    prior: Vec<Option<(&'static str, bool)>>,
}

impl Data {
    fn receive(&mut self, i: usize, fills: &[Fill], style: Option<(&str, bool)>) {
        self.fills[i] += fills.len() as u64;
        for f in fills {
            let b = &mut self.bars[f.stock][(f.tick / 5) as usize];
            let basis = &mut self.accounts[i][f.stock];
            if f.side == Side::Buy {
                if let Some(w) = &mut self.windows {
                    w.trade(i, f, false, b);
                }
                b.bought += f.qty;
                basis.add(f);
                continue;
            }
            let gain = basis.dispose(f);
            if let Some(w) = &mut self.windows {
                w.trade(i, f, gain, b);
            }
            b.sold += f.qty;
            if gain {
                b.at_gain += f.qty;
            }
            if matches!(style, Some(("trend", _))) {
                b.trend_asks += f.qty;
            }
            if !f.maker {
                b.active += f.qty;
                if gain {
                    b.active_gain += f.qty;
                }
                if matches!(style, Some((_, false))) {
                    b.recipient_hits += f.qty;
                }
                if matches!(style, Some(("trend", _))) {
                    b.trend_hits += f.qty;
                    if gain {
                        b.trend_gains += f.qty;
                    }
                }
            }
        }
    }

    fn orders(&mut self, a: &Account, o: &Observation, actions: &[Action]) {
        for act in actions {
            let Action::Limit {
                cid,
                stock,
                price,
                side: Side::Sell,
                qty,
                tif: Tif::Ioc,
            } = *act
            else {
                continue;
            };
            if cid & (PROFIT_TAG | RELEASE_TAG | EXIT_TAG | TRAIL_TAG) == 0 {
                continue;
            }
            let ack = a.inbox.acks.iter().find(|x| x.cid == cid);
            assert!(ack.is_some() || a.inbox.rejects.iter().any(|r| r.action == *act));
            let trailing = cid & TRAIL_TAG != 0;
            let cost = (cid & !(PROFIT_TAG | TRAIL_TAG)) as Money;
            let (mut filled, mut amount, mut fee) = (0, 0i128, 0);
            for f in a
                .inbox
                .fills
                .iter()
                .filter(|f| ack.is_some_and(|v| v.order_id == f.order_id))
            {
                assert!(
                    !f.maker
                        && f.side == Side::Sell
                        && f.stock == stock
                        && f.tick == o.tick
                        && f.price >= price
                );
                filled += f.qty;
                amount += i128::from(f.price) * i128::from(f.qty);
                fee += f.fee;
            }
            assert!(filled <= qty);
            let b = &mut self.bars[stock][(o.tick / 5) as usize];
            if cid & RELEASE_TAG != 0 {
                b.release += filled;
                continue;
            }
            if cid & EXIT_TAG != 0 {
                b.chase_exit += filled;
                continue;
            }
            let floor = amount - i128::from(fee) - i128::from(cost) * i128::from(filled);
            assert!(cost > 0 && (filled == 0 || floor > 0));
            b.attempts += 1;
            b.offered += qty;
            b.taken += filled;
            if trailing {
                b.trailing += filled;
            }
            b.net_floor_cents += floor;
            let policy = a.bot.as_ref().unwrap().dividend_policy().unwrap();
            self.tickets.push(Ticket {
                trailing,
                tick: o.tick,
                stock,
                account: a.idx,
                strategy: policy.style,
                held: o.account.shares[stock],
                cost,
                bid: price,
                offered: qty,
                filled,
                turnover_cents: amount,
                fee_cents: fee,
                floor_cents: floor,
            });
        }
    }
}

pub struct Study {
    data: Mutex<Data>,
}

impl Study {
    pub fn new(ticks: Tick, opening: [Price; 5], people: Vec<[Qty; 5]>) -> Self {
        let n = people.len();
        Self {
            data: Mutex::new(Data {
                windows: None,
                accounts: people
                    .iter()
                    .map(|q| {
                        std::array::from_fn(|s| Basis {
                            qty: q[s],
                            average: i128::from(opening[s]) * SCALE,
                        })
                    })
                    .collect(),
                bars: std::array::from_fn(|_| vec![Bar::default(); ticks.div_ceil(5) as usize]),
                tickets: Vec::new(),
                fills: vec![0; n],
                prior: vec![None; n],
            }),
        }
    }

    pub fn reference(&self, plan: market::dividend_lab::RightsReference) {
        let mut d = self.data.lock().unwrap();
        d.windows = Some(rights::Windows::new(plan, &d.accounts));
    }

    pub fn step(&self, a: &Account, o: &Observation, actions: &[Action]) {
        if o.fills.is_empty() && actions.is_empty() {
            return;
        }
        let mut d = self.data.lock().unwrap();
        // New operators inherit no live orders. Attribute earlier receipts
        // to the role that placed them, including those delivered on entry.
        let previous = d.prior[a.idx];
        if !o.fills.is_empty() {
            d.receive(a.idx, &o.fills, previous);
        }
        if !actions.is_empty() {
            d.prior[a.idx] = a
                .bot
                .as_ref()
                .and_then(|b| b.dividend_policy())
                .map(|p| (p.style, p.trading_only));
            d.orders(a, o, actions);
        }
    }

    pub fn finish(&self, a: &Account) {
        let mut d = self.data.lock().unwrap();
        let prior = d.prior[a.idx];
        d.receive(a.idx, &a.inbox.fills, prior);
        assert_eq!(d.fills[a.idx], a.stats.trades);
        for (s, position) in d.accounts[a.idx].iter().enumerate() {
            assert_eq!(position.qty, a.shares[s]);
        }
    }

    pub fn save(&self, dir: &Path) -> Result<()> {
        let mut d = self.data.lock().unwrap();
        let Data {
            windows,
            bars,
            accounts,
            ..
        } = &mut *d;
        if let Some(mut study) = windows.take() {
            study.save(dir, bars, accounts)?;
        }
        for row in d.bars.iter().flatten() {
            assert_eq!(row.bought, row.sold);
            assert!(
                row.taken + row.release + row.chase_exit <= row.active && row.taken <= row.offered
            );
        }
        let mut file = BufWriter::new(std::fs::File::create(dir.join("profit-bars.json"))?);
        serde_json::to_writer(&mut file, &d.bars)?;
        file.flush()?;
        let mut file = BufWriter::new(std::fs::File::create(dir.join("profit-orders.jsonl"))?);
        for t in &d.tickets {
            serde_json::to_writer(&mut file, t)?;
            writeln!(file)?;
        }
        file.flush()?;
        Ok(())
    }
}
