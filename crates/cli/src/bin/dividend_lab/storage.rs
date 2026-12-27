//! Decide what to retain before constructing any observers. Auditing is
//! independent of the storage policy. Only summary.json marks a complete run.
use anyhow::{bail, ensure, Result};
use market::dividend_lab::{ReportSink, Reports};
use serde_json::{json, Value};
use std::{
    fs::File,
    io::{BufWriter, Write},
    path::Path,
    time::{SystemTime, UNIX_EPOCH},
};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Level {
    Summary,
    Market,
    Research,
    Full,
    Legacy,
}

#[derive(Default)]
pub struct Options {
    pub output: Option<String>,
    pub compression: Option<String>,
    pub record_book: bool,
    pub purpose: String,
    pub retention: Option<String>,
}

pub struct Output {
    pub level: Level,
    pub record_book: bool,
    pub zstd: bool,
    purpose: String,
    retention: String,
}

impl Options {
    pub fn resolve(self, special: bool) -> Result<Output> {
        use Level::*;
        let explicit = self
            .output
            .or_else(|| std::env::var("DIVIDEND_LAB_OUTPUT").ok());
        let level = match explicit
            .as_deref()
            .unwrap_or(if special { "legacy" } else { "market" })
        {
            "summary" | "l0" => Summary,
            "market" | "l1" => Market,
            "research" | "l2" => Research,
            "full" | "l3" => Full,
            "legacy" => Legacy,
            _ => bail!("--output requires summary|market|research|full|legacy"),
        };
        ensure!(
            !special || level==Legacy,
            "specialized legacy diagnostics require --output legacy. For a separate book recording use --record-book"
        );
        ensure!(
            !self.record_book || level != Legacy,
            "--record-book requires a non-legacy output level"
        );
        let zstd = match self.compression.as_deref() {
            None => level != Legacy,
            Some("none") => false,
            Some("zstd") if level != Legacy => true,
            _ => bail!("--compression requires zstd|none (legacy only supports none)"),
        };
        let retention = self.retention.unwrap_or_else(|| "keep".into());
        ensure!(
            !retention.trim().is_empty(),
            "--retention must be a non-empty label"
        );
        Ok(Output {
            level,
            record_book: self.record_book || level == Full,
            zstd,
            purpose: self.purpose,
            retention,
        })
    }
}

impl Output {
    pub fn legacy(&self) -> bool {
        self.level == Level::Legacy
    }
    pub fn details(&self) -> bool {
        matches!(self.level, Level::Research | Level::Full | Level::Legacy)
    }
    pub fn bars(&self) -> bool {
        self.level != Level::Summary
    }

    pub fn metadata(&self, audit: bool, legacy_book: bool) -> Value {
        let level = match self.level {
            Level::Summary => "summary",
            Level::Market => "market",
            Level::Research => "research",
            Level::Full => "full",
            Level::Legacy => "legacy",
        };
        json!({
            "schema":1, "level":level, "compression":if self.zstd {"zstd"} else {"none"},
            "audit":audit, "record_book":self.record_book || legacy_book,
            "bar_ticks":self.bars().then_some(market::dividend_lab::BAR),
            "purpose":self.purpose, "retention":self.retention,
            "completed_unix_ms":SystemTime::now().duration_since(UNIX_EPOCH).ok().map(|x|x.as_millis() as u64),
            "revision":env!("MARKET_VERSION"),"crate_version":env!("CARGO_PKG_VERSION"),
            "debug_assertions":cfg!(debug_assertions),
            "features":{"branch_audit":cfg!(feature="dividend-branch-audit"),
                "profit_audit":cfg!(feature="dividend-profit-audit"), "reject_audit":cfg!(feature="dividend-reject-audit")}
        })
    }

    pub fn reports<'a>(&self, dir: &'a Path) -> Option<Reports<'a>> {
        self.details().then(|| {
            if !self.zstd {
                Reports::plain(dir)
            } else {
                Reports {
                    dir,
                    open: |dir, name| {
                        let file = File::create_new(dir.join(format!("{name}.zst")))?;
                        let mut stream = zstd::stream::write::Encoder::new(file, 3)?;
                        stream.include_checksum(true)?;
                        Ok(Box::new(Sink::Compressed(stream)))
                    },
                }
            }
        })
    }
}

pub(crate) enum Sink {
    Plain(File),
    Compressed(zstd::stream::write::Encoder<'static, File>),
}

impl Sink {
    pub(crate) fn finish(self) -> std::io::Result<()> {
        match self {
            Self::Plain(mut file) => file.flush(),
            Self::Compressed(encoder) => encoder.finish()?.flush(),
        }
    }
}
impl Write for Sink {
    fn write(&mut self, bytes: &[u8]) -> std::io::Result<usize> {
        match self {
            Self::Plain(file) => file.write(bytes),
            Self::Compressed(encoder) => encoder.write(bytes),
        }
    }
    fn flush(&mut self) -> std::io::Result<()> {
        match self {
            Self::Plain(file) => file.flush(),
            Self::Compressed(encoder) => encoder.flush(),
        }
    }
}

impl ReportSink for Sink {
    fn finish(self: Box<Self>) -> std::io::Result<()> {
        Sink::finish(*self)
    }
}

pub fn publish(dir: &Path, summary: &Value) -> Result<()> {
    let path = dir.join("summary.json.partial");
    let mut file = BufWriter::new(File::create_new(&path)?);
    serde_json::to_writer_pretty(&mut file, summary)?;
    file.flush()?;
    file.get_ref().sync_all()?;
    drop(file);
    std::fs::rename(path, dir.join("summary.json"))?;
    Ok(())
}
