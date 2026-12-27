"""Audit selected market windows and isolate the effect of changing orders.

The base cases use S5's fastest fall and largest realized profit-taking volume.
The follow-up targets S5 and S4 observations from the trailing-exit trial.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from dividend_book_study import COLUMNS, phase_stats
from dividend_cycle_replay import audit_arm, plan
from dividend_lab import legacy_env
from dividend_market_results import intervals, write_csv
from dividend_market_study import study
from dividend_market_tapes import (
    NAMES,
    VIEW,
    C,
    load,
    original,
    people,
    require,
    sha,
    take,
)

KEY = "baseline-10x-601001"
PRIMARY = "rolling-10x-601501"


TRAIL = "trailing-10x-601501"
DATA = {
    KEY: ("book-601001", "book"),
    PRIMARY: ("book-601501", "book-rolling"),
    TRAIL: ("book-trailing", "book-trailing"),
}


def cases_for(key, root, info, raw):
    def find(stock, phase, event):
        (ev,) = [
            r
            for r in info["events"]
            if r["phase"] == phase and r["stock"] == stock and r["event"] == event
        ]
        return ev

    if key != TRAIL:
        return {kind: find("S5", "full", kind) for kind in ("taken", "drop")}
    _, a = take(root / "tapes", key)
    close = a[4, C]
    row = intervals(close, raw, 4)
    t = row["worst_mass_tick"]
    require(t is not None and row["worst_mass_ret"] <= -0.05, "missing S5 burst")
    return {
        "mass": {
            "stock": "S5",
            "end": t + 30,
            "p0": int(close[t // 5]),
            "p1": int(close[t // 5 + 6]),
        },
        "sharp": find("S5", "full", "drop"),
        "lift": find("S5", "lift", "taken"),
        "s4": find("S4", "lift", "taken"),
    }


def prepare(root, long_root, key=KEY):
    primary = key != KEY
    info, raw = study(root / "tapes", key)
    extra = []
    if primary:
        source = root / ("trailing" if key == TRAIL else "rights") / key
        j = load(source / "summary.json")
        cfg = j["settings"]["five"]
        require(
            j["threads"] == 1
            and j["seed"] == 601501
            and j["ticks"] == 600000
            and j["accounts"] == 4004
            and cfg["rights"] == {"pct": 60, "tenure": 12000}
            and cfg["growth"] == {"stock": 4, "multiple": 10}
            and not cfg.get("growth_waves")
            and not info["replay"],
            "unexpected rolling market",
        )
        idx = {
            "seed": j["seed"],
            "ticks": j["ticks"],
            "learners": 4000,
            "multiple": 10,
            "policy": key.split("-")[0],
        }
        ref = {"files": {**info["source"], "input.toml": sha(source / "input.toml")}}
        # --cycle is incompatible with a book audit. Only the per-role
        # breakdowns disappear. Check all common fields against the long run.
        extra = ["--rights", "60:12000"]
        if key == TRAIL:
            extra.extend(["--trail-pct", "40"])
        for flag, value in zip(extra[::2], extra[1::2], strict=True):
            require(j["args"][j["args"].index(flag) + 1] == value, "command mismatch")
    else:
        ((source, ref),) = [(p, r) for k, p, r in original(long_root) if k == key]
        idx = ref["ident"]
        require(
            info["replay"] and idx["multiple"] == 10 and idx["ticks"] == 240000,
            "unexpected source",
        )
    for name in ["input.toml", "summary.json", "bars.json", "roster.json"] + (
        ["rights.json", "profit-bars.json"] if primary else []
    ):
        require(sha(source / name) == ref["files"][name], "reference market changed")
    cases = {}
    for kind, ev in cases_for(key, root, info, raw).items():
        end = ev["end"]
        ident = {
            "tick": end,
            "stock": ev["stock"],
            "price_start": ev["p0"] / 100,
            "price_trigger": ev["p1"] / 100,
        }
        base = plan(idx, ident, sellers=key == PRIMARY)
        if kind != "drop":
            arms = {
                "replay": base["replay"],
                "remove": [
                    *base["replay"],
                    "--intervene",
                    f"no-profit:all:{end - 29}:{end}",
                ],
            }
        else:
            require(
                ev["attempts"] == ev["taken"] == 0,
                "unexpected profit order in the known crash",
            )
            arms = {k: base[k] for k in ["replay", "keep", "post", "join", "rebound"]}
            if primary:
                arms["trend"] = base["trend"]
            arms["skip"] = [
                *base["replay"],
                "--intervene",
                f"skip-replace:all:{end - 29}:{end}",
            ]
        cases[kind] = {
            "event": ident,
            "commands": {k: [*v, *extra, "--profit-study"] for k, v in arms.items()},
        }
    return source, idx, ref, cases, raw


def run(root, long_root, exe, jobs, key=KEY):
    _, idx, ref, cases, _ = prepare(root, long_root, key)
    path = root / DATA[key][0]
    path.mkdir(parents=True, exist_ok=False)
    binary = path / exe.name
    shutil.copy2(exe, binary)
    batch = {
        f"{case}-{arm}": cmd
        for case, data in cases.items()
        for arm, cmd in data["commands"].items()
    }
    require(
        1 <= jobs <= len(batch)
        and (os.name != "nt" or jobs <= max(1, (os.cpu_count() or 1) // 2)),
        "worker limit",
    )
    meta = {
        "key": key,
        "source": idx,
        "input": ref["files"],
        "scenario_sha256": sha(Path("scenarios/dividend-five.toml")),
        "exe_sha256": sha(binary),
        "cases": cases,
        "workers": jobs,
    }
    (path / "manifest.json").write_text(
        json.dumps(meta, indent=2) + "\n", encoding="utf8"
    )

    def one(k):
        start = time.perf_counter()
        with (path / (k + ".log")).open("wb") as f:
            q = subprocess.run(
                [binary.resolve(), *batch[k], "--out", path / k],
                env=legacy_env(),
                stdout=f,
                stderr=subprocess.STDOUT,
                check=False,
            )
        result = {"seconds": time.perf_counter() - start, "code": q.returncode}
        (path / (k + ".wall.json")).write_text(json.dumps(result), encoding="utf8")
        q.check_returncode()
        print(k, round(result["seconds"], 2), "s", flush=True)

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        list(pool.map(one, batch))


def receipt_stats(stage, rows):
    """Sellers may retry or switch roles. Count distinct accounts within each slice."""
    return {
        "stage": stage,
        "attempts": len(rows),
        "offered": sum(r["offered"] for r in rows),
        "taken": sum(r["filled"] for r in rows),
        "trail": sum(r["filled"] for r in rows if r["trailing"]),
        "seller_count": len({r["account"] for r in rows if r["filled"]}),
        "net_floor_cents": sum(r["floor_cents"] for r in rows),
    }


def follow_receipts(rows, moments, sellers=None):
    """Do temporary suppressions leave pending sells after the filter has expired?"""
    origin = {r["stage"]: r for r in moments}
    start, end = origin["fall"]["start"], origin["fall"]["end"]
    for piece in moments:
        group = [r for r in rows if piece["start"] <= r["tick"] <= piece["end"]]
        numbers = receipt_stats(piece["stage"], group)
        require(
            numbers["taken"] <= piece["active_sell"], "tagged sales exceed active sales"
        )
        yield {"group": "all", "active": piece["active_sell"], **numbers}
        for label in sorted({r["strategy"] for r in group}):
            yield {
                "group": label,
                **receipt_stats(
                    piece["stage"], [r for r in group if r["strategy"] == label]
                ),
            }
    if sellers:
        for label, left, right in [
            ("fall", start, end),
            ("recovery", end + 1, end + 50),
            ("after", end + 51, end + 200),
            ("next200", end + 1, end + 200),
            ("overall", start, end + 200),
        ]:
            sample = [r for r in rows if left <= r["tick"] <= right]
            if label in ("next200", "overall"):
                yield {"group": "all", **receipt_stats(label, sample)}
            yield {
                "group": "original_sellers",
                **receipt_stats(label, [r for r in sample if r["account"] in sellers]),
            }
    for left in range(start, end + 1, 5):
        yield {
            "group": "all",
            **receipt_stats(
                f"fall_{left + 4}", [r for r in rows if left <= r["tick"] <= left + 4]
            ),
        }


def mini_windows(book, labels, moments):
    """Decompose the audited stages into non-overlapping five-tick intervals."""
    points = book["points"]
    first = points[0]["tick"]
    groups = [[] for _ in range(len(points) // 5)]
    for msg in book["events"]:
        groups[(msg["tick"] - first) // 5].append(msg)
    for moment in moments:
        right = moment["end"]
        first_index = (moment["start"] - first) // 5
        last_index = (right - first) // 5
        slices = []
        for i in range(first_index, last_index + 1):
            small = {"points": points[5 * i : 5 * i + 5], "events": groups[i]}
            lo = first + i * 5
            row, _ = phase_stats(small, labels, moment["stage"], lo, lo + 4)
            slices.append(row)
        require(
            slices[0]["start"] == moment["start"]
            and slices[-1]["end"] == right
            and slices[-1]["close"] == moment["close"]
            and all(
                sum(part[tag] for part in slices) == moment[tag] for tag in COLUMNS
            ),
            "unreconciled order-book subwindow",
        )
        yield from slices


def verify(root, long_root, out, key=KEY, *, only=None):
    primary = key != KEY
    source, idx, ref, cases, raw = prepare(root, long_root, key)
    path = root / DATA[key][0]
    schedule = load(source / "rights.json") if primary else None
    info = load(path / "manifest.json")
    require(
        info["key"] == key
        and info["cases"] == cases
        and info["source"] == idx
        and info["input"] == ref["files"],
        "different cases",
    )
    if only is not None:
        require(only and set(only) <= set(cases), "unknown event selection")
        info["partial"] = list(only)
    info.update(wall_seconds={}, files={})
    records, points, phase, flows, held = [], [], [], [], []
    small = []
    receipts = []
    for name, case in cases.items():
        if only is not None and name not in only:
            continue
        reference = {}
        event = case["event"]
        t = event["tick"]
        s = NAMES.index(event["stock"])
        for arm, cmd in case["commands"].items():
            k = f"{name}-{arm}"
            wall = load(path / (k + ".wall.json"))
            require(
                wall["code"] == 0 and wall["seconds"] > 0, "incomplete order-book run"
            )
            info["wall_seconds"][k] = wall["seconds"]
            folder = path / k
            proof, row, moments, desks, inventory = audit_arm(
                folder, cmd, arm, idx, event, source, reference, cycle_reference=primary
            )
            for fn in ("profit-orders.jsonl", "profit-bars.json"):
                proof[fn] = sha(folder / fn)
            summary = load(folder / "summary.json")
            if primary:
                schedule_replay = load(folder / "rights.json")
                require(
                    schedule_replay["initial"] == schedule["initial"]
                    and schedule_replay["recipients"] == schedule["recipients"] == 1200
                    and schedule_replay["swaps"]
                    == [r for r in schedule["swaps"] if r[0] < summary["ticks"]],
                    "different eligibility dates in the prefix",
                )
                proof["rights.json"] = sha(folder / "rights.json")
            info["files"][k] = proof
            config = summary["book_study"]
            bar_data = load(folder / "profit-bars.json")[s]
            # Match every earlier bar of both active and tagged sales.
            cut = t + 201 if arm == "replay" else config["first"]
            for i in range(cut // 5):
                for field in [
                    "attempts",
                    "taken",
                    "active",
                    "active_gain",
                    "net_floor_cents",
                ]:
                    require(
                        bar_data[i][field] == raw[field][s, i],
                        "receipt history before intervention differs",
                    )
            segment = bar_data[(t - 29) // 5 : t // 5 + 1]
            profit = sum(b["taken"] for b in segment)
            if arm == "remove":
                require(
                    config["changed"] > 0 and not any(b["attempts"] for b in segment),
                    "profit sales remain",
                )
            ident = {"case": name, "stock": event["stock"], "arm": arm, "tick": t}
            records.append(
                {
                    **ident,
                    **row,
                    "taken": profit,
                    "trailing": sum(b.get("trailing", 0) for b in segment),
                    "active": sum(b["active"] for b in segment),
                    "first_change": config["first_change"]
                    if config["changed"]
                    else None,
                }
            )
            phase.extend({**ident, **r} for r in moments)
            flows.extend({**ident, **r} for r in desks)
            held.extend({**ident, **r} for r in inventory)
            by_tick = {}
            observed = []
            with (folder / "profit-orders.jsonl").open("rb") as f:
                for line in f:
                    order = json.loads(line)
                    if order["stock"] != s or not t - 89 <= order["tick"] <= t + 200:
                        continue
                    observed.append(order)
                    row = by_tick.setdefault(order["tick"], [0, 0, set()])
                    row[0] += order["offered"]
                    row[1] += order["filled"]
                    if order["filled"]:
                        row[2].add(order["account"])
            if arm == "replay":
                reference["profits"] = {
                    r["account"]
                    for r in observed
                    if t - 29 <= r["tick"] <= t and r["filled"]
                }
            receipts.extend(
                {**ident, **r}
                for r in follow_receipts(observed, moments, reference["profits"])
            )
            book = load(folder / "book.json")
            if name == "drop":
                labels = [a["group"] for a in people(folder)]
                small.extend(
                    {**ident, **r} for r in mini_windows(book, labels, moments)
                )
            require(
                sum(by_tick.get(u, (0, 0))[1] for u in range(t - 29, t + 1)) == profit,
                "lost profit receipts",
            )
            for tick in book["points"]:
                off, qty, sellers = by_tick.get(tick["tick"], (0, 0, []))
                points.append(
                    {
                        "case": name,
                        "stock": event["stock"],
                        "arm": arm,
                        "end_tick": t,
                        **tick,
                        "offered": off,
                        "taken": qty,
                        "sellers": len(sellers),
                    }
                )
            print(k, records[-1], flush=True)
    out.mkdir(exist_ok=True, parents=True)
    for fname, rows in [
        ("cases", records),
        ("ticks", points),
        ("phases", phase),
        ("flows", flows),
        ("holdings", held),
        ("depth", small),
        ("receipts", receipts),
    ]:
        write_csv(out / (fname + ".csv"), rows)
    (out / "proof.json").write_text(
        json.dumps(info, indent=2) + "\n", encoding="utf8", newline="\n"
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--original", type=Path, required=True)
    p.add_argument("--out", type=Path)
    selection = p.add_mutually_exclusive_group()
    selection.add_argument(
        "--trailing",
        action="store_true",
        help="Audit actual S4 and S5 profit-taking bursts in the trailing exit trial.",
    )
    selection.add_argument(
        "--primary",
        action="store_true",
        help="Audit the 600,000-tick primary rolling-rights market, seed 601501.",
    )
    p.add_argument(
        "--exe",
        type=Path,
        help="Run new simulations. Omit to verify existing results only.",
    )
    p.add_argument("--jobs", type=int, default=1)
    args = p.parse_args()
    key = TRAIL if args.trailing else PRIMARY if args.primary else KEY
    if args.exe:
        run(args.root, args.original, args.exe, args.jobs, key)
    out = args.out or VIEW / "market" / DATA[key][1]
    verify(args.root, args.original, out, key)


if __name__ == "__main__":
    main()
