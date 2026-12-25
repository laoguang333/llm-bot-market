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
    for r in facts:
        r.update(
            trigger_cent=r["at_5374"],
            at50_cent=r["at_5424"],
            at200_cent=r["at_5574"],
            lowest_cent=r["low_5345_5574"],
            low50_cent=r["low_5375_5424"],
        )
    return {
        "key": "original",
        "tick": 5374,
        "ticks": 6000,
        "seed": 556204,
        "stock": "S5",
        "multiple": None,
        "cases": facts,
        "stages": stages,
        "flow": flow,
        "inventory": list(rows(folder / "inventory.csv")),
        "points": {k: packed(v) for k, v in points.items()},
    }


def append_book_event(books, roots, key, meta, entry):
    """Merge independent bid controls only after checking repeated branches."""
    proof = meta["checksums"]
    if key not in books:
        books[key] = entry
        roots[key] = meta
        return
    base = roots[key]
    current = books[key]
    require(
        all(
            meta[k] == base[k]
            for k in ("source", "original", "event", "scenario_sha256")
        )
        and all(
            entry[k] == current[k]
            for k in ("stages", "flow", "inventory", "stock", "tick")
        ),
        "replays do not refer to the same tape",
    )
    common = set(proof) & set(base["checksums"])
    require(common == {"replay", "keep"}, "repeated or unrelated event study")
    for arm in common:
        require(
            proof[arm] == base["checksums"][arm]
            and meta["commands"][arm] == base["commands"][arm]
            and current["points"][arm] == entry["points"][arm]
            and next(r for r in current["cases"] if r["arm"] == arm)
            == next(r for r in entry["cases"] if r["arm"] == arm),
            "shared branch changed",
        )
    for row in entry["cases"]:
        arm = row["arm"]
        if arm not in common:
            require(arm not in current["points"], "duplicate intervention")
            current["points"][arm] = entry["points"][arm]
            current["cases"].append(row)


def event_books(folders):
    books, roots = {}, {}
    for folder in folders:
        proof = read(folder / "evidence.json")
        facts = list(rows(folder / "case.csv"))
        stages = list(rows(folder / "phases.csv"))
        flow = [r for r in rows(folder / "flows.csv") if r["arm"] == "replay"]
        positions = list(rows(folder / "inventory.csv"))
        points = defaultdict(list)
        for p in rows(folder / "points.csv"):
            points[p["seed"], p["arm"]].append(
                [p[k] for k in ("tick", "last", "bid", "ask", "bid_5c", "ask_5c")]
            )
        require(
            set(points)
            == {(r["seed"], r["arm"]) for r in facts}
            == {(int(seed), arm) for seed, m in proof.items() for arm in m["commands"]},
            "missing replay in event report",
        )
        for seed, meta in proof.items():
            e, j = meta["event"], meta["source"]
            if not e:
                continue
            seed = int(seed)
            t, stock = e["tick"], e["stock"]
            key = f"{j['multiple']}-{seed}"
            cases = [r for r in facts if r["seed"] == seed]
            ticks = list(range(t - 89, t + 201))
            phases = {(r["arm"], r["stage"]): r for r in stages if r["seed"] == seed}
            require(
                len(cases) == len(meta["commands"]) and len(phases) == 5 * len(cases),
                "incomplete event phases",
            )
            for r in cases:
                arm = r["arm"]
                tape = points[seed, arm]
                require(
                    r["tick"] == t
                    and r["stock"] == stock
                    and r["multiple"] == j["multiple"]
                    and [p[0] for p in tape] == ticks
                    and all(
                        tape[i][1] == round(r[k] * 100)
                        for i, k in [
                            (59, "start"),
                            (89, "trigger"),
                            (139, "next50"),
                            (289, "next200"),
                        ]
                    ),
                    "event chart and report differ",
                )
                fall = phases[arm, "fall"]
                r.update(
                    rule=arm != "replay",
                    filtered_decisions=r["changed"],
                    trigger_cent=tape[89][1],
                    at50_cent=tape[139][1],
                    at200_cent=tape[289][1],
                    lowest_cent=round(r["low"] * 100) if r["low"] is not None else None,
                    low50_cent=phases[arm, "recovery"]["low"],
                    bid_empty_hit=fall["bid_empty_hit"],
                    bid_5c=fall["bid_5c"],
                    undercuts=fall["undercuts"],
                )
            entry = {
                "key": key,
                "tick": t,
                "stock": stock,
                **j,
                "cases": cases,
                "stages": [p for (k, _), p in phases.items() if k == "replay"],
                "flow": [p for p in flow if p["seed"] == seed],
                "inventory": [p for p in positions if p["seed"] == seed],
                "points": {r["arm"]: packed(points[seed, r["arm"]]) for r in cases},
            }
            append_book_event(books, roots, key, meta, entry)
    ordered = sorted(
        books.values(), key=lambda b: (-b["multiple"], b["ticks"], b["seed"])
    )
    order = [
        "replay",
        "keep",
        "skip",
        "post",
        "join",
        "postjoin",
        "exit",
        "risk",
        "trend",
        "shield",
        "rebound",
    ]
    for b in ordered:
        b["cases"].sort(key=lambda r: order.index(r["arm"]))
    return ordered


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


def groups_with_backing(table):
    groups = table["mandates"]
    cohorts = {
        c["group"]: c for c in table.get("backing", []) if c["replacements"] == "all"
    }
    if not cohorts:
        return groups
    out = []
    for r in groups:
        key = r["group"]
        if key in ("oracle", "chart"):
            out.append(r)
            continue
        parts = (
            [cohorts["private"], cohorts["public"]]
            if key == "ordinary"
            else [cohorts[key]]
        )
        require(sum(g["n"] for g in parts) == r["n"], "endowment cohort size")
        out.append(
            {
                **r,
                **{
                    k: sum(g[k] * g["n"] for g in parts) / r["n"]
                    for k in (
                        "mean_focus",
                        "margin",
                        "below_pct",
                        "below_before_cost_pct",
                    )
                },
            }
        )
    return out


def publish(cache, book, data_dir, out, events=()):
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
                "groups": groups_with_backing(table),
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
        "events": event_books(events),
        "fields": FIELDS,
    }
    data_dir.mkdir(exist_ok=True, parents=True)
    out.mkdir(exist_ok=True, parents=True)
    payload = "window.cycleStudy=" + compact(bundle) + ";"
    (data_dir / "data.js").write_text(payload + "\n", encoding="utf8", newline="\n")
    standalone(out, payload)
    print(
        f"{len(markets)} markets, {len(pairs)} pairs, {len(payload) / 1048576:.1f} MiB of data"
    )


def standalone(out, payload):
    html = (VIEW / "cycle.html").read_text(encoding="utf8")
    if not (out / "market.html").is_file():
        html = "\n".join(
            line for line in html.split("\n") if 'class="market-jump"' not in line
        )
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


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cache", type=Path, required=True)
    p.add_argument("--book", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True, help="standalone HTML directory")
    p.add_argument("--data-dir", type=Path, default=VIEW / "cycle")
    p.add_argument(
        "--events",
        type=Path,
        nargs="+",
        default=[],
        help="Replay report directories with --points",
    )
    args = p.parse_args()
    publish(args.cache, args.book, args.data_dir, args.out, args.events)
