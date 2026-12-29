"""Export a self-contained five-stock research board. No live market hooks."""

from __future__ import annotations

import argparse
import base64
import gzip
import html
import json
import re
import sys
from datetime import datetime
from pathlib import Path

import numpy as np

from script.dividend.analysis.periods import (
    DEFAULT_PERIODS,
    MACD_PRESETS,
    Calendar,
    candles,
    macd,
)
from script.dividend.market import store
from script.dividend.market.history import Source, incumbents, indexed, read_book

HERE = Path(__file__).parent
WEB = HERE / "web"
VENDOR = HERE.parents[1] / "common/vendor"
# Optional annotations belong to the case, never to the chart renderer.
BOOKMARKS = {
    "dividend-lab-v4-s1-438209": [
        {"stock": "S1", "tick": t, "price": 2397, "label": label}
        for t, label in [(438347, "第一次 23.97"), (438402, "第二次 23.97")]
    ]
}


def add_arguments(parser):
    parser.add_argument(
        "runs", type=Path, nargs="*", help="一个或多个原局目录或列式缓存目录"
    )
    pick = parser.add_mutually_exclusive_group()
    pick.add_argument(
        "--latest", action="store_true", help="从只读索引选择最新有行情的局"
    )
    pick.add_argument("--seed", type=int, help="从索引选择唯一匹配的种子")
    parser.add_argument("--db", type=Path, default=store.RUNS / "experiments.duckdb")
    parser.add_argument("--html", "--out", type=Path, help="写入新的单文件 HTML")
    parser.add_argument("--stock", default="S1", help="初始股票，默认 S1")
    parser.add_argument("--at", type=int, help="首局打开时的原局 tick，保留后续回放")
    parser.add_argument(
        "--through", type=int, help="仅导出截至该原局 tick 的数据，不含事后标注"
    )
    parser.add_argument(
        "--days", type=int, help="仅保留定位点附近 N 个交易日，指标仍从原局预热"
    )
    parser.add_argument(
        "--book-ticks",
        type=int,
        default=2160,
        help="每股最多导出的开市逐笔 tick 数，0 关闭",
    )
    parser.add_argument("--open", action="store_true", help="导出后在默认浏览器打开")


