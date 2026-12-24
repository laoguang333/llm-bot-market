//! Explicit audit only. Measure actual inventory reduction at fixed personal
//! times since a defensive episode, including rests, skips and early exits.
//! No trading code can see the records. There is no cross-account lock.
use anyhow::Result;
use bot_api::{DividendPolicy, Money, Observation, Qty, Tick};
use market::account::Account;
use serde::Serialize;
use std::io::{BufWriter, Write};
use std::path::Path;
use std::sync::Mutex;

const HORIZONS: [Tick; 2] = [30, 90];

#[derive(Serialize)]
struct Snapshot {
    tick: Tick,
    shares: [Qty; 5],
    phase: &'static str,
    generation: u32,
}

#[derive(Serialize)]
struct Episode {
    account: usize,
    role: &'static str,
    generation: u32,
    risk_event: Tick,
    tick: Tick,
    marks: [Money; 5],
    initial: [Qty; 5],
    later: [Option<Snapshot>; 2],
}

#[derive(Default)]
struct Watch {
    generation: u32,
    count: Tick,
    episodes: Vec<Episode>,
}

pub struct Study {
    states: Vec<Mutex<Watch>>,
}

impl Study {
    pub fn new(accounts: usize) -> Self {
        Self {
            states: (0..accounts)
                .map(|_| Mutex::new(Watch::default()))
                .collect(),
        }
    }

    pub fn step(&self, a: &Account, t: Tick, o: Option<&Observation>, p: DividendPolicy) {
        let generation = p.tenure.map_or(0, |v| v.generation);
        let state = p.tenure.map_or("trading", |v| v.state);
        let mut w = self.states[a.idx].lock().unwrap();
        if generation != w.generation {
            assert_eq!(generation, w.generation + 1);
            w.generation = generation;
            w.count = 0;
        }
        if p.risk_events != w.count {
            assert_eq!(p.risk_events, w.count + 1);
            let before = o.expect("risk without an active observation");
            w.count += 1;
            w.episodes.push(Episode {
                account: a.idx,
                role: p.style,
                generation,
                risk_event: p.risk_events,
                tick: t,
                marks: std::array::from_fn(|i| before.books[i].mark),
                initial: before.account.shares.as_slice().try_into().unwrap(),
                later: [None, None],
            });
        }
        for e in w.episodes.iter_mut().rev() {
            let age = t - e.tick;
            if age > HORIZONS[1] {
                break;
            }
            if let Some(i) = HORIZONS.iter().position(|&dt| age == dt) {
                // Before this tick's trades. A passive step has no orders to
                // submit and has already processed its incoming receipts.
                let shares = o.map_or(&a.shares, |v| &v.account.shares);
                e.later[i] = Some(Snapshot {
                    tick: t,
                    shares: shares.as_slice().try_into().unwrap(),
                    phase: state,
                    generation,
                });
            }
        }
    }

    pub fn save(&self, dir: &Path, ticks: Tick) -> Result<()> {
        let mut writer = BufWriter::new(std::fs::File::create(dir.join("defense.jsonl"))?);
        for lock in &self.states {
            for e in &lock.lock().unwrap().episodes {
                for (i, dt) in HORIZONS.iter().enumerate() {
                    assert_eq!(e.later[i].is_some(), ticks - e.tick > *dt);
                }
                serde_json::to_writer(&mut writer, e)?;
                writeln!(&mut writer)?;
            }
        }
        writer.flush()?;
        Ok(())
    }
}
