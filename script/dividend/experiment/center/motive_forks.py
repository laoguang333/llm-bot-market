"""V4 paired forks. Reprice the same book with one cohort's new orders paused."""

import argparse
import csv
import json
from collections import Counter
from itertools import product

import numpy as np

from script.dividend.experiment.center.study import DEST, SESSION, SPLIT, WORK, regime, scales, triples
from script.dividend.analysis.liquidity import ROOT, require, roles
from script.dividend.analysis.macd_tape import NAMES, read_tape, tick
from script.dividend.analysis.episodes.s1_evolution import same_prefix
from script.dividend.experiment.sell.cascade import audit_positions, trace_book
from script.dividend.experiment.sell.results import digest, read, save_csv, verify_positions
from script.dividend.experiment.sell.study import execute, make_plan

FOLDER = WORK / "causes"
N = 6
LONG = {
    "persist": ("rotation",),
    "peers": ("flow", "funds"),
    "joint": ("both", "all_three"),
}


def choose(tape, mode):
    pool = []
    for i, x in enumerate(tape):
        levels = scales(x)
        if mode == "turn":
            # End of just the first stroke. No test on its subsequent reversal.
            for r in triples(x[: 60 * SESSION]):
                a, j = r["c"], r["t"]
                pool.append((j, i, a, regime(levels, a), -r["side"], 0, 0))
        else:
            with (WORK / "triples.csv").open(encoding="utf8") as f:
                for row in csv.DictReader(f):
                    if (
                        row["stock"] != NAMES[i]
                        or row["selected"] != "1"
                        or row["first"] == "0"
                    ):
                        continue
                    t = int(row["t"])
                    if t >= SPLIT:
                        continue
                    j = t + int(row["delay"]) // 5 - 4
                    lo, hi = int(row["low"]), int(row["high"])
                    if lo <= x[j, 3] <= hi:
                        pool.append(
                            (j, i, t, int(row["state"]), int(row["first"]), lo, hi)
                        )
    used = set()
    times = set()
    counts = Counter()
    for j, i, a, state, side, lo, hi in sorted(pool):
        day = j // SESSION
        if (
            day < 10
            or a // SESSION != day
            or (j + 64) // SESSION != day
            or (day, i) in used
            or j in times
            or counts[state, side] >= N
        ):
            continue
        used.add((day, i))
        times.add(j)
        counts[state, side] += 1
        yield {
            "stock": i,
            "at": tick(j),
            "price": int(tape[i, j, 3]),
            "high": int(tape[i, j, 1]),
            "j": j,
            "anchor": a,
            "state": state,
            "side": side,
            "low": lo,
            "upper": hi,
        }
    require(len(used) == 6 * N, "insufficient cases")


def probes(mode):
    windows = [(1, 40)] if mode == "turn" else [(1, 20), (21, 60)]
    if mode in LONG:
        windows = [(1, 260)]
    for (first, last), role, d in product(
        windows, LONG.get(mode, ("rotation", "flow", "funds")), (1, -1)
    ):
        rule = {"start": first, "end": last, "side": "Buy" if d == 1 else "Sell"}
        spec = {}
        if role in ("funds", "all_three"):
            spec["pause"] = dict(
                **rule, accounts={"start": 804, "end": 807}, clear=False
            )
        if role != "funds":
            styles = ["rotation", "flow"] if role in ("both", "all_three") else [role]
            spec["mute"] = dict(**rule, styles=styles)
        yield (role, d, first), dict(sell_ticks=0, **spec)


def prepare(tape, modes):
    FOLDER.mkdir(exist_ok=True)
    for mode in modes:
        cases = list(choose(tape, mode))
        print(mode, len(cases), cases[-1], flush=True)
        make_plan(
            FOLDER,
            mode,
            cases,
            reference=(ROOT / "sell-study/reference").as_posix(),
            grid=[],
            delays=[],
            styles=[],
            window=80,
            horizon=320,
            trace=True,
            pair_hold=False,
            probes=[p for _, p in probes(mode)],
        )


