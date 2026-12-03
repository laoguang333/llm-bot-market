//! Observe the first twenty passive units of a real, funded upgrade bid.
use crate::model::{Account, Gear, Kind};
use crate::routes::{Origin, Route};
use std::collections::BTreeMap;
use std::io::{self, Write};

pub const TARGET: i64 = 20;

pub struct Basket {
    order: u64,
    buyer: usize,
    kind: Kind,
    start: u32,
    size: i64,
    limit: i64,
    first: Option<u32>,
    filled: i64,
    end: Option<u32>,
}

pub struct Sample {
    pub basket: usize,
    pub route: Route,
}

#[derive(Default)]
pub struct BasketStudy {
    rows: Vec<Basket>,
    goals: Vec<Goal>,
    active: BTreeMap<(usize, Kind), usize>,
}

struct Goal {
    buyer: usize,
    kind: Kind,
    posted: u32,
    initial_order: u64,
    filled: i64,
    orders_filled: u32,
    last_order: Option<u64>,
    complete: Option<u32>,
}

impl BasketStudy {
    pub fn post(
        &mut self,
        order: u64,
        buyer: usize,
        gear: Gear,
        tick: u32,
        size: i64,
        limit: i64,
    ) -> Option<usize> {
        if size < TARGET {
            return None;
        }
        self.active.entry((buyer, gear.kind)).or_insert_with(|| {
            self.goals.push(Goal {
                buyer,
                kind: gear.kind,
                posted: tick,
                initial_order: order,
                filled: 0,
                orders_filled: 0,
                last_order: None,
                complete: None,
            });
            self.goals.len() - 1
        });
        let index = self.rows.len();
        self.rows.push(Basket {
            order,
            buyer,
            kind: gear.kind,
            start: tick,
            size,
            limit,
            first: None,
            filled: 0,
            end: None,
        });
        Some(index)
    }

    // Follow one non-overlapping same-kind collection per buyer across cancellations and
    // smaller replacement bids. Only seller-initiated executions of true project bids count.
    pub fn passive_fill(&mut self, buyer: usize, kind: Kind, order: u64, qty: i64, tick: u32) {
        let key = (buyer, kind);
        let Some(index) = self.active.get(&key) else {
            return;
        };
        let goal = &mut self.goals[*index];
        goal.filled += qty.min(TARGET - goal.filled);
        if goal.last_order != Some(order) {
            goal.orders_filled += 1;
            goal.last_order = Some(order);
        }
        if goal.filled == TARGET {
            goal.complete = Some(tick);
            self.active.remove(&key);
        }
    }

    pub fn write_goals(&self, close: u32, out: &mut impl Write) -> io::Result<()> {
        writeln!(
            out,
            "buyer,kind,posted,initial_order,end,filled,orders_filled,complete"
        )?;
        for g in &self.goals {
            writeln!(
                out,
                "{},{:?},{},{},{},{},{},{}",
                g.buyer,
                g.kind,
                g.posted,
                g.initial_order,
                g.complete.unwrap_or(close),
                g.filled,
                g.orders_filled,
                g.complete.is_some()
            )?;
        }
        out.flush()
    }

    pub fn cancel(&mut self, index: usize, tick: u32) {
        self.rows[index].end.get_or_insert(tick);
    }

    pub fn fill(&mut self, index: usize, retained: &mut i64, qty: i64, tick: u32) -> bool {
        let row = &mut self.rows[index];
        if row.end.is_some() {
            return false;
        }
        row.first.get_or_insert(tick);
        let n = qty.min(TARGET - row.filled);
        *retained += n;
        row.filled += n;
        if row.filled < TARGET {
            return false;
        }
        row.end = Some(tick);
        true
    }

    pub fn sample(&self, index: usize, retained: i64, gear: Gear) -> Box<Sample> {
        let row = &self.rows[index];
        let mut route = Route::default();
        let mut origin = Origin::purchase(row.first.unwrap(), row.limit, false);
        origin.last_buy = row.end.unwrap();
        route.bought(gear, retained, origin);
        Box::new(Sample {
            basket: index,
            route,
        })
    }

    pub fn write(&self, accounts: &[Account], close: u32, out: &mut impl Write) -> io::Result<()> {
        writeln!(out,"order,buyer,kind,posted,resting_qty,limit_cents,first_fill,end,outcome,filled,sampled,retained,used_base,fielded,first_entry,first_entry_level,upgrade_tick")?;
        for (i, b) in self.rows.iter().enumerate() {
            let status = if b.filled == TARGET {
                "complete"
            } else if b.end.is_some() {
                "cancelled"
            } else {
                "close"
            };
            write!(
                out,
                "{},{},{:?},{},{},{},",
                b.order, b.buyer, b.kind, b.start, b.size, b.limit
            )?;
            if let Some(first) = b.first {
                write!(out, "{first}")?;
            }
            write!(out, ",{},{status},{}", b.end.unwrap_or(close), b.filled)?;
            match accounts[b.buyer]
                .basket_sample
                .as_ref()
                .filter(|s| s.basket == i)
            {
                Some(s) => {
                    let r = &s.route;
                    write!(out, ",1,{},{},{}", r.buys, r.used_base, r.fielded)?;
                    if let Some((gear, entry, _, origin)) = r.example {
                        writeln!(out, ",{entry},{},{}", gear.level, origin.last_upgrade)?;
                    } else {
                        writeln!(out, ",,,")?;
                    }
                }
                None => writeln!(out, ",0,,,,,,")?,
            }
        }
        out.flush()
    }
}
