//! Opt-in observer. Match a tagged order to its taker fills, then check
//! against delivered receipts by order id, including late passive fills.
use anyhow::{bail, ensure, Result};
use bot_api::{Ack, Action, Fill, Observation, OrderId, Price, Qty, Side, Tick};
use bots::dividend_lab::styles::{
    CostLog, Episode, LockChanges, Pressure, CHASE_TAG, EXIT_TAG, RELEASE_TAG,
};
#[path = "inspection.rs"]
mod inspection;
use market::engine::Shared;
use serde::Serialize;
use std::{
    collections::HashMap,
    path::Path,
    sync::{Arc, Mutex},
};

#[derive(Default)]
pub struct Options {
    pub holders: Option<u32>,
    pub freeze: bool,
    pub release: Option<String>,
    pub release_from: Option<Tick>,
    pub existing_stock: Option<usize>,
    pub premium: Option<u32>,
    pub rush: Option<u32>,
    pub post_bps: Option<u32>,
    pub cap_bps: Option<u32>,
    pub ioc: bool,
    pub budget_pct: Option<u32>,
    pub breakout: bool,
    pub rush_from: Option<Tick>,
    pub exit: Option<String>,
    pub exit_from: Option<Tick>,
    pub fast_pct: Option<u32>,
}

impl Options {
    pub fn resolve(self, ticks: Tick) -> Result<Option<Pressure>> {
        let holders_pct = self.holders.unwrap_or(0);
        let rush_pct = self.rush.unwrap_or(0);
        ensure!(
            holders_pct <= 100 && rush_pct <= 100,
            "behavior percentages must be 0..100"
        );
        ensure!(
            holders_pct > 0
                || (!self.freeze
                    && self.release.is_none()
                    && self.release_from.is_none()
                    && self.existing_stock.is_none()
                    && self.premium.is_none()),
            "release options need a nonzero holder cohort"
        );
        ensure!(
            rush_pct > 0
                || (!self.breakout
                    && !self.ioc
                    && self.cap_bps.is_none()
                    && self.budget_pct.is_none()
                    && self.post_bps.is_none()
                    && self.rush_from.is_none()
                    && self.exit.is_none()
                    && self.fast_pct.is_none()
                    && self.exit_from.is_none()),
            "rush options need a nonzero flow cohort"
        );
        if holders_pct == 0 && rush_pct == 0 {
            return Ok(None);
        }
        let release = match self.release.as_deref().unwrap_or("sell") {
            "sell" => holders_pct > 0,
            "hold" => false,
            _ => bail!("expected hold or sell"),
        };
        let fast_exit = match self.exit.as_deref().unwrap_or("fast") {
            "fast" => rush_pct > 0,
            "rotate" => false,
            _ => bail!("expected rotate or fast"),
        };
        let release_from = self.release_from.unwrap_or(0);
        ensure!(
            self.existing_stock.is_none() || (release && release_from > 0),
            "--release-existing needs sell mode and a positive --release-from"
        );
        let premium_bps = self.premium.unwrap_or(0);
        let rush_from = self.rush_from.unwrap_or(0);
        let fast_exit_from = self.exit_from.unwrap_or(rush_from);
        ensure!(
            self.fast_pct.is_none_or(|p| fast_exit && p <= 100),
            "--rush-fast-pct needs fast mode and a percentage in 0..100"
        );
        ensure!(
            release_from < ticks
                && premium_bps <= 1000
                && (release || (self.premium.is_none() && self.release_from.is_none())),
            "invalid recovery time, threshold or hold-only control"
        );
        ensure!(
            rush_from <= fast_exit_from
                && fast_exit_from < ticks
                && (fast_exit || self.exit_from.is_none()),
            "invalid rush times or exit control"
        );
        let post_bps = self.post_bps.unwrap_or(0);
        ensure!(post_bps <= 100, "rush-post-bps must be 0..100");
        let cap_bps = self.cap_bps.unwrap_or(300);
        let budget_pct = self.budget_pct.unwrap_or(100);
        ensure!(
            (100..=600).contains(&cap_bps)
                && (post_bps > 0 || (!self.ioc && self.cap_bps.is_none())),
            "rush IOC control and cap (100..600) require positive post bps"
        );
        ensure!(
            (1..=200).contains(&budget_pct),
            "rush-budget-pct must be 1..200"
        );
        Ok(Some(Pressure {
            cap_bps,
            ioc: self.ioc,
            budget_pct,
            freeze: self.freeze,
            breakout: self.breakout,
            post_bps,
            holders_pct,
            release,
            release_from,
            existing_stock: self.existing_stock,
            premium_bps,
            rush_pct,
            rush_from,
            fast_exit,
            fast_exit_from,
            fast_pct: self.fast_pct,
        }))
    }
}

