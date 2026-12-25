//! Optional read-only attribution. Match an IOC with the actual passive buyers
//! using (seller, personal tick, stock). A direction trader submits at most
//! one sale per decision. No history is exposed to agents or used for prices.
use anyhow::{ensure, Result};
use bot_api::{Action, Money, Observation, Qty, Side, Tick, Tif};
use bots::dividend_lab::styles::{PROFIT_TAG, TRAIL_TAG};
use market::{
    account::Account,
    dividend_lab::{LearningAudit, Member},
    engine::{MatchObserver, Shared},
};
use serde::Serialize;
use std::{collections::HashMap, path::Path, sync::Mutex};

#[derive(Clone, Copy)]
struct Sale {
    stock: usize,
    tick: Tick,
    seller: u32,
    trailing: bool,
    entry: Money,
    limit: Money,
    qty: Qty,
}

pub struct Attribution<'a> {
    audit: Option<&'a LearningAudit>,
    study: Option<&'a super::pressure::Study>,
    sales: Mutex<Vec<Sale>>,
}

impl MatchObserver for Attribution<'_> {
    fn step(
        &self,
        a: &Account,
        tick: Tick,
        observation: Option<&Observation>,
        actions: &[Action],
        gross: Money,
    ) {
        if let Some(audit) = self.audit {
            audit.step(a, tick, observation, actions, gross);
        }
        if let (Some(study), Some(o)) = (self.study, observation) {
            study.observe(a.idx, o, actions);
        }
        for action in actions {
            if let Action::Limit {
                cid,
                stock,
                price,
                side: Side::Sell,
                qty,
                tif: Tif::Ioc,
            } = *action
            {
                if cid & (PROFIT_TAG | TRAIL_TAG) != 0 {
                    self.sales.lock().unwrap().push(Sale {
                        stock,
                        tick,
                        seller: a.idx as u32,
                        trailing: cid & TRAIL_TAG != 0,
                        entry: (cid & !(PROFIT_TAG | TRAIL_TAG)) as Money,
                        limit: price,
                        qty,
                    });
                }
            }
        }
    }

    fn finish(&self, a: &Account) {
        if let Some(study) = self.study {
            study.receive(a.idx, &a.inbox.acks, &a.inbox.fills);
        }
        if let Some(audit) = self.audit {
            audit.finish(a);
        }
    }
}

#[derive(Serialize, Default, Clone)]
struct Flow {
    volume: Qty,
    trend_buy: Qty,
    trend_sell: Qty,
    trend_to_earner: Qty,
    earner_to_trend: Qty,
    outsider_to_earner: Qty,
    earner_to_outsider: Qty,
    earner_bid_fills: Qty,
    earner_ask_fills: Qty,
    spread_passive: Qty,
    spread_active: Qty,
    maker_passive: Qty,
    maker_active: Qty,
    maker_net: Qty,
    profit_attempts: u64,
    profit_offered: Qty,
    profit_filled: Qty,
    profit_to_earner: Qty,
    profit_to_fade: Qty,
    profit_to_spread: Qty,
    profit_to_maker: Qty,
    profit_to_trend: Qty,
    profit_to_flow: Qty,
    profit_to_seats: Qty,
    profit_floor_cents: i128,
}

fn slot(m: &Option<Member>) -> usize {
    m.map_or(8, |x| x.style_slot + 4 * usize::from(x.trading_only))
}

impl Flow {
    fn trade(&mut self, buyer: usize, seller: usize, buy_taker: bool, qty: Qty) {
        self.volume += qty;
        self.trend_buy += qty * i64::from(buyer == 4);
        self.trend_sell += qty * i64::from(seller == 4);
        self.trend_to_earner += qty * i64::from(buyer < 4 && seller == 4);
        self.earner_to_trend += qty * i64::from(buyer == 4 && seller < 4);
        self.outsider_to_earner += qty * i64::from(buyer < 4 && seller >= 4);
        self.earner_to_outsider += qty * i64::from(buyer >= 4 && seller < 4);
        self.earner_bid_fills += qty * i64::from(buyer < 4 && !buy_taker);
        self.earner_ask_fills += qty * i64::from(seller < 4 && buy_taker);
        let (maker, taker) = if buy_taker {
            (seller, buyer)
        } else {
            (buyer, seller)
        };
        self.spread_passive += qty * i64::from(maker == 6);
        self.spread_active += qty * i64::from(taker == 6);
        self.maker_passive += qty * i64::from(maker == 9);
        self.maker_active += qty * i64::from(taker == 9);
        self.maker_net += qty * (i64::from(buyer == 9) - i64::from(seller == 9));
    }

