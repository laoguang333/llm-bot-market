//! Optional recording of realized book changes. Legacy audits write the
//! original fixed-width format. Modern runs join the passive identities
//! after the game and publish a single Parquet ledger.
use super::{changes, Levels};
use crate::columnar;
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

use crate::storage::Sink;

struct Stock {
    book: Levels,
    events: Option<BufWriter<Sink>>,
    hashes: Option<DefaultHasher>,
    modern: bool,
    fills: usize,
    rows: usize,
}

type Record = fn(&mut [Stock], &Account, &Observation, &[Action]) -> std::io::Result<()>;

pub struct Audit<'a> {
    logs: Mutex<std::io::Result<Vec<Stock>>>,
    next: &'a dyn MatchObserver,
    parquet: Option<bool>,
    record: Record,
}

impl<'a> Audit<'a> {
    pub fn new(
        dir: &Path,
        next: &'a dyn MatchObserver,
        parquet: Option<bool>,
        audit: bool,
    ) -> Result<Self> {
        let mut stocks = Vec::new();
        for s in 1..=5 {
            let sink = match parquet {
                None => Sink::Plain(File::create_new(dir.join(format!("events-S{s}.bin")))?),
                Some(zstd) => {
                    let file = File::create_new(dir.join(format!("events-S{s}.partial")))?;
                    if zstd {
                        Sink::Compressed(zstd::stream::write::Encoder::new(file, 1)?)
                    } else {
                        Sink::Plain(file)
                    }
                }
            };
            stocks.push(Stock {
                book: Levels::default(),
                events: Some(BufWriter::with_capacity(1 << 18, sink)),
                hashes: audit.then(DefaultHasher::new),
                modern: parquet.is_some(),
                fills: 0,
                rows: 0,
            });
        }
        Ok(Self {
            logs: Mutex::new(Ok(stocks)),
            next,
            parquet,
            // Choose once. Ordinary recording has no per-event audit branches.
            record: if audit {
                record::<true>
            } else {
                record::<false>
            },
        })
    }

    pub fn finish_files(&self, shared: &Shared<'_>, dir: &Path) -> Result<serde_json::Value> {
        let mut logs = self.logs.lock().unwrap();
        let mut counts = Vec::new();
        let mut ledger = self
            .parquet
            .map(|zstd| columnar::Book::new(dir, zstd))
            .transpose()?;
        for (s, stock) in logs
            .as_mut()
            .map_err(|e| anyhow::anyhow!("{e}"))?
            .iter_mut()
            .enumerate()
        {
            stock
                .events
                .take()
                .expect("finish once")
                .into_inner()
                .map_err(|e| e.into_error())?
                .finish()?;
            // Passive ids follow stock-local execution order. Only explicit
            // audits also hash every receipt against the independent tape.
            let book = shared.markets[s].read();
            if let Some(expected) = &stock.hashes {
                ensure!(
                    stock.fills == book.tape.len(),
                    "lost executions on S{}",
                    s + 1
                );
                let mut hashes = DefaultHasher::new();
                for f in &book.tape {
                    let passive = if f.aggressor == Side::Buy {
                        -f.qty
                    } else {
                        f.qty
                    };
                    (f.tick, f.taker, f.price, passive).hash(&mut hashes);
                }
                ensure!(
                    expected.finish() == hashes.finish(),
                    "trade mismatch on S{}",
                    s + 1
                );
            }
            if let Some(ledger) = &mut ledger {
                let input = File::open(dir.join(format!("events-S{}.partial", s + 1)))?;
                let source: Box<dyn std::io::Read> = if self.parquet == Some(true) {
                    Box::new(zstd::stream::read::Decoder::new(input)?)
                } else {
                    Box::new(std::io::BufReader::new(input))
                };
                ledger.stock(
                    &shared.cfg.stocks[s].name,
                    source,
                    stock.rows,
                    book.tape.iter().map(|f| f.maker),
                )?;
            } else {
                let mut out = BufWriter::new(File::create_new(
                    dir.join(format!("makers-S{}.bin", s + 1)),
                )?);
                for f in &book.tape {
                    out.write_all(&f.maker.to_le_bytes())?;
                }
                out.flush()?;
            }
            counts.push(serde_json::json!({"events":stock.rows, "fills":stock.fills}));
        }
        if let Some(ledger) = ledger {
            ledger.finish()?;
            for s in 1..=counts.len() {
                std::fs::remove_file(dir.join(format!("events-S{s}.partial")))?;
            }
            Ok(serde_json::json!({"format":"parquet-v1","counts":counts}))
        } else {
            Ok(serde_json::json!({"format":1,"counts":counts}))
        }
    }
}

// Little endian, 32 bytes per event plus an 8-byte order id for Parquet.
// Quantity is signed by RESTING book
// side (+ bid, - ask), including for hits. For a hit the actor is the taker.
// Before/after are the affected side's best price, zero for empty.
fn record<const AUDIT: bool>(
    stocks: &mut [Stock],
    a: &Account,
    o: &Observation,
    actions: &[Action],
) -> std::io::Result<()> {
    let mut result = Ok(());
    changes::<AUDIT>(a, o, actions, |s, order, kind, side, price, qty, age| {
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
                if AUDIT {
                    assert_eq!(before, price);
                    (o.tick, actor, price, signed).hash(stock.hashes.as_mut().unwrap());
                }
                stock.fills += 1;
                3
            }
            _ => unreachable!(),
        };
        stock
            .book
            .change::<AUDIT>(side, price, if tag == 0 { qty } else { -qty });
        let after = stock.book.touch(side).0;
        if stock.modern
            && (u32::try_from(price).is_err()
                || u32::try_from(before).is_err()
                || u32::try_from(after).is_err()
                || age > 0x00ff_ffff)
        {
            result = Err(std::io::Error::other(
                "book change exceeds fixed-width encoding",
            ));
            return;
        }
        let mut row = [0u8; 40];
        row[0..4].copy_from_slice(&o.tick.to_le_bytes());
        row[4..8].copy_from_slice(&actor.to_le_bytes());
        row[8..16].copy_from_slice(&signed.to_le_bytes());
        row[16..20].copy_from_slice(&(price as u32).to_le_bytes());
        row[20..24].copy_from_slice(&(before as u32).to_le_bytes());
        row[24..28].copy_from_slice(&(after as u32).to_le_bytes());
        row[28..32].copy_from_slice(&age.min(0x00ff_ffff).to_le_bytes());
        row[31] = tag;
        let len = if stock.modern {
            row[32..].copy_from_slice(&order.to_le_bytes());
            40
        } else {
            32
        };
        result = stock.events.as_mut().unwrap().write_all(&row[..len]);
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
                if let Err(e) = (self.record)(stocks, a, o, actions) {
                    *logs = Err(e);
                }
            }
        }
    }
    fn finish(&self, a: &Account) {
        self.next.finish(a);
    }
}