#[derive(Default, Clone, Serialize)]
struct Depth {
    samples: u64,
    two_sided: u64,
    spread_sum: i64,
    bid_depth: i128,
    ask_depth: i128,
}
#[derive(Default, Clone, Serialize)]
struct Bar {
    #[serde(flatten)]
    locks: LockChanges,
    #[serde(flatten)]
    book: Depth,
    buy_taker: Qty,
    trend_hit: Qty,
    trend_lift: Qty,
    release_offered: Qty,
    release_filled: Qty,
    release_to_earners: Qty,
    release_to_trend: Qty,
    release_to_fade: Qty,
    release_floor: i128,
    release_basis: i128,
    within_1pct: Qty,
    above_2pct: Qty,
    chase_offered: Qty,
    chase_filled: Qty,
    chase_passive: Qty,
    chase_from_earners: Qty,
    sprint_offered: Qty,
    sprint_filled: Qty,
    sprint_to_earners: Qty,
    sprint_to_fade: Qty,
}

struct Order {
    side: Side,
    limit: Price,
    qty: Qty,
    tag: u64,
    cost: Price,
}
impl Bar {
    fn fill(
        &mut self,
        order: &mut Order,
        side: Side,
        passive: usize,
        p: Price,
        q: Qty,
        fee: i64,
    ) -> Result<()> {
        ensure!(
            order.side == side
                && q > 0
                && q <= order.qty
                && (if side == Side::Buy {
                    p <= order.limit
                } else {
                    p >= order.limit
                }),
            "ambiguous pressure IOC"
        );
        order.qty -= q;
        match order.tag {
            RELEASE_TAG => {
                let floor = i128::from(p - order.cost) * i128::from(q) - i128::from(fee);
                ensure!(order.cost > 0 && floor >= 0, "underwater recovery sale");
                self.release_floor += floor;
                let basis = i128::from(order.cost) * i128::from(q);
                self.release_basis += basis;
                self.within_1pct += q * i64::from(floor * 100 <= basis);
                self.above_2pct += q * i64::from(floor * 100 >= 2 * basis);
                self.release_filled += q;
                self.release_to_earners += q * i64::from(passive < 4);
                self.release_to_trend += q * i64::from(passive == 4);
                self.release_to_fade += q * i64::from(passive == 5);
            }
            CHASE_TAG => {
                self.chase_filled += q;
                self.chase_from_earners += q * i64::from(passive < 4);
            }
            EXIT_TAG => {
                self.sprint_filled += q;
                self.sprint_to_earners += q * i64::from(passive < 4);
                self.sprint_to_fade += q * i64::from(passive == 5);
            }
            _ => bail!("unknown tag"),
        }
        Ok(())
    }
}

type Key = (u32, Tick, usize);

const MASK: u64 = RELEASE_TAG | CHASE_TAG | EXIT_TAG;

#[derive(Default)]
struct Receipts {
    tags: HashMap<OrderId, u64>,
    fills: Vec<(u64, Fill)>,
}
impl Receipts {
    fn collect(&mut self, acks: &[Ack], fills: &[Fill]) {
        for a in acks.iter().filter(|a| a.cid & MASK != 0) {
            self.tags.insert(a.order_id, a.cid & MASK);
        }
        for f in fills {
            if let Some(&tag) = self.tags.get(&f.order_id) {
                self.fills.push((tag, *f));
            }
        }
    }
}

pub struct Study {
    pub costs: Arc<CostLog>,
    orders: Mutex<Vec<(Key, Order)>>,
    books: Vec<Mutex<Vec<Depth>>>,
    receipts: Vec<Mutex<Receipts>>,
}

impl Study {
    pub fn new(stocks: usize, ticks: Tick, n: usize, inspect: Option<usize>) -> Self {
        Self {
            receipts: (0..n).map(|_| Mutex::default()).collect(),
            costs: Arc::new(CostLog::new(stocks, ticks).inspect(inspect)),
            orders: Mutex::default(),
            books: (0..ticks.div_ceil(5))
                .map(|_| Mutex::new(vec![Depth::default(); stocks]))
                .collect(),
        }
    }

    pub fn receive(&self, idx: usize, acks: &[Ack], fills: &[Fill]) {
        if !fills.is_empty() || acks.iter().any(|a| a.cid & MASK != 0) {
            self.receipts[idx].lock().unwrap().collect(acks, fills);
        }
    }

