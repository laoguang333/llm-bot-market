//! Bounded column buffers. All Parquet work runs after settlement.
use anyhow::{ensure, Context, Result};
use market::dividend_lab::{Bar, FUND_NAMES};
use parquet::{
    basic::{Compression, Encoding, ZstdLevel},
    data_type::{
        ByteArray, ByteArrayType, DataType, DoubleType, FixedLenByteArray, FixedLenByteArrayType,
        Int64Type,
    },
    file::{
        properties::WriterProperties,
        writer::{SerializedFileWriter, SerializedRowGroupWriter},
    },
    schema::{parser::parse_message_type, types::ColumnPath},
};
use std::{
    fs::File,
    io::{BufWriter, Read},
    path::Path,
};

const BATCH: usize = 65_536;
type Writer = SerializedFileWriter<BufWriter<File>>;
type Group<'a> = SerializedRowGroupWriter<'a, BufWriter<File>>;

fn writer(path: &Path, schema: &str, zstd: bool) -> Result<Writer> {
    let mut props = WriterProperties::builder().set_compression(if zstd {
        Compression::ZSTD(ZstdLevel::try_new(3)?)
    } else {
        Compression::UNCOMPRESSED
    });
    // Avoid dictionaries of unique sequence numbers and timestamps.
    for name in ["seq", "end_tick", "tick", "order_id"] {
        props = props
            .set_column_dictionary_enabled(ColumnPath::from(name), false)
            .set_column_encoding(ColumnPath::from(name), Encoding::DELTA_BINARY_PACKED);
    }
    let props = props.build();
    let schema = parse_message_type(schema)?;
    Ok(Writer::new(
        BufWriter::new(File::create_new(path)?),
        schema.into(),
        props.into(),
    )?)
}

fn column<T: DataType>(
    g: &mut Group<'_>,
    name: &str,
    values: impl Iterator<Item = T::T>,
    levels: Option<&[i16]>,
) -> Result<()> {
    let data: Vec<_> = values.collect();
    let mut col = g.next_column()?.context("missing column in schema")?;
    let writer = col.typed::<T>();
    ensure!(
        writer.get_descriptor().name() == name,
        "wrong output column {name}"
    );
    let n = writer.write_batch(&data, levels, None)?;
    ensure!(n == data.len(), "short column write");
    col.close()?;
    Ok(())
}

fn ints(g: &mut Group<'_>, name: &str, values: impl Iterator<Item = i64>) -> Result<()> {
    column::<Int64Type>(g, name, values, None)
}

fn optional(
    g: &mut Group<'_>,
    name: &str,
    values: impl Iterator<Item = Option<i64>>,
) -> Result<()> {
    let mut data = Vec::new();
    let levels: Vec<i16> = values
        .map(|x| match x {
            Some(v) => {
                data.push(v);
                1
            }
            None => 0,
        })
        .collect();
    column::<Int64Type>(g, name, data.into_iter(), Some(&levels))
}

fn strings<'a>(g: &mut Group<'_>, name: &str, values: impl Iterator<Item = &'a str>) -> Result<()> {
    column::<ByteArrayType>(g, name, values.map(ByteArray::from), None)
}

pub fn bars(
    dir: &Path,
    names: &[&str],
    bars: &[Vec<Bar>],
    roles: &[&str],
    details: bool,
    zstd: bool,
) -> Result<()> {
    ensure!(names.len() == bars.len(), "stock count mismatch");
    let mut schema = String::from(
        "message bars {
        REQUIRED BINARY stock (UTF8);
        REQUIRED INT64 end_tick;
        OPTIONAL INT64 open;
        OPTIONAL INT64 high;
        OPTIONAL INT64 low;
        OPTIONAL INT64 close;
        REQUIRED INT64 trades;
        REQUIRED INT64 volume;
        REQUIRED FIXED_LEN_BYTE_ARRAY(16) turnover_cents (DECIMAL(38,0));
        REQUIRED INT64 net_early;
        REQUIRED INT64 net_late;
        REQUIRED INT64 net_resilient;
        REQUIRED INT64 net_oracle;
        REQUIRED INT64 net_chart;
        OPTIONAL INT64 net_public;",
    );
    for name in FUND_NAMES.iter().chain(roles) {
        schema.push_str(&format!(" REQUIRED INT64 net_{name};"));
    }
    for i in 0..8 {
        schema.push_str(&format!(" OPTIONAL INT64 net_slot_{i};"));
    }
    if details {
        schema.push_str(
            " REQUIRED DOUBLE mean_center; REQUIRED DOUBLE positive_fraction;
            REQUIRED DOUBLE mean_sample; REQUIRED DOUBLE positive_sample_fraction;",
        );
    }
    schema.push('}');
    let mut file = writer(&dir.join("bars.parquet"), &schema, zstd)?;
    for (&stock, series) in names.iter().zip(bars) {
        for rows in series.chunks(BATCH) {
            let mut g = file.next_row_group()?;
            strings(&mut g, "stock", std::iter::repeat_n(stock, rows.len()))?;
            ints(&mut g, "end_tick", rows.iter().map(|b| i64::from(b.end)))?;
            for (name, get) in [
                ("open", (|b: &Bar| b.open) as fn(&Bar) -> Option<i64>),
                ("high", |b| b.high),
                ("low", |b| b.low),
                ("close", |b| b.close),
            ] {
                optional(&mut g, name, rows.iter().map(get))?;
            }
            ints(&mut g, "trades", rows.iter().map(|b| b.trades as i64))?;
            ints(&mut g, "volume", rows.iter().map(|b| b.volume))?;
            column::<FixedLenByteArrayType>(
                &mut g,
                "turnover_cents",
                rows.iter()
                    .map(|b| FixedLenByteArray::from(b.turnover_cents.to_be_bytes().to_vec())),
                None,
            )?;
            for (name, get) in [
                ("net_early", (|b: &Bar| b.net_early) as fn(&Bar) -> i64),
                ("net_late", |b| b.net_late),
                ("net_resilient", |b| b.net_resilient),
                ("net_oracle", |b| b.net_oracle),
                ("net_chart", |b| b.net_chart),
            ] {
                ints(&mut g, name, rows.iter().map(get))?;
            }
            optional(&mut g, "net_public", rows.iter().map(|b| b.net_public))?;
            for (i, name) in FUND_NAMES.iter().enumerate() {
                ints(
                    &mut g,
                    &format!("net_{name}"),
                    rows.iter()
                        .map(|b| b.net_funds.as_ref().map_or(0, |q| q[i])),
                )?;
            }
            for (i, name) in roles.iter().enumerate() {
                ints(
                    &mut g,
                    &format!("net_{name}"),
                    rows.iter().map(|b| b.net_roles[i]),
                )?;
            }
            for i in 0..8 {
                optional(
                    &mut g,
                    &format!("net_slot_{i}"),
                    rows.iter().map(|b| b.net_slots.map(|q| q[i])),
                )?;
            }
            if details {
                for (name, get) in [
                    ("mean_center", (|b: &Bar| b.mean_center) as fn(&Bar) -> f64),
                    ("positive_fraction", |b| b.positive_fraction),
                    ("mean_sample", |b| b.mean_sample),
                    ("positive_sample_fraction", |b| b.positive_sample_fraction),
                ] {
                    column::<DoubleType>(&mut g, name, rows.iter().map(get), None)?;
                }
            }
            g.close()?;
        }
    }
    file.close()?;
    Ok(())
}

