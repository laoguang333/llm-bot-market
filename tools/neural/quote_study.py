"""Compare quote lotteries in paired two-line futures markets."""

import argparse
import gzip
import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from lines_study import BIN, CODES, OUT, ROOT, check, windows_build_budget

ARMS = {
    "base25": ("baseline", 25, 1),
    "base45": ("baseline", 45, 1),
    "levels25": ("levels", 25, 1),
    "mix25": ("market_mix", 25, 1),
    "redraw25": ("redraw", 25, 1),
    "personal25": ("personal", 25, 1),
    "personal45": ("personal", 45, 1),
    "cross25": ("cross", 25, 1),
    "phase2base": ("baseline", 25, 2),
    "phase6base": ("baseline", 25, 6),
    "phase2redraw": ("redraw", 25, 2),
    "phase6redraw": ("redraw", 25, 6),
    "phase6personal": ("personal", 25, 6),
    "liqdraw": ("liquidity_draw", 25, 1),
    "liqgroup": ("liquidity_groups", 25, 1),
    "liqcommon": ("liquidity_common", 25, 1),
    "liqchart": ("chart", 25, 1),
    "phase2chart": ("chart", 25, 2),
    "phase2group": ("liquidity_groups", 25, 2),
    "chartlevels": ("chart_levels", 25, 1),
    "chartmarket": ("chart_market", 25, 1),
    "protected": ("chart_protected", 25, 1),
    "personal_neutral": ("personal", 25, 1),
    "protected_neutral": ("chart_protected", 25, 1),
}
STAGES = {"screen": range(94601, 94605), "confirm": range(95101, 95109)}


def run(folder, code, name, seeds):
    style, market_pct, phases = ARMS[name]
    scale = json.loads((OUT / "scale.json").read_text("utf8"))[code]
    command = [
        BIN,
        ROOT / "models/retail-v5",
        code,
        ROOT / "models/retail-v3",
        "two-lines",
        ROOT / "models/retail-lines",
    ]
    jobs = [
        {
            "seed": seed,
            "population": scale["population"],
            "minutes": 480,
            "fixed": True,
            "mixed": False,
            "line_prefix": 1 + k % 4,
            "market_pct": market_pct,
            "life_seconds": 16,
            "line_quotes": style,
            "line_phases": phases,
            "acceptance": {"line_waves": scale["doses"][0]},
        }
        for k, seed in enumerate(seeds)
    ]
    if name in {"personal_neutral", "protected_neutral"}:
        for job in jobs:
            job["neutral_line_direction"] = True
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as engine:
        for spec in jobs:
            engine.stdin.write(json.dumps(spec) + "\n")
            engine.stdin.flush()
            line = engine.stdout.readline()
            if not line:
                raise RuntimeError(
                    f"{code} {name} {spec['seed']}: engine exited {engine.wait()}"
                )
            world = json.loads(line)
            check(world)
            for path in world["paths"]:
                o = path["orders"]
                assert (
                    sum(o["distances"])
                    == o["limit"]
                    == o["limit_crossed"] + o["posted"]
                )
                assert 0 <= o["market_filled"] <= o["market"]
                mid = path["mid_close_twice"]
                assert len(mid) == len(path["bars"])
                assert all(
                    (m is None or (m > 0 and b[5] > 0))
                    and (b[5] != 30 or m is not None)
                    for m, b in zip(mid, path["bars"], strict=True)
                )
            with gzip.open(
                folder / f"{code}-{name}-{spec['seed']}.json.gz",
                "wt",
                encoding="utf8",
                compresslevel=1,
            ) as f:
                f.write(line)
        engine.stdin.close()
        if engine.wait():
            raise RuntimeError(f"{code} {name} failed")
    print(code, name, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("stage", choices=STAGES)
    parser.add_argument(
        "arms",
        nargs="*",
        metavar="ARM",
        help="quote configurations; default: protected",
    )
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    args.arms = args.arms or ["protected"]
    for name in args.arms:
        if name not in ARMS:
            parser.error(
                f"unknown quote configuration {name!r}; choose from {', '.join(ARMS)}"
            )
    args.folder.mkdir(parents=True, exist_ok=True)
    budget = windows_build_budget() if os.name == "nt" else os.cpu_count() or 1
    codes = ["v"] if args.stage == "screen" else CODES
    with ThreadPoolExecutor(min(args.workers, budget)) as pool:
        jobs = [
            pool.submit(run, args.folder, c, n, STAGES[args.stage])
            for c in codes
            for n in args.arms
        ]
        for job in jobs:
            job.result()
