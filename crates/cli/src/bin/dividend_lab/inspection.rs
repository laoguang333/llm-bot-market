//! Optional single-stock post-run reconstruction. Aggregate bars are still
//! produced independently and compared to these data by the study runner.
use super::{Episode, Study, CHASE_TAG, EXIT_TAG, RELEASE_TAG};
use anyhow::{ensure, Result};
use bot_api::{Price, Qty, Side, Tick};
use market::book::TapeEntry;
use market::engine::Shared;
use serde::Serialize;
use std::{collections::HashMap, path::Path};

#[derive(Default, Serialize, Clone)]
struct Point {
    open: Option<Price>,
    high: Option<Price>,
    low: Option<Price>,
    close: Option<Price>,
    volume: Qty,
    cents: i128,
    sell_taker: Qty,
    net: [Qty; 10],
    chase_filled: Qty,
    chase_passive: Qty,
    sprint_filled: Qty,
    release_filled: Qty,
    moves: Vec<Move>,
}

// Preserve the print setting each new tick high or low. Summing advances
// at successive records avoids counting price bounces as a second rise.
#[derive(Clone, Serialize)]
struct Move {
    price: Price,
    buy_taker: bool,
    buyer: usize,
    seller: usize,
    chase: bool,
    ambiguous: bool,
    fast: bool,
    release: bool,
}

// The public tape has no order ids. Cross-reference tagged *receipts*.
// Repeated identical prints may mix tagged and ordinary resting orders.
// In that case we report an unknown attribution, never guess which filled.
type Signature = (u32, Tick, Price, Qty);
#[derive(Default)]
struct Passive {
    total: usize,
    tagged: usize,
}

impl Passive {
    fn classify(&self) -> (bool, bool) {
        (
            self.tagged > 0 && self.tagged == self.total,
            self.tagged > 0 && self.tagged != self.total,
        )
    }
}

fn record(
    f: &TapeEntry,
    passive: &HashMap<Signature, Passive>,
    takers: &HashMap<(u32, Tick), u64>,
    slots: &[usize],
) -> Move {
    let buy = f.aggressor == Side::Buy;
    let tag = takers.get(&(f.taker, f.tick)).copied().unwrap_or(0);
    let (chase, ambiguous) = if buy {
        (tag == CHASE_TAG, false)
    } else {
        passive[&(f.maker, f.tick, f.price, f.qty)].classify()
    };
    let (buyer, seller) = if buy {
        (f.taker, f.maker)
    } else {
        (f.maker, f.taker)
    };
    Move {
        price: f.price,
        buy_taker: buy,
        buyer: slots[buyer as usize],
        seller: slots[seller as usize],
        chase,
        ambiguous,
        fast: tag == EXIT_TAG,
        release: tag == RELEASE_TAG,
    }
}

#[derive(Serialize)]
struct Disposal {
    id: usize,
    since: Tick,
    tick: Tick,
    qty: Qty,
    price: Price,
    fee: i64,
}
#[derive(Serialize)]
struct Inspection {
    stock: usize,
    episodes: Vec<Episode>,
    sales: Vec<Disposal>,
    timeline: Vec<Point>,
}