    pub fn observe(&self, idx: usize, o: &Observation, actions: &[Action]) {
        self.receive(idx, &o.acks, &o.fills);
        // A rotating 1/64 sample of active observations. A missing side
        // contributes zero depth but never a fabricated spread.
        if (idx + o.tick as usize).is_multiple_of(64) {
            let mut bar = self.books[o.tick as usize / 5].lock().unwrap();
            for (r, b) in bar.iter_mut().zip(&o.books) {
                r.samples += 1;
                if let (Some(bid), Some(ask)) = (b.best_bid(), b.best_ask()) {
                    r.two_sided += 1;
                    r.spread_sum += ask - bid;
                }
                r.bid_depth += b
                    .bids
                    .iter()
                    .take(2)
                    .map(|x| i128::from(x.qty))
                    .sum::<i128>();
                r.ask_depth += b
                    .asks
                    .iter()
                    .take(2)
                    .map(|x| i128::from(x.qty))
                    .sum::<i128>();
            }
        }
        for action in actions {
            if let Action::Limit {
                stock,
                side,
                price,
                qty,
                cid,
                ..
            } = *action
            {
                let tag = cid & MASK;
                if tag != 0 {
                    self.orders.lock().unwrap().push((
                        (idx as u32, o.tick, stock),
                        Order {
                            side,
                            limit: price,
                            qty,
                            tag,
                            cost: (cid ^ tag) as Price,
                        },
                    ));
                }
            }
        }
    }

