"""Run V4 inventory counterfactuals on the five-stock simulation only.

The analyst selects episodes from the original history. Plans expose only the
confirmation tick, symbol, visible last price and previous high to the trial
desk. The verified tape is for post-decision reconciliation in the engine.
"""

import argparse
import json
import os
import shutil
import subprocess
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import numpy as np

if __package__:
    from .dividend_liquidity import EVENT, HIT, NAMES, ROOT, require
    from .dividend_macd import evidence, macd, pairs, signed_indicators
    from .dividend_macd_tape import BAR, OPEN, candles, read_tape, tick
    from .dividend_sell_results import digest, read, score, score_guard, score_pair
else:
    from dividend_liquidity import EVENT, HIT, NAMES, ROOT, require
    from dividend_macd import evidence, macd, pairs, signed_indicators
    from dividend_macd_tape import BAR, OPEN, candles, read_tape, tick
    from dividend_sell_results import digest, read, score, score_guard, score_pair


LEVELS = [1, 10, 25, 50, 100, 200, 400, 800, 1200, 1600]
STYLES = ["even", "early", "rebound", "ceiling"]
DELAYS = [0, 1, 2, 3, 4]


def select(tape):
    """Screen the untouched world. No future candles enter decisions."""
    counts = Counter()
    kept = []
    for stock, raw in enumerate(tape):
        x, t = candles(raw[: 495 * OPEN // BAR], BAR)
        aligned = signed_indicators(x)
        for seg in pairs(x):
            i, a, r, b, at, side = seg
            if side != 1 or b + 32 >= len(t) or t[b + 32] - t[b] != 32:
                continue
            tip, seen = tick(t[b]), tick(t[at])
            high, price = int(x[b, 1]), int(x[at, 3])
            args = {"stock": stock, "at": seen, "price": price, "high": high}
            if stock == 0 and tip == 433964:
                require((seen, high) == (433974, 2876), "S1 anchor")
                historic = args
            first = evidence(x, aligned, seg)
            if first["kind"] != 4:
                continue
            counts["tops"] += 1
            check = (i, a, r, b, b + 8, side)
            if evidence(x, aligned, check)["kind"] == 4:
                continue
            counts["resolved"] += 1
            # Late prices must stand above the second high both over the
            # previous 80 and the previous 20 open ticks at T + 160.
            k = int(t[at])
            future = raw[k + 1 : k + 33, 3]
            if len(future) != 32 or min(future[-16:].mean(), future[-4:].mean()) <= high:
                continue
            require(np.all(future[-16:] > 0), "empty terminal bar in selected case")
            counts["sustained"] += 1
            unit = float(np.mean(x[i - 20 : i, 1] - x[i - 20 : i, 2]))
            delta = int(x[b + 8, 3]) - price
            if delta < -unit:
                counts["early_drop"] += 1
                continue
            shape = "flat" if delta <= unit else "rising"
            counts[shape] += 1
            # Does a frozen close suffice to remove the same MACD label?
            stop = b + 9
            flat = x[:stop].copy()
            flat[at + 1 :, :4] = price
            signs = {side: tuple(v[:stop].copy() for v in aligned[side])}
            change = macd(np.r_[0, price - x[at + 1 : stop, 3]])
            for v, add in zip(signs[side], change):
                v[at + 1 :] += add[1:]
            freeze = evidence(flat, signs, check)["kind"]
            kept.append(
                dict(
                    **args,
                    shape=shape,
                    delta=delta,
                    unit=unit,
                    tip=tip,
                    i=i,
                    a=a,
                    r=r,
                    b=b,
                    seen=at,
                    frozen=int(freeze),
                    recent_volume=int(raw[k - 7 : k + 1, 4].sum()),
                )
            )
    return sorted(kept, key=lambda e: e["at"]), counts, historic


def make_plan(folder, name, cases, **adjust):
    plan = {
        "reference": (folder / "reference").as_posix(),
        "cases": [{k: c[k] for k in ("stock", "at", "price", "high")} for c in cases],
        "grid": LEVELS,
        "delays": DELAYS,
        "styles": STYLES,
        "window": 40,
        "horizon": 320,
        "pair_hold": True,
    }
    plan.update(adjust)
    (folder / f"{name}.json").write_text(json.dumps(plan, indent=2), encoding="utf-8")


def prepare(folder):
    cases, counts, historic = select(read_tape(ROOT / "official"))
    require(
        counts
        == {"tops": 477, "resolved": 187, "sustained": 34, "early_drop": 1, "flat": 11, "rising": 22},
        str(counts),
    )
    require(len(cases) == 33, "case count")
    (folder / "cases.json").write_text(
        json.dumps({"cases": cases, "counts": counts, "historic": historic}, indent=2), encoding="utf-8"
    )
    for name, group in zip(
        ["part1", "part2", "part3", "part4"], [cases[:11], cases[11:20], cases[20:28], cases[28:]]
    ):
        make_plan(folder, name, group)
    # Earlier 12/26/9 area case, recorded separately. Extend through the peak
    # of the original move and observe how much is left after replacing stock.
    make_plan(
        folder,
        "historic",
        [historic],
        grid=[1, 100, 400, 800, 1200, 1600],
        delays=[0, 2, 4],
        horizon=1600,
    )
    extended(folder, cases, historic)


def extended(folder, cases, historic):
    # Empirical limit of the 40-tick arm is 40 x 40. Double only
    # the available time and try up to a V4 fund's whole starting lot.
    for name, part in (("long1", cases[:20]), ("long2", cases[20:])):
        make_plan(
            folder,
            name,
            part,
            grid=[200, 400, 800, 1200, 1600, 2200, 3000],
            window=80,
            styles=["even", "early"],
        )
    make_plan(
        folder,
        "long-history",
        [historic],
        grid=[800, 1600, 2200, 3000],
        delays=[0, 2, 4],
        styles=["even", "early"],
        window=80,
        horizon=1600,
    )


def reference(folder, replay, expected_trades=24_176_436):
    """Compact the already reconciled participant-level tape for exact comparisons."""
    folder.mkdir(parents=True, exist_ok=False)
    count = 0
    for name in NAMES:
        ev = np.memmap(replay / f"events-{name}.bin", dtype=EVENT, mode="r")
        makers = np.memmap(replay / f"makers-{name}.bin", dtype="<u4", mode="r")
        cursor = 0
        with (folder / f"{name}.bin").open("xb") as out:
            for start in range(0, len(ev), 1_000_000):
                block = ev[start : start + 1_000_000]
                hit = block[block["kind"] == HIT]
                end = cursor + len(hit)
                require(np.all(np.abs(hit["signed"]) < 2**31), "quantity outside i32")
                buf = np.empty((len(hit), 5), dtype="<u4")
                buf[:, 0] = hit["tick"]
                buf[:, 1] = hit["actor"]
                buf[:, 2] = makers[cursor:end]
                buf[:, 3] = hit["price"]
                buf[:, 4] = hit["signed"].astype("<i4").view("<u4")
                buf.tofile(out)
                cursor = end
        require(cursor == len(makers), "missing passive identity")
        count += cursor
    require(count == expected_trades, "unexpected trade count")


def execute(folder, names, workers, binary, completion=False):
    bound = max(1, (os.cpu_count() or 1) // 2) if os.name == "nt" else 8
    require(1 <= workers <= bound, "worker count")
    exe = folder / ("complete.exe" if completion else "dividend-sell.exe")
    if not exe.exists():
        if binary is None:
            name = "dividend-lab.exe" if os.name == "nt" else "dividend-lab"
            branch = Path("target/dividend-branch-audit/release") / name
            binary = branch if branch.is_file() else Path("target/release") / name
            require(
                binary.is_file() and b"--sell-study" in subprocess.check_output([binary, "--help"]),
                "Build the replay binary with cargo build --release --locked -p cli "
                "--bin dividend-lab --features dividend-branch-audit "
                "--target-dir target/dividend-branch-audit",
            )
        shutil.copy2(binary, exe)
    frozen = digest(exe)

    def launch(name):
        plan = folder / f"{name}.json"
        out = folder / (name + "-run")
        cmd = [
            str(exe),
            "--five-world",
            "--learners",
            "800",
            "--threads",
            "1",
            "--seed",
            "569999045",
            "--audit",
            "--fund-size",
            "30",
            "--fund-rotation",
            "0",
            "--ticks",
            "600000",
            "--sell-study",
            str(plan),
            "--out",
            str(out),
        ]
        cfg = {"binary_sha256": frozen, "plan_sha256": digest(plan), "command": cmd}
        manifest = folder / f"{name}.manifest.json"
        if (out / "verified.json").exists():
            require(read(manifest) == cfg, "inconsistent existing run")
            return name
        require(not out.exists(), f"unfinished run {out}")
        manifest.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        print("starting", name, flush=True)
        with (folder / f"{name}.log").open("w", encoding="utf-8") as log:
            subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, check=True)
        require(
            digest(out / "plan.json") == cfg["plan_sha256"] and digest(exe) == frozen,
            "settings changed during simulation",
        )
        return name

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for job in as_completed([pool.submit(launch, name) for name in names]):
            print("verified", job.result(), flush=True)


def completion_plan(folder, names, name):
    """Select only the partially covered arms, without inspecting profits."""
    requests, cases, windows = [], {}, set()
    for group in names:
        out = folder / (group + "-run")
        verified = read(out / "verified.json")
        windows.add(read(out / "plan.json")["window"])
        count = 0
        with (out / "results.jsonl").open(encoding="utf-8") as f:
            for line in f:
                count += 1
                row = json.loads(line)
                p, c = row["plan"], row["case"]
                if not p["cover"] or row["sold"] == row["bought"]:
                    continue
                require(row["sold"] > row["bought"], "overbuy")
                cases[c["at"]] = c
                requests.append((c["at"], p["style"], p["cap"], p["lag"]))
        require(count == verified["trials"], "incomplete source")
    require(len(windows) == 1, "different sale windows")
    if not requests:
        return False
    make_plan(
        folder,
        name,
        [cases[k] for k in sorted(cases)],
        grid=[],
        delays=[],
        styles=[],
        horizon=640,
        window=windows.pop(),
        pair_hold=False,
        complete=sorted(requests),
    )
    return True


PRIMARY = ["part1", "part2", "part3", "part4"]
LONG = ["long1", "long2"]
BATCHES = [
    ("settle-historic", ["historic"]),
    ("settle-long-history", ["long-history"]),
    ("settle-short", PRIMARY),
    ("settle-long", LONG),
]


def paired_sellers(folder, workers, binary):
    """Test the two unresolved episodes separately, with equal opening inventories."""
    directory = folder / "pair"
    directory.mkdir(exist_ok=True)
    cases = read(folder / "cases.json")["cases"]
    targets = {"s4": 507629, "s1": 120834}
    for name, t in targets.items():
        part = [c for c in cases if c["at"] == t]
        require(len(part) == 1 and part[0]["stock"] + 1 == int(name[1]), "holdout")
        make_plan(
            directory,
            name,
            part,
            reference=(folder / "reference").as_posix(),
            grid=[1600, 2200, 3000, 4000, 5000, 6000],
            styles=["even", "early"],
            window=80,
            horizon=640,
            two_desks=True,
        )
    execute(directory, list(targets), workers, binary)
    score_pair(directory, read_tape(ROOT / "official"), cases, targets)


def guarded_sellers(folder, workers, binary):
    """An extra quote-sensitive rule, tested on the identical single-desk events."""
    directory = folder / "guard"
    directory.mkdir(exist_ok=True)
    cases = read(folder / "cases.json")["cases"]
    groups = {"guard1": cases[:14], "guard2": cases[14:24], "guard3": cases[24:30], "guard4": cases[30:]}
    for name, part in groups.items():
        make_plan(
            directory,
            name,
            part,
            reference=(folder / "reference").as_posix(),
            grid=[1600, 2200, 3000],
            styles=["guarded"],
            window=80,
            horizon=560,
            continuous_cover=True,
        )
    execute(directory, list(groups), workers, binary)
    score_guard(directory, read_tape(ROOT / "official"), cases, groups)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", choices=["prepare", "run", "complete", "pair", "guard", "score"])
    parser.add_argument("--folder", type=Path, default=ROOT / "sell-study")
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--batch", nargs="+", help="selected plans for run or complete")
    args = parser.parse_args()
    base = args.folder
    if args.task == "prepare":
        base.mkdir(parents=True, exist_ok=False)
        prepare(base)
        reference(base / "reference", ROOT / "formation" / "replay")
    elif args.task == "run":
        groups = PRIMARY + LONG + ["historic", "long-history"]
        require(not args.batch or set(args.batch) <= set(groups), "invalid plan")
        execute(base, args.batch or groups, args.workers, args.binary)
    elif args.task == "guard":
        guarded_sellers(base, args.workers, args.binary)
    elif args.task == "pair":
        paired_sellers(base, args.workers, args.binary)
    elif args.task == "complete":
        require(not args.batch or set(args.batch) <= set(dict(BATCHES)), "invalid completion")
        names = [
            name
            for name, sources in BATCHES
            if (not args.batch or name in args.batch) and completion_plan(base, sources, name)
        ]
        execute(base, names, args.workers, args.binary, completion=True)
    else:
        score(base, PRIMARY + LONG + ["historic", "long-history"], BATCHES)


if __name__ == "__main__":
    main()
