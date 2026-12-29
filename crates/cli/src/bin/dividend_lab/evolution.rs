//! Opt-in fixed populations and post-settlement tape attribution.
use anyhow::{ensure, Context, Result};
use bots::dividend_lab::{
    activity::Settings,
    evolution::{Strategy, REGISTRY},
};
use market::{config::Config, dividend_lab::Bar, engine::Shared};
use serde::Serialize;
use serde_json::{json, Value};
use std::collections::BTreeMap;

pub struct Plan {
    pub seats: Vec<Option<&'static Strategy>>,
    order: Vec<usize>,
}

impl Plan {
    pub fn new(cfg: &Config, timing: Settings, cohorts: &[String]) -> Result<Self> {
        let groups: Vec<_> = cfg
            .bots
            .iter()
            .map(|g| (g.count, g.params["every"] as u32))
            .collect();
        let order = timing
            .sessions
            .context("missing session calendar")?
            .seat_priority(timing.seed, &groups);
        let mut seats = vec![None; order.len()];
        let mut offset = 0;
        let mut names = std::collections::BTreeSet::new();
        for spec in cohorts {
            let (name, n) = spec.split_once(':').unwrap_or((spec, "200"));
            let n: usize = n.parse()?;
            let strategy = REGISTRY
                .iter()
                .find(|s| s.name == name)
                .context("unregistered public strategy")?;
            ensure!(
                names.insert(name) && n > 0 && n < seats.len() - offset,
                "need distinct positive cohorts and remaining dividend accounts"
            );
            for &id in &order[offset..offset + n] {
                seats[id] = Some(strategy);
            }
            offset += n;
        }
        Ok(Self { seats, order })
    }

    pub fn public_ids(&self) -> Vec<usize> {
        self.order
            .iter()
            .copied()
            .take_while(|&id| self.seats[id].is_some())
            .collect()
    }

    pub fn report(&self, shared: &Shared, bars: &[Vec<Bar>]) -> Result<Value> {
        let labels: Vec<_> = self
            .seats
            .iter()
            .map(|s| s.map_or("dividend", |s| s.name))
            .collect();
        let mut stocks = Vec::new();
        for (s, series) in bars.iter().enumerate() {
            let market = shared.markets[s].read();
            let mut volumes = BTreeMap::new();
            for &label in &labels {
                volumes.entry(label).or_insert_with(Volume::default);
            }
            let mut total = 0;
            for t in &market.tape {
                total += t.qty;
                fill(
                    &mut volumes,
                    labels[t.taker as usize],
                    labels[t.maker as usize],
                    t.qty,
                );
            }
            ensure!(
                total == series.iter().map(|b| b.volume).sum::<i64>(),
                "incomplete experiment tape"
            );
            stocks.push(json!({"volume":total, "groups":volumes}));
        }
        Ok(json!({"schema":1, "priority":self.order, "labels":labels, "stocks":stocks}))
    }
}

#[derive(Default, Serialize)]
struct Volume {
    involved: i64,
    sides: i64,
    taker: i64,
}

fn fill(
    map: &mut BTreeMap<&'static str, Volume>,
    taker: &'static str,
    maker: &'static str,
    qty: i64,
) {
    let active = map.entry(taker).or_default();
    active.involved += qty;
    active.taker += qty;
    active.sides += qty;
    let passive = map.entry(maker).or_default();
    passive.sides += qty;
    if taker != maker {
        passive.involved += qty;
    }
}

#[test]
fn internal_trade_counts_once_and_has_two_sides() {
    let mut map = BTreeMap::new();
    fill(&mut map, "a", "a", 7);
    fill(&mut map, "b", "a", 3);
    let a = &map["a"];
    assert_eq!((a.involved, a.sides, a.taker), (10, 17, 7));
    let b = &map["b"];
    assert_eq!((b.involved, b.sides, b.taker), (3, 3, 3));
}