impl Study {
    pub(super) fn inspect(&self, shared: &Shared<'_>, slots: &[usize], dir: &Path) -> Result<()> {
        let Some((stock, mut episodes)) = self.costs.finish_inspection() else {
            return Ok(());
        };
        episodes.sort_by_key(|e| (e.tick, e.id));
        let mut requests = HashMap::new();
        for e in episodes.iter().filter(|e| e.event == "offer") {
            ensure!(
                requests
                    .insert((e.id, e.tick), (e.since, e.qty, e.cost))
                    .is_none(),
                "duplicate relief offer"
            );
        }
        let mut timeline = vec![Point::default(); shared.cfg.ticks as usize];
        let takers = self
            .orders
            .lock()
            .unwrap()
            .iter()
            .filter(|((_, _, s), _)| *s == stock)
            .map(|((id, t, _), o)| ((*id, *t), o.tag))
            .collect::<HashMap<_, _>>();
        let mut passive = HashMap::<Signature, Passive>::new();
        for f in &shared.markets[stock].read().tape {
            let r = &mut timeline[f.tick as usize];
            r.open.get_or_insert(f.price);
            r.close = Some(f.price);
            r.high = Some(r.high.unwrap_or(f.price).max(f.price));
            r.low = Some(r.low.unwrap_or(f.price).min(f.price));
            r.volume += f.qty;
            r.cents += i128::from(f.qty) * i128::from(f.price);
            let signed = if f.aggressor == Side::Buy {
                f.qty
            } else {
                r.sell_taker += f.qty;
                passive
                    .entry((f.maker, f.tick, f.price, f.qty))
                    .or_default()
                    .total += 1;
                -f.qty
            };
            r.net[slots[f.taker as usize]] += signed;
            r.net[slots[f.maker as usize]] -= signed;
        }
        let mut sales = Vec::new();
        for (id, receipt) in self.receipts.iter().enumerate() {
            for &(tag, f) in &receipt.lock().unwrap().fills {
                if f.stock != stock {
                    continue;
                }
                let r = &mut timeline[f.tick as usize];
                match tag {
                    CHASE_TAG if f.maker => {
                        r.chase_passive += f.qty;
                        passive
                            .entry((id as u32, f.tick, f.price, f.qty))
                            .or_default()
                            .tagged += 1;
                    }
                    CHASE_TAG => r.chase_filled += f.qty,
                    EXIT_TAG => r.sprint_filled += f.qty,
                    RELEASE_TAG => {
                        let Some((since, open, cost)) = requests.get_mut(&(id, f.tick)) else {
                            anyhow::bail!("recovery without identified pool")
                        };
                        *open -= f.qty;
                        ensure!(
                            *open >= 0
                                && i128::from(f.price - *cost) * i128::from(f.qty)
                                    >= i128::from(f.fee),
                            "invalid pool disposal"
                        );
                        sales.push(Disposal {
                            id,
                            since: *since,
                            tick: f.tick,
                            qty: f.qty,
                            price: f.price,
                            fee: f.fee,
                        });
                        r.release_filled += f.qty;
                    }
                    _ => anyhow::bail!("unexpected request"),
                }
            }
        }
        ensure!(
            passive.values().all(|p| p.tagged <= p.total),
            "passive receipt differs from tape"
        );
        let mut ranges = vec![(Price::MAX, Price::MIN); timeline.len()];
        for f in &shared.markets[stock].read().tape {
            let (low, high) = &mut ranges[f.tick as usize];
            if f.price > *high || f.price < *low {
                *high = (*high).max(f.price);
                *low = (*low).min(f.price);
                timeline[f.tick as usize]
                    .moves
                    .push(record(f, &passive, &takers, slots));
            }
        }
        sales.sort_by_key(|r| (r.tick, r.id));
        let info = Inspection {
            stock: stock + 1,
            episodes,
            sales,
            timeline,
        };
        std::fs::write(dir.join("inspection.json"), serde_json::to_vec(&info)?)?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn indistinguishable_resting_orders_are_not_guessed() {
        let f = TapeEntry {
            maker: 2,
            taker: 0,
            tick: 9,
            price: 1222,
            qty: 4,
            aggressor: Side::Sell,
        };
        let slots = [7, 1, 7];
        let mut ledger = HashMap::from([(
            (2, 9, 1222, 4),
            Passive {
                total: 2,
                tagged: 1,
            },
        )]);
        let tags = HashMap::from([((0, 9), EXIT_TAG)]);
        let x = record(&f, &ledger, &tags, &slots);
        assert!(x.fast && x.ambiguous && !x.chase && !x.buy_taker);
        ledger.get_mut(&(2, 9, 1222, 4)).unwrap().tagged += 1;
        let y = record(&f, &ledger, &tags, &slots);
        assert!(y.fast && y.chase && !y.ambiguous);
        let a = record(
            &TapeEntry {
                aggressor: Side::Buy,
                ..f
            },
            &ledger,
            &HashMap::from([((0, 9), CHASE_TAG)]),
            &slots,
        );
        assert!(a.chase && a.buy_taker && !a.fast);
    }
}
