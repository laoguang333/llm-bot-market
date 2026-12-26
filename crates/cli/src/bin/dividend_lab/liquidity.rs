//! Optional audit-only ledger of realized book changes, including passive
//! withdrawals. No extra observations or timing work on normal matches.
use super::{changes, Levels};
use anyhow::{ensure, Result};
use bot_api::{Action, Money, Observation, Side, Tick};
use market::{
    account::Account,
    engine::{MatchObserver, Shared},
};
use std::{
    fs::File,
    hash::{DefaultHasher, Hash, Hasher},
    io::{BufWriter, Write},
    path::Path,
    sync::Mutex,
};

struct Stock {
    book: Levels,
    events: BufWriter<File>,
    hashes: DefaultHasher,
    fills: usize,
    rows: usize,
}

pub struct Audit<'a> {
    logs: Mutex<std::io::Result<Vec<Stock>>>,
    next: &'a dyn MatchObserver,
}

impl<'a> Audit<'a> {
    pub fn new(dir: &Path, next: &'a dyn MatchObserver) -> Result<Self> {
        let mut stocks = Vec::new();
        for s in 1..=5 {
            stocks.push(Stock {
                book: Levels::default(),
                events: BufWriter::with_capacity(
                    1 << 18,
                    File::create(dir.join(format!("events-S{s}.bin")))?,
                ),
                hashes: DefaultHasher::new(),
                fills: 0,
                rows: 0,
            });
        }
        Ok(Self {
            logs: Mutex::new(Ok(stocks)),
            next,
        })
    }

    pub fn finish_files(&self, shared: &Shared<'_>, dir: &Path) -> Result<serde_json::Value> {
        let mut logs = self.logs.lock().unwrap();
        let mut counts = Vec::new();
        for (s, stock) in logs
            .as_mut()
            .map_err(|e| anyhow::anyhow!("{e}"))?
            .iter_mut()
            .enumerate()
        {
            stock.events.flush()?;
            // Keep passive identities in exact execution order. Check every
            // aggressor receipt against the engine's independent trade tape.
            let book = shared.markets[s].read();
            ensure!(
                stock.fills == book.tape.len(),
                "lost executions on S{}",
                s + 1
            );
            let mut out = BufWriter::new(File::create(dir.join(format!("makers-S{}.bin", s + 1)))?);
            let mut hashes = DefaultHasher::new();
            for f in &book.tape {
                let passive = if f.aggressor == Side::Buy {
                    -f.qty
                } else {
                    f.qty
                };
                (f.tick, f.taker, f.price, passive).hash(&mut hashes);
                out.write_all(&f.maker.to_le_bytes())?;
            }
            out.flush()?;
            ensure!(
                stock.hashes.finish() == hashes.finish(),
                "trade mismatch on S{}",
                s + 1
            );
            counts.push(serde_json::json!({"events":stock.rows, "fills":stock.fills}));
        }
        Ok(serde_json::json!({"format":1,"counts":counts}))
    }
}

// Little endian, 32 bytes per event. Quantity is signed by RESTING book
// side (+ bid, - ask), including for hits. For a hit the actor is the taker.
// Before/after are the affected side's best price, zero for empty.
fn record(
    stocks: &mut [Stock],
    a: &Account,
    o: &Observation,
    actions: &[Action],
) -> std::io::Result<()> {
    let mut result = Ok(());
    changes(a, o, actions, |s, _, kind, side, price, qty, age| {
        if result.is_err() {
            return;
        }
        let stock = &mut stocks[s];
        let before = stock.book.touch(side).0;
        let signed = if side == Side::Buy { qty } else { -qty };
        let actor = a.idx as u32;
        let tag: u8 = match kind {
            "post" => 0,
            "cancel" => 1,
            "pull" => 2,
            "hit" => {
                assert_eq!(before, price);
                (o.tick, actor, price, signed).hash(&mut stock.hashes);
                stock.fills += 1;
                3
            }
            _ => unreachable!(),
        };
        stock
            .book
            .change(side, price, if tag == 0 { qty } else { -qty });
        let after = stock.book.touch(side).0;
        let mut row = [0u8; 32];
        row[0..4].copy_from_slice(&o.tick.to_le_bytes());
        row[4..8].copy_from_slice(&actor.to_le_bytes());
        row[8..16].copy_from_slice(&signed.to_le_bytes());
        row[16..20].copy_from_slice(&(price as u32).to_le_bytes());
        row[20..24].copy_from_slice(&(before as u32).to_le_bytes());
        row[24..28].copy_from_slice(&(after as u32).to_le_bytes());
        row[28..32].copy_from_slice(&age.min(0x00ff_ffff).to_le_bytes());
        row[31] = tag;
        result = stock.events.write_all(&row);
        stock.rows += 1;
    });
    result
}

impl MatchObserver for Audit<'_> {
    fn step(
        &self,
        a: &Account,
        t: Tick,
        o: Option<&Observation>,
        actions: &[Action],
        gross: Money,
    ) {
        self.next.step(a, t, o, actions, gross);
        if let Some(o) = o.filter(|_| !a.inbox.acks.is_empty()) {
            let mut logs = self.logs.lock().unwrap();
            if let Ok(stocks) = logs.as_mut() {
                if let Err(e) = record(stocks, a, o, actions) {
                    *logs = Err(e);
                }
            }
        }
    }
    fn finish(&self, a: &Account) {
        self.next.finish(a);
    }
}
