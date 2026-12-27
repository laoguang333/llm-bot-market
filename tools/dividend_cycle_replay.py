"""Replay the first eligible 30-tick selloff of each long reference market.

Compare each unmodified prefix to the original long world, including trades,
flows and roster changes. All local filters start only inside an audited book.
"""

import argparse
import json
import subprocess
import time
from pathlib import Path

from dividend_book_study import ROLES, check_window, phase_stats
from dividend_cycle import SCENARIO
from dividend_cycle_effects import cohort, estimates
from dividend_five_check import load_run, read, require
from dividend_five_report import csv_file, proof
from dividend_lab import DEFAULT, ROOT, digest, legacy_env
from dividend_selloff_inventory import holdings


def intervals(t):
    return {
        "before": (t - 89, t - 60),
        "erosion": (t - 59, t - 30),
        "fall": (t - 29, t),
        "recovery": (t + 1, t + 50),
        "after": (t + 51, t + 200),
    }


def first_event(record):
    j = record["ident"]
    require(
        j["policy"] == "baseline"
        and j["multiple"] in (1, 10)
        and j["learners"] == 4000,
        "use the 1x or 10x long reference",
    )
    ramp = j["multiple"] == 10
    start, end = (j["ticks"] // 10, 9 * j["ticks"] // 10) if ramp else (0, j["ticks"])
    available = [
        e
        for e in record["table"]["selloffs"]
        if e["tick"] >= start + 89
        and e["tick"] + 200 < end
        and (not ramp or e["stock"] == "S5")
    ]
    return min(available, key=lambda r: (r["tick"], r["stock"]), default=None)


def plan(j, event, sellers=False, bid_controls=False):
    stock, t = event["stock"], event["tick"]
    start, end = t - 89, t + 200
    # The 1x reference is unchanged until tapering. The growing reference
    # also needs the original dividend calendar to keep the correct slope.
    ticks = min(j["ticks"], max(2000, ((end + 900) // 900 + 1) * 1000))
    flags = [
        "--five",
        "--threads",
        "1",
        "--ticks",
        str(ticks),
        "--learners",
        str(j["learners"]),
        "--seed",
        str(j["seed"]),
        "--balances",
        "--growth",
        f"S5={j['multiple']}",
        *(["--growth-ticks", str(j["ticks"])] if j["multiple"] == 10 else []),
        "--audit",
        "--calendar-ticks",
        str(j["ticks"]),
        "--book-study",
        f"{stock}:{start}:{end}",
    ]
    out = {"replay": flags}
    filters = [
        ("keep", "keep-bid:all"),
        ("join", "join-ask:all"),
        ("post", "post-sell:all"),
        ("postjoin", "post-sell,join-ask:all"),
        ("exit", "post-sell:exit"),
        ("risk", "no-sell:defensive"),
        ("rebound", "no-buy:carry,discount"),
    ]
    if bid_controls:
        require(not sellers and j["multiple"] == 1, "bid controls use 1x falls")
        filters = [("keep", "keep-bid:all"), ("skip", "skip-replace:all")]
    if sellers:
        require(
            j["multiple"] == 10 and stock == "S5", "seller checks use the growing S5"
        )
        filters.extend([("trend", "no-sell:trend"), ("shield", "no-sell:shield")])
    for arm, rule in filters:
        left, right = intervals(t)["recovery" if arm == "rebound" else "fall"]
        out[arm] = [*flags, "--intervene", f"{rule}:{left}:{right}"]
    return out


def same_history(full, short, cut):
    require(cut % 5 == 0, "prefix must end on a candle boundary")
    for a, b in zip(full, short, strict=True):
        require(
            len(a) * 5 >= cut and len(b) * 5 >= cut and a[: cut // 5] == b[: cut // 5],
            "replay differs from original before cut",
        )


def same_events(full, short, cut):
    require(
        [x for x in full["events"] if x["tick"] < cut]
        == [x for x in short["events"] if x["tick"] < cut],
        "event history before cut",
    )


def validate_source(ref, record):
    j = record["ident"]
    for fname in ("input.toml", "summary.json", "bars.json", "roster.json"):
        require(digest(ref / fname) == record["files"][fname], "source changed")
    require(read(ref / "summary.json")["seed"] == j["seed"], "wrong original seed")


def source_history(original, bars, log, cut, cycle_reference=False):
    """Require the entire common five-stock tape up to the first changed order.

    A reference recorded with --cycle can have extra attribution columns.
    That option cannot be combined with --book-study. Positions, trades,
    turnover, prices, role slots and every ordinary roster field still match.
    """
    history = read(original / "bars.json")["bars"]
    if cycle_reference:
        for series in history:
            for i in range(cut // 5):
                roles = series[i].pop("net_roles")
                slots = roles[:8]
                slots[6] += roles[8]
                require(
                    len(roles) == 9 and slots == series[i]["net_slots"],
                    "reference role totals",
                )
    same_history(history, bars, cut)
    del history
    roster = read(original / "roster.json")
    if cycle_reference:
        for r in roster["events"]:
            if r["tick"] < cut:
                for k in ("statement", "marks", "entry_withdrawn", "assessment"):
                    r.pop(k, None)
    same_events(roster, log, cut)
    require(
        [a for a in roster["changes"] if a["tick"] < cut]
        == [a for a in log["changes"] if a["tick"] < cut],
        "unmatched active trader counts",
    )


def audit_arm(
    path, flags, arm, j, event, original, reference, *, cycle_reference=False
):
    summary, _, bars, people, log, _, _, _ = load_run(path)
    require(
        summary["seed"] == j["seed"]
        and summary["calendar_ticks"] == j["ticks"]
        and summary["settings"]["five"]["growth"]
        == {"stock": 4, "multiple": j["multiple"]}
        and (
            j["multiple"] == 1
            or summary["settings"]["five"]["growth_ticks"] == j["ticks"]
        )
        and summary["threads"] == 1
        and summary["audited_account_ticks"] == summary["ticks"] * summary["accounts"],
        "audit scope",
    )
    details = proof(path, summary, flags)
    details["book.json"] = digest(path / "book.json")
    book = read(path / "book.json")
    stock, t = event["stock"], event["tick"]
    idx = next(i for i, s in enumerate(summary["stocks"]) if s["stock"] == stock)
    labels = [a["group"] for a in people]
    config = book["plan"]
    require(config == summary["book_study"], "book plan")
    check_window(book, bars[idx], labels, (idx, t - 89, t + 200))
    if arm == "replay":
        source_history(original, bars, log, t + 201, cycle_reference)
        require(
            round(event["price_start"] * 100) == bars[idx][(t - 30) // 5]["close"]
            and round(event["price_trigger"] * 100) == bars[idx][t // 5]["close"],
            "trigger price",
        )
        reference.update(bars=bars, book=book, log=log, regimes=details["regimes.json"])
    else:
        cut = config["first"]
        require(details["regimes.json"] == reference["regimes"], "changed regime")
        require(cut == (t + 1 if arm == "rebound" else t - 29), "filter timing")
        require(
            not config["changed"] or cut <= config["first_change"] <= config["last"],
            "change outside window",
        )
        same_history(reference["bars"], bars, cut)
        same_events(reference["log"], log, cut)
        same_events(reference["book"], book, cut)
        n = cut - config["start"]
        require(
            reference["book"]["opening"] == book["opening"]
            and reference["book"]["points"][:n] == book["points"][:n],
            "changed earlier quotes",
        )
        if not config["changed"]:
            same_history(reference["bars"], bars, t + 201)
    moments = {}
    desks = []
    for name, (begin, end) in intervals(t).items():
        phase, by_desk = phase_stats(book, labels, name, begin, end)
        moments[name] = phase
        desks.extend(by_desk)
    inventory = []
    if arm == "replay":
        inventory = holdings(
            book, people, intervals(t), ROLES, mark_column="gross_to_end_yuan"
        )
        flows = {(s["stage"], s["group"]): s for s in desks}
        for inv in inventory:
            r = flows[inv["stage"], inv["group"]]
            require(
                inv["net"] == r["net"] and inv["cancel_qty"] == r["cancel_bid"],
                "holdings outside tape",
            )

    def marked(at):
        # These are last-trade prices, including a carry if the book goes dry.
        return book["points"][at - config["start"]]["last"] / 100

    start = marked(t - 30)
    lows = [
        e["price"] for e in book["events"] if e["kind"] == "hit" and e["tick"] >= t - 29
    ]
    require(start == event["price_start"], "baseline price mismatch")
    row = {
        "changed": config["changed"],
        "start": start,
        "trigger": marked(t),
        "next50": marked(t + 50),
        "next200": marked(t + 200),
        "low": min(lows) / 100 if lows else None,
        "trigger_pct": 100 * (marked(t) / start - 1),
        "after200_pct": 100 * (marked(t + 200) / start - 1),
        "worst_pct": 100 * (min(lows) / 100 / start - 1) if lows else None,
        "rejects": sum(g["rejects"] for g in summary["groups"].values()),
        "liquidations": sum(g["liquidations"] for g in summary["groups"].values()),
    }
    return details, row, list(moments.values()), desks, inventory


def replay(exe, cache, source, out, sellers=False, bid_controls=False):
    summary = read(source / "summary.json")
    multiple = summary["settings"]["five"]["growth"]["multiple"]
    file = f"4000-{summary['ticks']}-baseline-{multiple}x-{summary['seed']}.json"
    record = read(cache / file)
    validate_source(source, record)
    j = record["ident"]
    event = first_event(record)
    require(not sellers or multiple == 10, "--sellers requires a 10x reference")
    require(not bid_controls or multiple == 1, "--bid-controls requires a 1x reference")
    commands = plan(j, event, sellers, bid_controls) if event else {}
    out.mkdir(parents=True, exist_ok=True)
    meta = {
        "source": j,
        "event": event,
        "commands": commands,
        "exe_sha256": digest(exe),
        "original": record["files"],
        "scenario_sha256": digest(SCENARIO),
    }
    path = out / "manifest.json"
    if path.exists():
        old = read(path)
        if old != meta:
            # Explicitly extending the same batch is safe only if every
            # original intervention, source and binary is unchanged. Existing
            # simulations are re-audited, never deleted or run over.
            require(
                sellers and event and old == {**meta, "commands": plan(j, event)},
                "cannot mix revisions or inputs in a replay",
            )
            write(out / "manifest-initial.json", old)
            write(path, meta)
    else:
        write(path, meta)
    reference = {}
    walls = read(out / "wall.json") if (out / "wall.json").exists() else {}
    result = {}
    for arm, flags in commands.items():
        folder = out / arm
        if not (folder / "summary.json").exists():
            require(
                not folder.exists(), "incomplete run, choose a clean output location"
            )
            started = time.monotonic()
            subprocess.run(
                [exe.resolve(), *flags, "--out", folder.resolve()], env=legacy_env(), cwd=ROOT, check=True
            )
            walls[arm] = time.monotonic() - started
            write(out / "wall.json", walls)
        files, row, phases, desks, inv = audit_arm(
            folder, flags, arm, j, event, source, reference
        )
        result[arm] = {
            "case": [row],
            "phases": phases,
            "flows": desks,
            "inventory": inv,
            "proof": files,
        }
        print(
            j["seed"],
            event["stock"],
            event["tick"],
            arm,
            row["trigger"],
            row["low"],
            row["next200"],
            row["changed"],
            flush=True,
        )
    write(out / "evidence.json", result)


def write(path, x):
    path.write_text(
        json.dumps(x, indent=2, allow_nan=False) + "\n", encoding="utf8", newline="\n"
    )


def contrasts(cases):
    rows = []
    matched = {(r["seed"], r["arm"]): r for r in cases}
    require(len(matched) == len(cases), "duplicate arm")
    for split in ("all", "development", "confirmation"):
        seeds = sorted(
            {r["seed"] for r in cases if split == "all" or r["cohort"] == split}
        )
        if not seeds:
            continue
        arms = {r["arm"] for r in cases} - {"replay"}
        pairs = [(arm, "replay", arm) for arm in sorted(arms)]
        if "skip" in arms:
            pairs.append(("keep_vs_skip", "skip", "keep"))
        for label, control, arm in pairs:
            for k in ("trigger_pct", "worst_pct", "after50_pct", "after200_pct"):
                comparisons = [
                    (matched[s, control][k], matched[s, arm][k])
                    for s in seeds
                    if matched[s, control][k] is not None
                    and matched[s, arm][k] is not None
                ]
                if not comparisons:
                    continue
                a, b = zip(*comparisons, strict=True)
                rows.append(
                    {"cohort": split, "arm": label, "metric": k, **estimates(a, b)}
                )
    return rows


def first_low(events, t):
    """The first execution of the minimum, including hits inside a tick."""
    best = min(
        (
            (e["price"], e["tick"])
            for e in events
            if e["kind"] == "hit" and t - 29 <= e["tick"] <= t + 200
        ),
        default=None,
    )
    return best if best is not None else (None, None)


def observations(path, checksum, case, t):
    """Preserve the whole audited strip. Prices are cents, not yuan."""
    require(digest(path) == checksum, "book changed after audit")
    book = read(path)
    cfg = book["plan"]
    require(
        (cfg["start"], cfg["end"]) == (t - 89, t + 200)
        and cfg["changed"] == case["changed"],
        "wrong interval or intervention",
    )
    keys = ("tick", "last", "bid", "ask", "bid_5c", "ask_5c")
    tape = [{k: row[k] for k in keys} for row in book["points"]]
    require(
        [row["tick"] for row in tape] == list(range(t - 89, t + 201)),
        "incomplete event tape",
    )
    for offset, name in [
        (59, "start"),
        (89, "trigger"),
        (139, "next50"),
        (289, "next200"),
    ]:
        require(tape[offset]["last"] == round(case[name] * 100), "event close mismatch")
    cents, tick = first_low(book["events"], t)
    require(
        (cents / 100 if cents is not None else None) == case["low"],
        "intraday low mismatch",
    )
    return (cfg["first_change"] if cfg["changed"] else None), tick, tape


def summarize(batches, out, with_points=False):
    receipts = {}
    stats = {k: [] for k in ("case", "phases", "flows", "inventory")}
    points = []
    for batch in batches:
        for p in sorted(batch.glob("*/manifest.json")):
            meta = read(p)
            j = meta["source"]
            event = meta["event"]
            key = str(j["seed"])
            require(key not in receipts, "duplicate seed")
            receipts[key] = meta
            if not event:
                continue
            data = read(p.parent / "evidence.json")
            require(
                meta["commands"]
                == plan(
                    j, event, "trend" in meta["commands"], "skip" in meta["commands"]
                )
                and set(data) == set(meta["commands"]),
                "missing arm",
            )
            meta["checksums"] = {k: v["proof"] for k, v in data.items()}
            meta["wall"] = read(p.parent / "wall.json")
            for arm, summary in data.items():
                tag = {
                    "seed": j["seed"],
                    "ticks": j["ticks"],
                    "cohort": cohort(j["ticks"], j["seed"]),
                    "multiple": j["multiple"],
                    "stock": event["stock"],
                    "tick": event["tick"],
                    "center_delta": event["center_delta"],
                    "arm": arm,
                }
                case = summary["case"][0]
                case["after50_pct"] = 100 * (case["next50"] / case["start"] - 1)
                if with_points:
                    first, low_tick, tape = observations(
                        p.parent / arm / "book.json",
                        summary["proof"]["book.json"],
                        summary["case"][0],
                        event["tick"],
                    )
                    case["first_change"] = first
                    case["low_tick"] = low_tick
                    points.extend(
                        {"seed": j["seed"], "arm": arm, **point} for point in tape
                    )
                for key, rows in stats.items():
                    rows.extend({**tag, **r} for r in summary[key])
    require(stats["case"], "no events")
    require(
        len({v["source"]["multiple"] for v in receipts.values()}) == 1,
        "separate general first falls from ramp S5 cases",
    )
    require(
        len({frozenset(v["commands"]) for v in receipts.values() if v["event"]}) == 1,
        "all replays must have the same interventions",
    )
    out.mkdir(parents=True)
    for key, rows in stats.items():
        csv_file(out / f"{key}.csv", rows)
    if points:
        csv_file(out / "points.csv", points)
    csv_file(out / "contrasts.csv", contrasts(stats["case"]))
    write(out / "evidence.json", receipts)
    print(len(receipts), "seeds,", len(stats["case"]), "audited windows")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, default=DEFAULT)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    extension = parser.add_mutually_exclusive_group()
    extension.add_argument(
        "--bid-controls",
        action="store_true",
        help="Compare keeping the bid with cancelling but skipping replacement in 1x falls",
    )
    extension.add_argument(
        "--sellers",
        action="store_true",
        help="Also suspend either trend or shield sales during each growing S5 fall",
    )
    parser.add_argument(
        "--points",
        action="store_true",
        help="Include verified tick series when compiling replay reports",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--sources", type=Path, nargs="+")
    mode.add_argument("--report", type=Path, nargs="+")
    args = parser.parse_args()
    if args.sources:
        if args.points:
            parser.error("--points is a --report option")
        if not args.cache:
            parser.error("--sources requires --cache")
        for source in args.sources:
            seed = read(source / "summary.json")["seed"]
            replay(
                args.exe,
                args.cache,
                source,
                args.out / str(seed),
                args.sellers,
                args.bid_controls,
            )
    else:
        if args.sellers or args.bid_controls:
            parser.error("--sellers and --bid-controls require --sources")
        summarize(args.report, args.out, args.points)
