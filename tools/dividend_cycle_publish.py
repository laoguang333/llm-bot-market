"""Build a portable Chinese ECharts viewer for the verified long experiments."""

import argparse
import base64
import csv
import gzip
import json
from collections import defaultdict
from pathlib import Path

import numpy as np
from dividend_cycle import growth_calendar
from dividend_cycle_prices import FIELDS
from dividend_cycle_report import compare
from dividend_five_check import read, require
from dividend_five_report import VIEW, compact, packed


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            for key, value in r.items():
                if value is None or not value:
                    r[key] = None
                else:
                    try:
                        r[key] = int(value)
                    except ValueError:
                        try:
                            r[key] = float(value)
                        except ValueError:
                            pass
            yield r


def book_data(folder):
    facts = list(rows(folder / "counterfactuals.csv"))
    stages = [r for r in rows(folder / "phases.csv") if r["arm"] == "replay"]
    flow = [r for r in rows(folder / "flows.csv") if r["arm"] == "replay"]
    points = defaultdict(list)
    for p in rows(folder / "points.csv"):
        points[p["arm"]].append(
            [p[k] for k in ("tick", "last", "bid", "ask", "bid_5c", "ask_5c")]
        )
    require(
        set(points) == {x["arm"] for x in facts}
        and all(len(v) == 375 for v in points.values()),
        "book history",
    )
    return {
        "cases": facts,
        "stages": stages,
        "flow": flow,
        "points": {k: packed(v) for k, v in points.items()},
    }


def series_payload(value):
    """Lossless column differences for the portable viewer.

    Use exact integers at the original precision of the chart data. Prices,
    total cash and endpoint times must survive encoding without rounding.
    """
    raw = np.asarray(json.loads(gzip.decompress(base64.b64decode(value))), dtype=float)
    scale = [
        100_000 if k in ("center", "sample") else 100 if k == "other" else 1
        for k in FIELDS
    ]
    fixed = np.rint(raw * scale).astype(np.int64)
    require(np.array_equal(raw, fixed / scale), "unexpected chart precision")
    delta = np.diff(fixed, axis=0, prepend=0)
    require(np.array_equal(np.cumsum(delta, axis=0), fixed), "price series overflow")
    return packed({"scales": scale, "columns": delta.T.tolist()})


def publish(cache, book, data_dir, out):
    records = [read(p) for p in cache.glob("*.json")]
    records.sort(
        key=lambda r: (
            r["ident"]["learners"],
            r["ident"]["ticks"],
            r["ident"]["seed"],
            r["ident"]["policy"],
            r["ident"]["multiple"],
        )
    )
    pairs = [row for row in compare(records) if row["multiple"] == 10]
    include = {(p["ticks"], p["seed"], p["policy"]) for p in pairs}

    def available(a):
        return (
            a["multiple"] in (1, 10) and (a["ticks"], a["seed"], a["policy"]) in include
        )

    records = [r for r in records if available(r["ident"])]
    require(len(records) == 2 * len(pairs), "incomplete comparison")
    require(
        pairs and len({r["ident"]["learners"] for r in records}) == 1,
        "a single population is required",
    )
    markets = []
    for r in records:
        table = r["table"]
        j = table["markets"][0]
        stock = next(row for row in table["stocks"] if row["stock"] == j["focus"])
        require(j["focus"] == "S5", "this viewer compares S5")
        markets.append(
            {
                **r["ident"],
                "growth_ticks": growth_calendar(
                    r["ident"]["ticks"], r["ident"]["policy"]
                ),
                "market": j,
                "stock": stock,
                "groups": table["mandates"],
                "operators": table["operators"],
                "windows": table["windows"],
                "timeline": [
                    {
                        k: item[k]
                        for k in (
                            "start",
                            "end",
                            "stops",
                            "exits",
                            "entries",
                            "min_trading",
                            "mean_trading",
                            "selloffs",
                            "focus_trades",
                            "focus_vwap",
                            "cash",
                        )
                    }
                    for item in table.get("timeline", [])
                ],
                "worst": sorted(
                    [e for e in table["selloffs"] if e["stock"] == j["focus"]],
                    key=lambda e: -e["worst_pct"],
                )[:8],
                **r["view"],
                "candles": series_payload(r["view"]["candles"]),
            }
        )
    bundle = {
        "markets": markets,
        "pairs": pairs,
        "book": book_data(book),
        "fields": FIELDS,
    }
    data_dir.mkdir(exist_ok=True, parents=True)
    out.mkdir(exist_ok=True, parents=True)
    payload = "window.cycleStudy=" + compact(bundle) + ";"
    (data_dir / "data.js").write_text(payload + "\n", encoding="utf8", newline="\n")
    html = (VIEW / "cycle.html").read_text(encoding="utf8")
    css = (VIEW / "cycle.css").read_text(encoding="utf8")
    html = html.replace(
        '<link rel="stylesheet" href="cycle.css" />', "<style>" + css + "</style>"
    )
    for src in (
        "../../tools/debugger/vendor/echarts-5.6.0.min.js",
        "cycle/data.js",
        "cycle.js",
    ):
        tag = f'<script src="{src}"></script>'
        require(tag in html, "missing application component " + src)
        js = (
            payload
            if src == "cycle/data.js"
            else (VIEW / src).read_text(encoding="utf8")
        )
        html = html.replace(
            tag, "<script>" + js.replace("</script>", r"<\/script>") + "</script>"
        )
    (out / "cycle.html").write_text(html, encoding="utf8", newline="\n")
    print(
        f"{len(markets)} markets, {len(pairs)} pairs, {len(payload) / 1048576:.1f} MiB of data"
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cache", type=Path, required=True)
    p.add_argument("--book", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True, help="standalone HTML directory")
    p.add_argument("--data-dir", type=Path, default=VIEW / "cycle")
    args = p.parse_args()
    publish(args.cache, args.book, args.data_dir, args.out)
