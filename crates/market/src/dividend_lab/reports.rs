//! Post-settlement JSON streams. The CLI can supply an encoder without adding
//! a compression or database dependency to the matching engine.
use anyhow::Result;
use serde::Serialize;
use std::{
    fs::File,
    io::{BufWriter, Write},
    path::Path,
};

/// Finish explicitly so errors when flushing a codec's final block reach the caller.
pub trait ReportSink: Write {
    fn finish(self: Box<Self>) -> std::io::Result<()>;
}

impl ReportSink for File {
    fn finish(mut self: Box<Self>) -> std::io::Result<()> {
        self.flush()
    }
}

#[derive(Clone, Copy)]
pub struct Reports<'a> {
    pub dir: &'a Path,
    pub open: fn(&Path, &str) -> Result<Box<dyn ReportSink>>,
}

impl<'a> Reports<'a> {
    pub fn plain(dir: &'a Path) -> Self {
        Self {
            dir,
            open: |dir, name| Ok(Box::new(File::create(dir.join(name))?)),
        }
    }
    pub(super) fn stream(self, name: &str) -> Result<BufWriter<Box<dyn ReportSink>>> {
        Ok(BufWriter::with_capacity(
            128 * 1024,
            (self.open)(self.dir, name)?,
        ))
    }
    pub(super) fn close(out: BufWriter<Box<dyn ReportSink>>) -> Result<()> {
        out.into_inner().map_err(|e| e.into_error())?.finish()?;
        Ok(())
    }
    pub fn json(self, name: &str, data: &impl Serialize) -> Result<()> {
        let mut out = self.stream(name)?;
        serde_json::to_writer(&mut out, data)?;
        Self::close(out)
    }
}
