//! Match-time event study. A switch is effective before the trades of its tick.
//! Deliveries to resting makers may be late or out of time order. Index by
//! actual match tick, never by delivery time or by step-completion order.
use super::{Bar, Basis};
use anyhow::Result;
use bot_api::{Fill, Qty, Side, Tick};
use market::dividend_lab::RightsReference;
use serde::Serialize;
use std::{
    io::{BufWriter, Write},
    path::Path,
};

#[derive(Default, Serialize)]
struct Flow {
    buys: Qty,
    sales: Qty,
    hits: Qty,
    gain_hits: Qty,
}

#[derive(Default, Serialize)]
struct Event {
    tick: Tick,
    stock: usize,
    account: usize,
    grant: bool,
    // Includes the opening position in the output. Internally this is
    // the fill delta since the preceding entitlement event.
    held: Qty,
    // [-200,0), [0,30), [30,200), [200,1000) relative to the switch.
    flow: [Flow; 4],
}

struct Account {
    initial: u8,
    opening: [Qty; 5],
    events: [Vec<Event>; 5],
}

pub(super) struct Windows {
    rolling: bool,
    accounts: Vec<Account>,
}

impl Windows {
    pub(super) fn new(plan: RightsReference, people: &[[Basis; 5]]) -> Self {
        assert_eq!(plan.initial.len(), people.len());
        let mut accounts: Vec<_> = people
            .iter()
            .zip(plan.initial)
            .map(|(q, initial)| Account {
                initial,
                opening: q.map(|x| x.qty),
                events: Default::default(),
            })
            .collect();
        for [tick, stock, lost, got] in plan.swaps {
            let stock = stock as usize;
            for (i, grant) in [(lost, false), (got, true)] {
                let account = i as usize;
                accounts[account].events[stock].push(Event {
                    tick,
                    stock,
                    account,
                    grant,
                    ..Event::default()
                });
            }
        }
        Self {
            rolling: plan.rolling,
            accounts,
        }
    }

    pub(super) fn trade(&mut self, i: usize, f: &Fill, gain: bool, bar: &mut Bar) {
        let a = &mut self.accounts[i];
        let events = &mut a.events[f.stock];
        let at = events.partition_point(|e| e.tick <= f.tick);
        let start = a.initial & (1 << f.stock) != 0;
        let paid = if self.rolling && at > 0 {
            events[at - 1].grant
        } else {
            start
        };
        let buy = f.side == Side::Buy;
        let net = if buy { f.qty } else { -f.qty };
        if paid {
            bar.rights_net += net;
        }
        if let Some(next) = events.get_mut(at) {
            next.held += net;
        }
        if at > 0 && !f.maker {
            let e = &events[at - 1];
            if f.tick - e.tick < 200 {
                if buy && e.grant {
                    bar.grant_buys += f.qty;
                }
                if !buy && !e.grant {
                    bar.loss_hits += f.qty;
                }
            }
        }
        let mut k = at;
        while k > 0 && events[k - 1].tick + 1000 > f.tick {
            k -= 1;
        }
        for event in &mut events[k..] {
            if event.tick > f.tick + 200 {
                break;
            }
            let col = if f.tick < event.tick {
                0
            } else if f.tick < event.tick + 30 {
                1
            } else if f.tick < event.tick + 200 {
                2
            } else {
                3
            };
            let x = &mut event.flow[col];
            if buy {
                x.buys += f.qty;
            } else {
                x.sales += f.qty;
                if !f.maker {
                    x.hits += f.qty;
                    if gain {
                        x.gain_hits += f.qty;
                    }
                }
            }
        }
    }

    pub(super) fn save(
        &mut self,
        dir: &Path,
        bars: &mut [Vec<Bar>; 5],
        positions: &[[Basis; 5]],
    ) -> Result<()> {
        let mut out = BufWriter::new(std::fs::File::create(dir.join("rights-flow.jsonl"))?);
        let mut initial_shares = [0; 5];
        let mut last = [0; 5];
        for (a, pos) in self.accounts.iter_mut().zip(positions) {
            for (s, events) in a.events.iter_mut().enumerate() {
                let start = a.initial & (1 << s) != 0;
                let mut held = a.opening[s];
                let mut on = start;
                if on {
                    initial_shares[s] += held;
                }
                for e in events {
                    assert_ne!(e.grant, on);
                    on = e.grant;
                    held += e.held;
                    assert!(held >= 0);
                    if self.rolling {
                        bars[s][(e.tick / 5) as usize].rights_switch +=
                            if on { held } else { -held };
                    }
                    e.held = held;
                    serde_json::to_writer(&mut out, e)?;
                    writeln!(out)?;
                }
                if if self.rolling { on } else { start } {
                    last[s] += pos[s].qty;
                }
            }
        }
        for (s, row) in bars.iter_mut().enumerate() {
            let mut q = initial_shares[s];
            for b in row {
                q += b.rights_switch + b.rights_net;
                assert!(q >= 0);
                b.rights_held = Some(q);
            }
            assert_eq!(q, last[s]);
        }
        out.flush()?;
        Ok(())
    }
}
