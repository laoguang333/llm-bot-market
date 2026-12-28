"""Read-only projection of existing dividend-lab JSON and the frozen S1 case.

Only the new cache directory is written.  The summary and original files are
authoritative. A cache does not create a second experiment in the catalog.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import mmap
import re
from zipfile import ZipFile

import pyarrow as pa
import pyarrow.parquet as pq

COLUMNS = (
    "open",
    "high",
    "low",
    "close",
    "trades",
    "volume",
    "turnover_cents",
    "net_early",
    "net_late",
    "net_resilient",
    "net_oracle",
    "net_chart",
    "net_public",
)
FUNDS = ("fund_tide", "fund_north", "fund_south")
SAMPLES = ("mean_center", "positive_fraction", "mean_sample", "positive_sample_fraction")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_bars(source, dest, summary):
    roles = summary.get("population", {}).get("role_order", [])
    flows = [f"net_{name}" for name in (*FUNDS, *roles)]
    slots = [f"net_slot_{i}" for i in range(8)]
    fields = [("stock", pa.string()), ("end_tick", pa.int64())]
    fields.extend(
        (name, pa.decimal128(38, 0) if name == "turnover_cents" else pa.int64())
        for name in (*COLUMNS, *flows, *slots)
    )
    fields.extend((name, pa.float64()) for name in SAMPLES)
    schema = pa.schema(fields)
    ticks = summary["ticks"]
    trades = count = 0
    with source.open("rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
        key = data.find(b'"bars":[[')
        tail = data.rfind(b"]]")
        if key < 0 or tail < key:
            raise ValueError(f"Expected a compact legacy bars.json at {source}")
        header = json.loads(data[:key] + b'"bars":[]' + data[tail + 2 :])
        stocks = header["stocks"]
        width = header["width"]
        n = (ticks + width - 1) // width
        if width != 5 or stocks != [s["stock"] for s in summary["stocks"]]:
            raise ValueError("Legacy bar metadata mismatch")
        # Each legacy candle is a flat object with numeric fields and arrays.
        # Validate every separator and the original stock/tick order so no
        # malformed row can silently shift the rest of the tape.
        position = key + len(b'"bars":[[')
        batch = []
        with pq.ParquetWriter(dest, schema, compression="zstd", compression_level=3) as writer:
            for match in re.compile(rb"\{[^{}]*\}").finditer(data, position, tail):
                s, i = divmod(count, n)
                sep = (b"," if i else b"],[") if count else b""
                if data[position : match.start()] != sep or s >= len(stocks):
                    raise ValueError(f"Unexpected record at bar {count}")
                position = match.end()
                row = json.loads(match[0])
                if row["end"] != min(ticks, (i + 1) * width) - 1:
                    raise ValueError(f"Tick mismatch at bar {count}")
                funds = row.get("net_funds", [0] * len(FUNDS))
                net = row.get("net_roles", [])
                values = [row.get(k) for k in COLUMNS]
                quantities = row.get("net_slots", [None] * 8)
                if len(net) != len(roles) or len(quantities) != 8 or len(funds) != 3:
                    raise ValueError(f"Inconsistent flow width at bar {count}")
                batch.append(
                    [
                        stocks[s],
                        row["end"],
                        *values,
                        *funds,
                        *net,
                        *quantities,
                        *(row.get(k) for k in SAMPLES),
                    ]
                )
                count += 1
                trades += row["trades"]
                if len(batch) == 32768 or i + 1 == n:
                    writer.write_table(
                        pa.Table.from_arrays(
                            [
                                pa.array(values, type=f.type)
                                for f, values in zip(schema, zip(*batch, strict=True), strict=True)
                            ],
                            schema=schema,
                        )
                    )
                    batch.clear()
            if count != len(stocks) * n or position != tail or trades != summary["trades"]:
                raise ValueError("Incomplete legacy series or total trades mismatch")
    return count


def write_episode(episode, dest, meta, summary):
    case = json.loads((episode / "manifest.json").read_text(encoding="utf8"))
    if (
        case["tag"] != "dividend-lab-v4-s1-438209"
        or meta["bars_sha256"] != case["economic_sha256"]["bars.json"]
    ):
        raise ValueError("The S1 order excerpt belongs to another run")
    if any(summary.get(key) != value for key, value in case["output"].items()):
        raise ValueError("Not the archived S1 game")
    orders = episode / "orders.zip"
    if digest(orders) != case["files"]["orders.zip"]:
        raise ValueError("Order excerpt checksum mismatch")
    with ZipFile(orders) as z, z.open("orders.csv") as f:
        records = list(csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig")))
    for seq, row in enumerate(records):
        for name, value in row.items():
            if name not in {"event", "rest_side", "role", "maker_role"}:
                row[name] = int(value) if value else None
        row["tick_seq"] = row["seq"]
        row["seq"] = seq
        row["stock"] = "S1"
        row["resting_side"] = row.pop("rest_side")
    data = pa.Table.from_pylist(records)
    data = data.append_column("age", pa.nulls(len(records), type=pa.int64()))
    data = data.append_column("order_id", pa.nulls(len(records), type=pa.uint64()))
    pq.write_table(data, dest, compression="zstd", compression_level=3)
    meta.update(
        episode=case["tag"],
        revision=case["commits"]["official"],
        book_revision=case["commits"]["audit"],
        book_rows=len(records),
        book_scope=f"S1 T{records[0]['tick']}..T{records[-1]['tick']}",
        purpose="S1 两次回到 23.97 元，成交方向相反",
        book_sha256=digest(dest),
    )


def project(source, out, episode=None):
    source = source.resolve(strict=True)
    if out.resolve().is_relative_to(source):
        raise ValueError("Keep the cache outside the original run")
    summary = json.loads((source / "summary.json").read_text(encoding="utf8"))
    meta = {
        "format": "dividend-bars-cache-1",
        "source": source.as_posix(),
        "summary_sha256": digest(source / "summary.json"),
        "bars_sha256": digest(source / "bars.json"),
    }
    out.mkdir(parents=True, exist_ok=False)
    bars = out / "bars.parquet"
    meta["bar_rows"] = write_bars(source / "bars.json", bars, summary)
    meta["parquet_sha256"] = digest(bars)
    if episode:
        write_episode(episode, out / "book.parquet", meta, summary)
    temp = out / "projection.json.partial"
    temp.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    temp.rename(out / "projection.json")
    print(f"Cached {meta['bar_rows']:,} bars, {meta.get('book_rows', 0):,} book events in {out}")
