"""Read one settled five-stock run or its indexed columnar projection."""

from __future__ import annotations

import hashlib
import io
import json
import re
from bisect import bisect_right
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from script.dividend.analysis.periods import (
    COLUMNS,
    DEFAULT_PERIODS,
    FLOWS,
    Calendar,
    series,
)
from script.dividend.market import store


def indexed(db, seed=None):
    """Pick the newest chartable run, or a unique match for an explicit seed."""
    if not Path(db).is_file():
        raise FileNotFoundError(f"找不到索引 {db}，可直接指定已结算局目录")
    with store.connect(db, readonly=True) as con:
        rows = con.execute(
            """SELECT run_dir, summary_sha256, projection
               FROM runs WHERE (bars_path IS NOT NULL OR book_path IS NOT NULL)
               AND (? IS NULL OR seed = ?)
               ORDER BY completed_ms DESC, run_dir LIMIT 2""",
            [seed, seed],
        ).fetchall()
    if not rows:
        raise ValueError("索引中没有匹配的行情或逐笔记录，可直接指定已结算局目录")
    if seed is not None and len(rows) > 1:
        raise ValueError(
            f"种子 {seed} 对应多局，请指定局目录，例如 {rows[0][0]} 或 {rows[1][0]}"
        )
    folder, fingerprint, projection = rows[0]
    source = Source.read(Path(projection).parent if projection else Path(folder))
    if source.fingerprint != fingerprint or source.root != Path(folder).resolve():
        raise ValueError("索引中的原局已变化，请重新登记")
    return source


@dataclass
class Source:
    root: Path
    data: Path
    summary: dict
    projection: dict
    fingerprint: str
    clock: Calendar

    @property
    def symbols(self):
        return [row["stock"] for row in self.summary["stocks"]]

    @property
    def bars(self):
        return self.data / "bars.parquet"

    @property
    def book(self):
        return self.data / "book.parquet"

    @classmethod
    def read(cls, path):
        data = Path(path).resolve(strict=True)
        if data.name in ("summary.json", "projection.json") and data.is_file():
            data = data.parent
        manifest = data / "projection.json"
        projection = json.loads(manifest.read_bytes()) if manifest.exists() else {}
        if projection and projection.get("format") != "dividend-bars-cache-1":
            raise ValueError(f"无法读取该行情缓存 {manifest}")
        root = Path(projection["source"]).resolve() if projection else data
        raw = (root / "summary.json").read_bytes()
        summary = json.loads(raw)
        fingerprint = hashlib.sha256(raw).hexdigest()
        if projection and fingerprint != projection["summary_sha256"]:
            raise ValueError("缓存与原局摘要不符，请重新生成缓存")
        if not summary.get("ticks") or not summary.get("stocks"):
            raise ValueError("请输入已结算的五股原局或缓存目录")
        if "storage" not in summary and (root / "storage.json").is_file():
            summary["storage"] = json.loads((root / "storage.json").read_bytes())
        src = cls(
            root, data, summary, projection, fingerprint, Calendar.from_summary(summary)
        )
        meta = summary.get("storage", {})
        if not src.bars.is_file() and (
            projection or meta.get("level") in ("market", "research", "full")
        ):
            raise FileNotFoundError(src.bars)
        if not src.book.is_file() and (
            projection.get("book_scope")
            or (meta.get("record_book") and meta.get("level") != "legacy")
        ):
            raise FileNotFoundError(src.book)
        if not src.bars.is_file() and (root / "bars.json").is_file():
            raise ValueError(
                "旧局请先用 python -B -m script.dividend.market.store cache 转为列式缓存"
            )
        return src

    def book_scope(self):
        if not self.book.is_file():
            return None
        if not self.projection:
            return self.symbols, 0, self.clock.last_open(self.summary["ticks"] - 1)
        match = re.fullmatch(
            r"(S\d+) T(\d+)\.\.T(\d+)", self.projection.get("book_scope") or ""
        )
        if not match:
            raise ValueError("无法判定逐笔摘录的股票或覆盖范围")
        stock, first, last = match.groups()
        return [stock], int(first), int(last)

    def _prices(self, con, stock, through):
        """A compact open-market array. An empty slot never creates a price."""
        if stock not in self.symbols:
            raise ValueError(f"原局不含股票 {stock}")
        table = con.from_parquet(str(self.bars), hive_partitioning=False)
        available = set(table.columns)
        columns = [k if k in available else f"0 AS {k}" for k in FLOWS]
        table.create_view("raw_prices", replace=True)
        data = con.execute(
            f"""SELECT {", ".join((*COLUMNS[:7], *columns))}
                FROM raw_prices WHERE stock=? AND volume>0 AND end_tick<=?
                ORDER BY end_tick""",
            [stock, through],
        ).fetchnumpy()
        return np.column_stack(list(data.values())).astype(
            np.int64, copy=False
        ), available

    def periods(self, con, stock, through=None, widths=DEFAULT_PERIODS):
        """Return COLUMNS per period in cents and shares. Missing flows are masked."""
        if through is None:
            through = self.summary["ticks"] - 1
        through = min(through, self.summary["ticks"] - 1)
        rows, available = self._prices(con, stock, through)
        result = series(rows, self.clock, through, widths)
        missing = [COLUMNS.index(k) for k in FLOWS if k not in available]
        if missing:
            for w, values in result.items():
                masked = np.ma.array(values, copy=False)
                masked[:, missing] = np.ma.masked
                result[w] = masked
        return result