    pub fn save(&self, shared: &Shared<'_>, slots: &[usize], dir: &Path) -> Result<()> {
        self.inspect(shared, slots, dir)?;
        let mut bars: Vec<Vec<Bar>> = self
            .costs
            .snapshot()
            .into_iter()
            .enumerate()
            .map(|(s, series)| {
                series
                    .into_iter()
                    .enumerate()
                    .map(|(i, locks)| Bar {
                        locks,
                        book: self.books[i].lock().unwrap()[s].clone(),
                        ..Bar::default()
                    })
                    .collect()
            })
            .collect();
        let mut keys = HashMap::new();
        for (key, order) in self.orders.lock().unwrap().drain(..) {
            let (id, t, s) = key;
            let role = slots[id as usize];
            let b = &mut bars[s][t as usize / 5];
            match (order.tag, order.side, role) {
                (RELEASE_TAG, Side::Sell, 0..=2 | 4 | 5) => b.release_offered += order.qty,
                (CHASE_TAG, Side::Buy, 7) => b.chase_offered += order.qty,
                (EXIT_TAG, Side::Sell, 7) => b.sprint_offered += order.qty,
                _ => bail!("unexpected pressure tag by side or role"),
            }
            ensure!(
                keys.insert(key, order).is_none(),
                "two tagged orders on same key"
            );
        }
        ensure!(
            keys.is_empty()
                || shared
                    .accounts
                    .iter()
                    .all(|a| a.lock().stats.liquidations == 0),
            "forced sales can share a key"
        );
        for (s, m) in shared.markets.iter().enumerate() {
            for f in &m.read().tape {
                let b = &mut bars[s][f.tick as usize / 5];
                let buy = f.aggressor == Side::Buy;
                let trend = slots[f.taker as usize] == 4;
                b.buy_taker += f.qty * i64::from(buy);
                b.trend_hit += f.qty * i64::from(trend && !buy);
                b.trend_lift += f.qty * i64::from(trend && buy);
                if let Some(order) = keys.get_mut(&(f.taker, f.tick, s)) {
                    b.fill(
                        order,
                        f.aggressor,
                        slots[f.maker as usize],
                        f.price,
                        f.qty,
                        shared.rules.fill_fee(f.price, f.qty),
                    )?;
                }
            }
        }
        let mut receipts = vec![vec![[0i64; 3]; bars[0].len()]; bars.len()];
        for inbox in &self.receipts {
            for (tag, f) in inbox.lock().unwrap().fills.drain(..) {
                let i = f.tick as usize / 5;
                let r = &mut receipts[f.stock][i];
                match (tag, f.side, f.maker) {
                    (RELEASE_TAG, Side::Sell, false) => r[0] += f.qty,
                    (CHASE_TAG, Side::Buy, false) => r[1] += f.qty,
                    (EXIT_TAG, Side::Sell, false) => r[2] += f.qty,
                    (CHASE_TAG, Side::Buy, true) => bars[f.stock][i].chase_passive += f.qty,
                    _ => bail!("unexpected pressure receipt"),
                }
            }
        }
        for (stock, rows) in bars.iter().zip(&receipts) {
            let mut credit = 0;
            for (bar, r) in stock.iter().zip(rows) {
                ensure!(
                    [bar.release_filled, bar.chase_filled, bar.sprint_filled] == *r,
                    "tagged fills disagree with receipts"
                );
                credit += bar.chase_offered - bar.chase_filled - bar.chase_passive;
            }
            ensure!(credit >= 0, "passive demand exceeds orders");
        }
        std::fs::write(dir.join("pressure.json"), serde_json::to_vec(&bars)?)?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use bot_api::AckStatus;

    #[test]
    fn check_sizes_cohorts_modes_and_research_times() {
        let controls = [
            Options {
                holders: Some(50),
                existing_stock: Some(0),
                ..Default::default()
            },
            Options {
                holders: Some(30),
                existing_stock: Some(1),
                release_from: Some(3),
                release: Some("hold".to_string()),
                ..Default::default()
            },
            Options {
                rush: Some(50),
                fast_pct: Some(101),
                ..Default::default()
            },
            Options {
                rush: Some(50),
                fast_pct: Some(40),
                exit: Some("rotate".to_string()),
                ..Default::default()
            },
            Options {
                holders: Some(101),
                ..Default::default()
            },
            Options {
                holders: Some(50),
                premium: Some(1001),
                ..Default::default()
            },
            Options {
                holders: Some(30),
                release: Some("hold".into()),
                release_from: Some(10),
                ..Default::default()
            },
            Options {
                holders: Some(30),
                release_from: Some(100),
                ..Default::default()
            },
            Options {
                freeze: true,
                ..Default::default()
            },
            Options {
                rush: Some(100),
                rush_from: Some(10),
                exit_from: Some(9),
                ..Default::default()
            },
            Options {
                rush: Some(100),
                exit: Some("rotate".into()),
                exit_from: Some(10),
                ..Default::default()
            },
            Options {
                rush: Some(10),
                ioc: true,
                ..Default::default()
            },
            Options {
                rush: Some(20),
                budget_pct: Some(0),
                ..Default::default()
            },
            Options {
                breakout: true,
                ..Default::default()
            },
        ];
        for opts in controls {
            assert!(opts.resolve(100).is_err());
        }
        assert!(Options::default().resolve(100).unwrap().is_none());
        let p = Options {
            rush: Some(100),
            post_bps: Some(40),
            rush_from: Some(22),
            holders: Some(50),
            ..Default::default()
        }
        .resolve(100)
        .unwrap()
        .unwrap();
        assert_eq!(
            (
                p.fast_exit_from,
                p.release,
                p.fast_exit,
                p.cap_bps,
                p.budget_pct
            ),
            (22, true, true, 300, 100)
        );
    }

    #[test]
    fn reject_loss_overfill_and_wrong_side_and_attribute_the_actual_buyer() {
        let mut b = Bar::default();
        let mut order = Order {
            side: Side::Sell,
            limit: 1000,
            qty: 9,
            tag: RELEASE_TAG,
            cost: 1000,
        };
        assert!(b.fill(&mut order, Side::Buy, 2, 1001, 2, 2).is_err());
        b.fill(&mut order, Side::Sell, 2, 1001, 5, 5).unwrap();
        b.fill(&mut order, Side::Sell, 5, 1021, 3, 3).unwrap();
        assert_eq!(
            (order.qty, b.release_filled, b.within_1pct, b.above_2pct),
            (1, 8, 5, 3)
        );
        assert_eq!(
            (
                b.release_basis,
                b.release_floor,
                b.release_to_earners,
                b.release_to_fade
            ),
            (8000, 60, 5, 3)
        );
        assert!(b.fill(&mut order, Side::Sell, 1, 1001, 2, 2).is_err());
        assert!(b.fill(&mut order, Side::Sell, 1, 1000, 1, 1).is_err());
    }

    #[test]
    fn passive_fills_join_by_id_even_when_delivered_after_a_cancel_or_rest() {
        let mut log = Receipts::default();
        let ack = Ack {
            order_id: 8,
            cid: CHASE_TAG,
            status: AckStatus::PartialResting,
            remaining: 6,
        };
        let fill = Fill {
            order_id: 8,
            stock: 0,
            side: Side::Buy,
            price: 1401,
            qty: 3,
            fee: 3,
            maker: false,
            tick: 20,
        };
        log.collect(&[ack], &[fill]);
        log.collect(
            &[Ack {
                cid: 0,
                status: AckStatus::Cancelled,
                ..ack
            }],
            &[
                Fill {
                    maker: true,
                    tick: 31,
                    ..fill
                },
                Fill {
                    order_id: 7,
                    ..fill
                },
            ],
        );
        assert_eq!(log.fills.len(), 2);
        assert_eq!((log.fills[1].0, log.fills[1].1.tick), (CHASE_TAG, 31));
    }
}
