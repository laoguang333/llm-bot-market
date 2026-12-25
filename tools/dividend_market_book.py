"""Recreate two S5 windows in a separate order-book audit and isolate order changes.

The highlighted market has not been chosen by looking at any intervention outcome.
The anchors come from its largest 30-tick fall and largest realized profit-taking volume.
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

from dividend_cycle_replay import audit_arm, plan
from dividend_market_results import write_csv
from dividend_market_study import study
from dividend_market_tapes import VIEW, load, original, require, sha

KEY = "baseline-10x-601001"


def prepare(root, long_root):
    ((source, ref),) = [(p, r) for k, p, r in original(long_root) if k == KEY]
    for name in ["input.toml", "summary.json", "bars.json", "roster.json"]:
        require(sha(source / name) == ref["files"][name], "reference market changed")
    idx = ref["ident"]
    info, raw = study(root / "tapes", KEY)
    require(
        info["replay"] and idx["multiple"] == 10 and idx["ticks"] == 240000,
        "unexpected source",
    )
    cases = {}
    for kind in ("taken", "drop"):
        (ev,) = [
            r
            for r in info["events"]
            if r["phase"] == "full" and r["stock"] == "S5" and r["event"] == kind
        ]
        end = ev["end"]
        ident = {
            "tick": end,
            "stock": "S5",
            "price_start": ev["p0"] / 100,
            "price_trigger": ev["p1"] / 100,
        }
        base = plan(idx, ident)
        if kind == "taken":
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
            arms["skip"] = [
                *base["replay"],
                "--intervene",
                f"skip-replace:all:{end - 29}:{end}",
            ]
        cases[kind] = {
            "event": ident,
            "commands": {k: [*v, "--profit-study"] for k, v in arms.items()},
        }
    return source, idx, ref, cases, raw


def run(root, long_root, exe, jobs):
    _, idx, ref, cases, _ = prepare(root, long_root)
    path = root / "book-601001"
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
        "key": KEY,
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


def verify(root, long_root, out):
    path = root / "book-601001"
    source, idx, ref, cases, raw = prepare(root, long_root)
    info = load(path / "manifest.json")
    require(
        info["cases"] == cases
        and info["source"] == idx
        and info["input"] == ref["files"],
        "different cases",
    )
    info.update(wall_seconds={}, files={})
    records, points, phase, flows, held = [], [], [], [], []
    for name, case in cases.items():
        reference = {}
        event = case["event"]
        t = event["tick"]
        for arm, cmd in case["commands"].items():
            k = f"{name}-{arm}"
            wall = load(path / (k + ".wall.json"))
            require(
                wall["code"] == 0 and wall["seconds"] > 0, "incomplete order-book run"
            )
            info["wall_seconds"][k] = wall["seconds"]
            folder = path / k
            proof, row, moments, desks, inventory = audit_arm(
                folder, cmd, arm, idx, event, source, reference
            )
            for fn in ("profit-orders.jsonl", "profit-bars.json"):
                proof[fn] = sha(folder / fn)
            info["files"][k] = proof
            config = load(folder / "summary.json")["book_study"]
            bar_data = load(folder / "profit-bars.json")[4]
            # For each new world also match every earlier S5 sale and tagged order.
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
                        bar_data[i][field] == raw[field][4, i],
                        "receipt history before intervention differs",
                    )
            segment = bar_data[(t - 29) // 5 : t // 5 + 1]
            profit = sum(b["taken"] for b in segment)
            if arm == "remove":
                require(
                    config["changed"] > 0 and not any(b["attempts"] for b in segment),
                    "profit sales remain",
                )
            ident = {"case": name, "arm": arm, "tick": t}
            records.append(
                {
                    **ident,
                    **row,
                    "taken": profit,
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
            with (folder / "profit-orders.jsonl").open("rb") as f:
                for line in f:
                    order = json.loads(line)
                    if order["stock"] != 4 or not t - 89 <= order["tick"] <= t + 200:
                        continue
                    row = by_tick.setdefault(order["tick"], [0, 0, set()])
                    row[0] += order["offered"]
                    row[1] += order["filled"]
                    if order["filled"]:
                        row[2].add(order["account"])
            book = load(folder / "book.json")
            require(
                sum(by_tick.get(u, (0, 0))[1] for u in range(t - 29, t + 1)) == profit,
                "lost profit receipts",
            )
            for tick in book["points"]:
                off, qty, people = by_tick.get(tick["tick"], (0, 0, []))
                points.append(
                    {
                        "case": name,
                        "arm": arm,
                        "end_tick": t,
                        **tick,
                        "offered": off,
                        "taken": qty,
                        "sellers": len(people),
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
    ]:
        write_csv(out / (fname + ".csv"), rows)
    (out / "proof.json").write_text(
        json.dumps(info, indent=2) + "\n", encoding="utf8", newline="\n"
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--original", type=Path, required=True)
    p.add_argument("--out", type=Path, default=VIEW / "market" / "book")
    p.add_argument(
        "--exe",
        type=Path,
        help="Run new simulations. Omit to verify existing results only.",
    )
    p.add_argument("--jobs", type=int, default=1)
    args = p.parse_args()
    if args.exe:
        run(args.root, args.original, args.exe, args.jobs)
    verify(args.root, args.original, args.out)


if __name__ == "__main__":
    main()