def detail_file(root, name):
    path = root / name
    if path.is_file():
        return path.open("rb")
    compressed = root / f"{name}.zst"
    if compressed.is_file():
        import pyarrow as pa

        return pa.input_stream(str(compressed), compression="zstd")
    return None


def entries(stream, chunk_size=1024 * 1024):
    """Read the compact roster event headers without materialising every review."""
    from script.dividend.analysis.liquidity import ENTRIES

    tail = b""
    while True:
        chunk = stream.read(chunk_size)
        data = tail + chunk
        # A header contains no nested object. Keep its opening brace if it
        # straddles a compressed input block, and process it exactly once.
        cut = max(0, data.rfind(b"{")) if chunk else len(data)
        for m in ENTRIES.finditer(data, 0, cut):
            yield int(m[1]), int(m[2]), int(m[4]), m[3].decode()
        if not chunk:
            return
        tail = data[cut:]


def incumbents(source, through):
    """Account identities are valid only over one tenure. Never infer a missing role."""
    summary = source.summary
    fixed = [
        *summary.get("seats", []),
        *(summary.get("funds") or {}).get("accounts", []),
    ]
    changes = {row["id"]: [(0, 0, row["group"])] for row in fixed}
    accounts = detail_file(source.root, "accounts.jsonl")
    if accounts is None:
        return changes
    with io.BufferedReader(accounts) as stream:
        starting = {r["id"]: r["group"] for r in map(json.loads, stream)}
    expected = (summary.get("roster") or {}).get("entries")
    roster = detail_file(source.root, "roster.json") if expected != 0 else None
    if roster is None and expected:
        return changes
    for account, group in starting.items():
        changes[account] = [(0, 0, group)]
    if roster is not None:
        with roster:
            history = list(entries(roster))
        if expected is None or len(history) != expected:
            # Non-compact JSON, for instance a reformatted older export.
            with detail_file(source.root, "roster.json") as stream:
                history = [
                    (e["tick"], e["account"], e["generation"], e["group"])
                    for e in json.load(stream)["events"]
                    if e["kind"] == "entry"
                ]
        for tick, account, generation, group in history:
            if tick <= through:
                changes[account].append((tick, generation, group))
    return changes


def identity(changes, account, tick):
    history = changes.get(account)
    if not history:
        return account, None, None
    i = bisect_right(history, tick, key=lambda event: event[0]) - 1
    return (account, *history[i][1:]) if i >= 0 else (account, None, None)


def read_book(con, source, stock, first, last, changes):
    """Recover prints and displayed quote changes only inside recorded coverage.

    The sign of quantity is positive on a resting ask (an aggressive buy
    for a fill), negative on a resting bid. Within a tick retain book order.
    """
    table = con.from_parquet(str(source.book), hive_partitioning=False)
    annotated = {"generation", "role", "maker_generation", "maker_role"} <= set(
        table.columns
    )
    labels = (
        "generation, role, maker_generation, maker_role"
        if annotated
        else "NULL,NULL,NULL,NULL"
    )
    table.create_view("raw_book", replace=True)
    cursor = con.execute(
        f"""SELECT tick,seq,event,price,IF(resting_side='ask',qty,-qty),
                   actor,maker,best_before,best_after,{labels}
            FROM raw_book WHERE stock=? AND tick BETWEEN ? AND ?
              AND (event='hit' OR best_before<>best_after)
            ORDER BY seq""",
        [stock, first, last],
    )
    people = {}
    events = {}
    bars = []
    roles = {name.removeprefix("net_"): k for k, name in enumerate(FLOWS, 7)}
    complete_roles = True

    def person(account, tick, generation, role):
        who = (
            (account, generation, role)
            if annotated
            else identity(changes, account, tick)
        )
        return people.setdefault(who, len(people)), who[2]

    while batch := cursor.fetchmany(8192):
        for (
            t,
            seq,
            event,
            price,
            qty,
            actor,
            maker,
            before,
            after,
            gen,
            role,
            mg,
            mr,
        ) in batch:
            a, role = person(actor, t, gen, role)
            b = None
            if event == "hit":
                b, mr = person(maker, t, mg, mr)
                if not bars or bars[-1][0] != t:
                    bars.append([t, price, price, price, price, 0, 0, 0, 0, 0, 0])
                r = bars[-1]
                r[2], r[3], r[4] = max(r[2], price), min(r[3], price), price
                r[5] += abs(qty)
                r[6] += 1
                if not role or not mr:
                    complete_roles = False
                if role in roles:
                    r[roles[role]] += qty
                if mr in roles:
                    r[roles[mr]] -= qty
            events.setdefault(t, []).append(
                [seq, event, price, qty, a, b, before, after]
            )
    book = {
        "first": first,
        "last": last,
        "people": list(people),
        "events": events,
        "roles": complete_roles,
    }
    return book, np.asarray(bars, dtype=np.int64).reshape(-1, len(COLUMNS))
