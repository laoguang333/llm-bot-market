"""Freeze inputs before a pulse. No future outcome is used in sampling."""

import argparse
import csv
import json
from collections import Counter
from hashlib import sha256

import numpy as np

from script.dividend.experiment.buy.chan import chan
from script.dividend.experiment.buy.runs import ORIGINAL, SEEDS, folder, reference
from script.dividend.experiment.buy.source import check
from script.dividend.experiment.center.study import SESSION, triples
from script.dividend.analysis.liquidity import ROOT, require
from script.dividend.analysis.macd import evidence, pairs, signed_indicators
from script.dividend.analysis.macd_tape import BAR, OPEN, candles, tick

MAIN = 1_000_000  # cents, inclusive of both percentage and minimum per-share fees
SMALL = 500_000
LARGE = 2_000_000
WINDOW = 80
START = 10
STOP = 494
SHORT = 320
LONG = 960


def draw(seed, stock, t, purpose):
    # Counter based so adding a later signal cannot change earlier selections.
    return int.from_bytes(
        sha256(f"{seed}/{stock}/{t}/{purpose}".encode()).digest()[:8], "little"
    )


def allowed(t):
    return START <= t // SESSION < STOP and (t % SESSION + 1) * BAR + WINDOW < OPEN


def cohort(seed, tape):
    episodes = {}
    held = {}
    for s, x in enumerate(tape):

        def include(t, what, value, *, s=s, x=x):
            t = int(t)
            if not allowed(t) or not x[t, 4]:
                return
            key = (t, s)
            if key not in episodes:
                episodes[key] = {
                    "t": t,
                    "stock": s,
                    "at": tick(t),
                    "price": int(x[t, 3]),
                }
            require(what not in episodes[key], "repeated signal")
            episodes[key][what] = value

        for day in range(START, STOP):
            k = day * SESSION + draw(seed, s, day, "clock") % (
                (OPEN - WINDOW) // BAR - 1
            )
            include(k, "clock", True)
        for r in triples(x[: STOP * SESSION]):
            if r["dense"] and draw(seed, s, r["t"], "center") % 20 == 0:
                include(r["t"], "new_center", True)
        bars, ends = candles(x[: STOP * SESSION], BAR)
        aligned = signed_indicators(bars)
        for pair in pairs(bars):
            flags = evidence(bars, aligned, pair)
            if flags["side_ok"]:
                include(
                    ends[pair[-2]],
                    "macd",
                    {"side": int(pair[-1]), "kind": int(flags["kind"])},
                )
        for width in (5, 20, 80):
            for sig in chan(x, width):
                t = sig["at_index"]
                kind = sig["kind"]
                if kind == "held":
                    held[s + 1, tick(t), width] = (int(sig["weak"] == 1), sig["side"])
                elif (
                    kind == "one"
                    and (width != 5 or draw(seed, s, t, "single") % 6)
                    or kind == "direct"
                    and width != 5
                ):
                    continue
                include(t, kind + str(width), sig)
    if seed == ORIGINAL and (ROOT / "chan/first-signals.csv").exists():
        with (ROOT / "chan/first-signals.csv").open(encoding="utf-8-sig") as f:
            prior = {
                (int(r["股票"][1:]), int(r["识别tick"]), int(r["周期tick"])): (
                    int(r["面积减弱"]),
                    1 if r["方向"] == "顶" else -1,
                )
                for r in csv.DictReader(f)
            }
        require(prior == held, "old two-centre definition changed")
    for k in sorted(episodes):
        yield episodes[k]


def schedule(seed, item):
    s, t = item["stock"], item["t"]
    draw_id = draw(seed, s, t, "replicate") % 10
    sizes = [MAIN]
    horizon = SHORT
    if item.get("clock"):
        if draw_id in (0, 1):
            sizes.extend([SMALL, LARGE])
        elif draw_id in (2, 3):
            horizon = LONG
    action = {k: item[k] for k in ("at", "price", "stock")}
    action.update(budgets=sizes, repeat_control=draw(seed, s, t, "reset") % 50 == 0)
    # Divide the main line into contiguous chronological shards, so a worker
    # replays the common prefix once. Never use a perturbed state to continue.
    name = (
        "long"
        if horizon == LONG
        else f"part{1 + sum(t >= n * SESSION for n in (185, 350))}"
    )
    return name, horizon, action


def freeze(path, obj):
    if path.exists():
        require(
            json.loads(path.read_text(encoding="utf8")) == obj,
            "different frozen plan " + str(path),
        )
    else:
        path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf8")


def plan(seed):
    check(seed)
    path = folder(seed)
    tape = np.load(path / "tape.npy", mmap_mode="r")
    items = list(cohort(seed, tape))
    freeze(path / "events.json", items)
    specs = {}
    for item in items:
        name, horizon, c = schedule(seed, item)
        specs.setdefault(
            name,
            {
                "seed": seed,
                "window": WINDOW,
                "horizon": horizon,
                "reference": reference(seed).as_posix(),
                "cases": [],
            },
        )["cases"].append(c)
    require(
        len(items) == len({(i["stock"], i["at"]) for i in items}), "duplicate anchor"
    )
    for name, spec in sorted(specs.items()):
        freeze(path / (name + ".json"), spec)
        print(
            seed,
            name,
            len(spec["cases"]),
            sum(len(c["budgets"]) + 1 + c["repeat_control"] for c in spec["cases"]),
            flush=True,
        )
    print(seed, Counter(k for item in items for k in item), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("seeds", type=int, choices=SEEDS, nargs="+")
    for seed in parser.parse_args().seeds:
        plan(seed)