def score(mode, x, c, bars):
    j, a, d = c["j"], c["anchor"], c["side"]
    if mode == "turn":
        # Replay recognition from the identical prefix. Allow the first
        # extreme to be revised after intervention.
        path = np.vstack([x[: j + 1, :5], bars[:64, :5]])
        z = next(
            (
                r
                for r in triples(path)
                if r["a"] == a and r["side"] == -d and r["t"] > j
            ),
            None,
        )
        made = int(bool(z and z["dense"]))
        return {
            "made": made,
            "third": int(z is not None),
            "confirmed": tick(z["t"]) if z else 0,
            "move40": d * (bars[7, 3] - c["price"]),
            "move200": d * (bars[39, 3] - c["price"]),
        }
    edge = c["upper"] if d == 1 else c["low"]
    delta = d * (bars[:, 3] - edge)
    return {
        "first": int((delta[:4] > 0).all()),
        "held": int(delta[11] > 0),
        "final": int(np.median(delta[44:52]) > 0),
        "outside": int(sum(delta[:52] > 0)),
        "move20": delta[3],
        "move60": delta[11],
    }


def audit(tape, mode, groups, lut):
    cases = list(choose(tape, mode))
    out = FOLDER / (mode + "-run")
    meta = read(FOLDER / (mode + ".manifest.json"))
    spec = read(out / "plan.json")
    verify = read(out / "verified.json")
    require(
        digest(FOLDER / "dividend-sell.exe") == meta["binary_sha256"]
        and digest(out / "plan.json") == meta["plan_sha256"]
        and verify["seed"] == 569999045
        and verify["accounts"] == 807
        and verify["controls"] == 2 * len(cases),
        "replay config",
    )
    arms = list(probes(mode))
    require(
        spec["probes"] == [p for _, p in arms]
        and verify["trials"] == len(cases) * (2 + len(arms)),
        "plan",
    )
    result = []
    with (out / "results.jsonl").open("rb") as f:
        for case in cases:
            x = tape[case["stock"]]
            j = case["j"]
            labels = {i: groups[v] for i, v in enumerate(lut[case["at"]])}
            for (role, d, start), probe in [(("base", 0, 0), {})] + arms:
                r = json.loads(next(f))
                require(
                    all(case[k] == v for k, v in r["case"].items())
                    and r["pause"] == probe.get("pause")
                    and r["mute"] == probe.get("mute"),
                    "case",
                )
                verify_positions(r, 1)
                duration = 260 if mode in LONG else 160
                audit_positions(r, duration)
                trace_book(r, labels, duration)
                bars = np.array(r["bars"])
                require((bars[:, 4] > 0).all(), "missing bar")
                if role == "base":
                    baseline = r
                    require(
                        np.array_equal(bars[:, :8], x[j + 1 : j + 65]),
                        "control OHLCV or funds",
                    )
                else:
                    same_prefix(baseline, r, start - 1)
                stats = score(mode, x, case, bars)
                if mode == "leave" and start != 1:
                    require(stats["first"] == 1, "departure before intervention")
                result.append(
                    dict(
                        stock=NAMES[case["stock"]],
                        at=case["at"],
                        state=case["state"],
                        side=case["side"],
                        role=role,
                        order=d,
                        start=start,
                        **stats,
                    )
                )
            require(json.loads(next(f)) == baseline, "restore")
        require(not f.read(), "extra paths")
    save_csv(DEST / ("motive-" + mode + ".csv"), result)
    for role, d, start in [("base", 0, 0)] + [key for key, _ in arms]:
        q = [
            r
            for r in result
            if r["role"] == role and r["order"] * r["side"] == d and r["start"] == start
        ]
        print(
            mode,
            role,
            d,
            start,
            len(q),
            {k: int(sum(r[k] for r in q)) for k in stats if k != "confirmed"},
            flush=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launch", action="store_true")
    parser.add_argument(
        "--modes",
        nargs="+",
        choices=["turn", "leave", *LONG],
        default=["turn", "leave", *LONG],
    )
    args = parser.parse_args()
    tape = read_tape(ROOT / "official")
    if args.launch:
        prepare(tape, args.modes)
        execute(FOLDER, args.modes, 3, WORK / "fork.exe")
    groups, lut = roles(ROOT / "official")
    for mode in args.modes:
        audit(tape, mode, groups, lut)