pub struct Book(Writer);

impl Book {
    pub fn new(dir: &Path, zstd: bool) -> Result<Self> {
        let schema = "message book {
            REQUIRED BINARY stock (UTF8);
            REQUIRED INT64 seq;
            REQUIRED INT64 tick;
            REQUIRED INT64 actor;
            REQUIRED INT64 order_id (UINT_64);
            OPTIONAL INT64 maker;
            REQUIRED BINARY event (UTF8);
            REQUIRED BINARY resting_side (UTF8);
            REQUIRED INT64 qty;
            REQUIRED INT64 price;
            REQUIRED INT64 best_before;
            REQUIRED INT64 best_after;
            REQUIRED INT64 age;
        }";
        Ok(Self(writer(&dir.join("book.parquet"), schema, zstd)?))
    }

    /// Merge observations and passive identities in stock-local match order.
    /// The actor on a hit submitted the aggressive order. An order id is the
    /// actor's order, not the passive order id.
    pub fn stock(
        &mut self,
        name: &str,
        mut input: impl Read,
        count: usize,
        mut makers: impl Iterator<Item = u32>,
    ) -> Result<()> {
        const SIZE: usize = 40;
        let mut buf = vec![0u8; SIZE * BATCH.min(count)];
        for first in (0..count).step_by(BATCH) {
            let n = BATCH.min(count - first);
            input.read_exact(&mut buf[..n * SIZE])?;
            let rows = || buf[..n * SIZE].as_chunks::<SIZE>().0.iter();
            let u32_at = |r: &[u8], i: usize| u32::from_le_bytes(r[i..i + 4].try_into().unwrap());
            let i64_at = |r: &[u8], i: usize| i64::from_le_bytes(r[i..i + 8].try_into().unwrap());
            let mut g = self.0.next_row_group()?;
            strings(&mut g, "stock", std::iter::repeat_n(name, n))?;
            ints(&mut g, "seq", (first..first + n).map(|i| i as i64))?;
            ints(&mut g, "tick", rows().map(|r| i64::from(u32_at(r, 0))))?;
            ints(&mut g, "actor", rows().map(|r| i64::from(u32_at(r, 4))))?;
            ints(&mut g, "order_id", rows().map(|r| i64_at(r, 32)))?;
            let mut passive = Vec::with_capacity(n);
            for r in rows() {
                passive.push(if r[31] == 3 {
                    Some(i64::from(makers.next().context("missing maker")?))
                } else {
                    None
                });
            }
            optional(&mut g, "maker", passive.into_iter())?;
            strings(
                &mut g,
                "event",
                rows().map(|r| ["post", "cancel", "pull", "hit"][r[31] as usize]),
            )?;
            strings(
                &mut g,
                "resting_side",
                rows().map(|r| if i64_at(r, 8) > 0 { "bid" } else { "ask" }),
            )?;
            ints(&mut g, "qty", rows().map(|r| i64_at(r, 8).abs()))?;
            for (field, offset) in [("price", 16), ("best_before", 20), ("best_after", 24)] {
                ints(&mut g, field, rows().map(|r| i64::from(u32_at(r, offset))))?;
            }
            ints(
                &mut g,
                "age",
                rows().map(|r| i64::from(u32_at(r, 28) & 0x00ff_ffff)),
            )?;
            g.close()?;
        }
        ensure!(
            makers.next().is_none() && input.read(&mut [0])? == 0,
            "unmatched book records"
        );
        Ok(())
    }
    pub fn finish(self) -> Result<()> {
        self.0.close()?;
        Ok(())
    }
}