    fn matched(
        &mut self,
        sale: &mut Sale,
        buyer: usize,
        price: Money,
        qty: Qty,
        fee: Money,
    ) -> Result<()> {
        ensure!(
            price >= sale.limit && qty > 0 && qty <= sale.qty,
            "ambiguous tagged exit"
        );
        sale.qty -= qty;
        let margin = i128::from(price - sale.entry) * i128::from(qty) - i128::from(fee);
        ensure!(margin > 0, "sale below the net profit floor");
        self.profit_floor_cents += margin;
        self.profit_filled += qty;
        let count = match buyer {
            0..=3 => &mut self.profit_to_earner,
            4 => &mut self.profit_to_trend,
            5 => &mut self.profit_to_fade,
            6 => &mut self.profit_to_spread,
            9 => &mut self.profit_to_maker,
            7 => &mut self.profit_to_flow,
            _ => &mut self.profit_to_seats,
        };
        *count += qty;
        Ok(())
    }
}

impl<'a> Attribution<'a> {
    pub fn new(
        audit: Option<&'a LearningAudit>,
        study: Option<&'a super::pressure::Study>,
    ) -> Self {
        Self {
            audit,
            study,
            sales: Mutex::default(),
        }
    }

    pub fn save(
        &self,
        shared: &Shared<'_>,
        members: &[Option<Member>],
        makers: &[bool],
        dir: &Path,
    ) -> Result<()> {
        let slots: Vec<_> = members
            .iter()
            .zip(makers)
            .map(|(m, &dealer)| if dealer { 9 } else { slot(m) })
            .collect();
        if let Some(study) = self.study {
            study.save(shared, &slots, dir)?;
        }
        let mut bars = vec![
            vec![Flow::default(); shared.cfg.ticks.div_ceil(5) as usize];
            shared.markets.len()
        ];
        let mut keys = HashMap::new();
        for item in self.sales.lock().unwrap().drain(..) {
            let b = &mut bars[item.stock][item.tick as usize / 5];
            b.profit_attempts += 1;
            b.profit_offered += item.qty;
            ensure!(
                (if item.trailing {
                    slots[item.seller as usize] < 4
                } else {
                    slots[item.seller as usize] == 4
                }) && keys
                    .insert((item.seller, item.tick, item.stock), item)
                    .is_none(),
                "exit must have one eligible tagged seller per key"
            );
        }
        // A forced sale could otherwise share the same key.
        ensure!(
            keys.is_empty()
                || shared
                    .accounts
                    .iter()
                    .all(|a| a.lock().stats.liquidations == 0),
            "tagged-exit attribution cannot disambiguate forced sales"
        );
        for (s, market) in shared.markets.iter().enumerate() {
            for trade in &market.read().tape {
                let b = &mut bars[s][trade.tick as usize / 5];
                let buy_taker = trade.aggressor == Side::Buy;
                let maker = slots[trade.maker as usize];
                let taker = slots[trade.taker as usize];
                let (buyer, seller) = if buy_taker {
                    (taker, maker)
                } else {
                    (maker, taker)
                };
                b.trade(buyer, seller, buy_taker, trade.qty);
                if !buy_taker && seller <= 4 {
                    if let Some(sale) = keys.get_mut(&(trade.taker, trade.tick, s)) {
                        let fee = shared.rules.fill_fee(trade.price, trade.qty);
                        b.matched(sale, buyer, trade.price, trade.qty, fee)?;
                    }
                }
            }
        }
        std::fs::write(dir.join("flows.json"), serde_json::to_vec(&bars)?)?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn actual_recipients_partial_execution_and_conservative_profit() {
        let mut f = Flow::default();
        let mut order = Sale {
            seller: 5,
            trailing: false,
            stock: 0,
            tick: 2,
            entry: 1201,
            limit: 1220,
            qty: 8,
        };
        for (buyer, qty) in [(1, 3), (6, 2)] {
            f.trade(buyer, 4, false, qty);
            f.matched(&mut order, buyer, 1220, qty, qty).unwrap();
        }
        f.trade(4, 1, true, 1);
        assert_eq!(
            (order.qty, f.profit_filled, f.profit_floor_cents),
            (3, 5, 90)
        );
        assert_eq!((f.profit_to_earner, f.profit_to_spread), (3, 2));
        assert_eq!((f.trend_to_earner, f.earner_to_trend), (3, 1));
        assert_eq!((f.earner_bid_fills, f.earner_ask_fills), (3, 1));
        assert!(f.matched(&mut order, 6, 1220, 4, 4).is_err());
    }
}