def dataset(source, args, *, primary=True):
    """Bind the view, ledger coverage and optional landmarks to one source."""
    summary, clock = source.summary, source.clock
    meta = summary.get("storage", {})
    if args.stock not in source.symbols:
        raise ValueError(f"本局没有 {args.stock}")
    if args.through is not None and not 0 <= args.through < summary["ticks"]:
        raise ValueError("--through 必须在原局时间范围内")
    last = clock.last_open(
        summary["ticks"] - 1 if args.through is None else args.through
    )
    if args.book_ticks < 0:
        raise ValueError("--book-ticks 不能为负数")
    scope = source.book_scope() if args.book_ticks else None
    marks = []
    if scope and args.through is None:
        for mark in BOOKMARKS.get(source.projection.get("episode"), []):
            t = mark["tick"]
            width = DEFAULT_PERIODS[1]
            close = t + width - 1 - (t % clock.period) % width
            if close <= last:
                marks.append(dict(**mark, close=close))
    # Other runs can be shorter or use a different session calendar.
    at = args.at if primary else None
    if at is None:
        at = marks[-1]["close"] if marks and args.stock == marks[-1]["stock"] else last
    if not 0 <= at <= last or clock.last_open(at) != at:
        raise ValueError(f"--at 必须是 T0 到 T{last} 之间的开市 tick")
    first = 0
    if args.days is not None:
        if not clock.period or args.days <= 0:
            raise ValueError("--days 需要分日交易的局和正数天数")
        end_day = min(last // clock.period, at // clock.period + args.days // 3)
        first = max(0, end_day + 1 - args.days) * clock.period
        last = min(last, first + (args.days - 1) * clock.period + clock.opened - 1)
    book = None
    if scope:
        symbols, a, b = scope
        a, b = max(a, first), min(b, last)
        if a <= b:
            # Keep the cursor inside the excerpt and allow some forward steps.
            size = args.book_ticks
            stop = min(b, clock.shift(max(at, a), size // 3))
            start = max(a, clock.shift(stop, 1 - size))
            stop = min(b, clock.shift(start, size - 1))
            book = {"symbols": symbols, "first": start, "last": stop}
    marks = [m for m in marks if book and book["first"] <= m["tick"] <= book["last"]]
    level = meta.get("level", "legacy")
    title = source.projection.get("purpose") or meta.get("purpose") or source.root.name
    if args.through is not None:
        title = f"截取至 T{last}"
    elif source.projection.get("episode") in BOOKMARKS:
        title = "V4 · 两次 23.97"
    # Keep 64-bit seed and order identifiers out of JavaScript Number conversions.
    info = {
        "name": title,
        "source": source.root.name,
        "seed": str(summary["seed"]),
        "accounts": summary["accounts"],
        "threads": summary["threads"],
        "level": level,
        "hash": source.fingerprint,
        "revision": source.projection.get("revision") or meta.get("revision"),
        "bookRevision": source.projection.get("book_revision"),
        "bookHash": source.projection.get("book_sha256"),
        "symbols": source.symbols,
        "period": clock.period,
        "opened": clock.opened,
        "base": clock.base,
        "first": first,
        "last": last,
        "at": at,
        "book": book,
        "marks": marks,
        "cut": args.through is not None,
        "hasBars": source.bars.is_file(),
        "audit": meta.get("audit", bool(summary.get("audited_account_ticks"))),
    }
    if not info["hasBars"] and book:
        # A book-only run has no prices outside the exported excerpt.
        info.update(first=book["first"], last=book["last"])
    elif not info["hasBars"]:
        if args.through is not None or (primary and args.at is not None):
            raise ValueError("汇总局没有可截取的行情记录")
        info["summary"] = [
            {"stock": s["stock"], "trades": s["trades"], "close": s.get("close")}
            for s in summary["stocks"]
        ]
    return info


def pack_series(rows, first, missing=()):
    """Warm indicators before clipping. Positions 11–16 hold two MACDs, 17–18 MA."""
    close = np.ma.getdata(rows[:, 4])
    i = int(np.searchsorted(rows[:, 0], first))
    visible = rows[i:].tolist()
    values = [
        np.round(a[i:], 6).tolist() for p in MACD_PRESETS for a in macd(close, *p)
    ]
    total = np.cumsum(close, dtype=np.int64)
    for size in (5, 20):
        mean = [None] * min(len(close), size - 1)
        if len(close) >= size:
            mean.extend(((total[size - 1 :] - np.r_[0, total[:-size]]) / size).tolist())
        values.append(mean[i:])
    for row, indicators in zip(visible, zip(*values, strict=True), strict=True):
        for column in missing:
            row[column] = None
        row.extend(indicators)
    return {"rows": visible, "prior": int(close[i - 1]) if i else None, "skipped": i}


def stock_data(con, source, info, stock, changes):
    clock = source.clock
    first, last = info["first"], info["last"]
    data = {}
    book = None
    scope = info["book"]
    if scope and stock in scope["symbols"]:
        book, prints = read_book(
            con, source, stock, scope["first"], scope["last"], changes
        )
        missing = () if book["roles"] else (7,)
        data[1] = pack_series(prints, first, missing)
    if info["hasBars"]:
        for w, values in source.periods(con, stock, last, clock.widths).items():
            data[w] = pack_series(values, first)
    elif book:
        # --output summary --record-book has no price file. Use only intervals
        # wholly covered by the excerpt, even if its first tick is mid-candle.
        one = Calendar(clock.period, clock.opened, 1)
        for w in clock.widths:
            bars = candles(prints, one, w, book["last"])
            ends = bars[:, 0]
            phase = ends % clock.period if clock.period else ends
            data[w] = pack_series(
                bars[ends - phase % w >= book["first"]], first, missing
            )
    return {"series": data, "book": book}


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def encode_chunk(data, *, level=2):
    """Encode the offline payload read by Replay.unpack."""
    raw = compact(data).encode()
    return base64.b64encode(gzip.compress(raw, compresslevel=level, mtime=0)).decode()


def chart_assets():
    """Shared panel, model and offline renderer for replay and experiment views."""
    notices = "\n".join(
        (VENDOR / f"ECHARTS-{k}").read_text(encoding="utf8")
        for k in ("NOTICE", "LICENSE")
    )
    return {
        "PANEL": (WEB / "workbench-panel.html").read_text(encoding="utf8").rstrip(),
        "LICENSE": html.escape(notices),
        "VENDOR": (VENDOR / "echarts-5.6.0.min.js").read_text(encoding="utf8"),
        "MODEL": (WEB / "workbench-model.js").read_text(encoding="utf8"),
        "CHART": (WEB / "workbench-chart.js").read_text(encoding="utf8"),
    }


def render(sources, args):
    import duckdb

    if not sources:
        raise ValueError("请指定原局、列式缓存目录或 --latest")
    runs = [dataset(source, args, primary=i == 0) for i, source in enumerate(sources)]
    config = {
        "runs": runs,
        "stock": args.stock,
        "periods": DEFAULT_PERIODS,
        "presets": MACD_PRESETS,
    }
    chunks = []
    with duckdb.connect(config={"threads": 2}) as con:
        for i, (source, info) in enumerate(zip(sources, runs, strict=True)):
            if "summary" in info:
                continue
            changes = {}
            if info["book"] and not source.projection:
                changes = incumbents(source, info["book"]["last"])
            for j, stock in enumerate(source.symbols):
                zipped = encode_chunk(stock_data(con, source, info, stock, changes))
                chunks.append(
                    f'<script type="application/octet-stream" id="data-{i}-{j}">{zipped}</script>'
                )
    parts = {
        **chart_assets(),
        "CONFIG": compact(config).replace("<", "\\u003c"),
        "CHUNKS": "\n".join(chunks),
        "STYLE": (WEB / "workbench.css").read_text(encoding="utf8"),
        "APP": (WEB / "workbench.js").read_text(encoding="utf8"),
    }
    template = (HERE / "workbench.html").read_text(encoding="utf8")
    return re.sub(r"%%([A-Z]+)%%", lambda m: parts[m[1]], template)


def export(args):
    if args.runs and (args.latest or args.seed is not None):
        raise ValueError("选择局目录或索引查询中的一种")
    out = args.html or store.RUNS / f"board-{datetime.now():%Y%m%d-%H%M%S-%f}.html"
    if out.exists():
        raise FileExistsError(f"请为看板指定新文件，已有 {out}")
    if args.latest or args.seed is not None:
        sources = [indexed(args.db, args.seed)]
    else:
        sources = [Source.read(p) for p in args.runs]
    page = render(sources, args)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("x", encoding="utf8", newline="\n") as f:
        f.write(page)
    print("五股复盘看板", out.absolute())
    if args.open:
        import webbrowser

        webbrowser.open(out.absolute().as_uri())
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_arguments(parser)
    try:
        export(parser.parse_args())
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    sys.exit(main())
