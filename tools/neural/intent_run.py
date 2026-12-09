"""Run price and position intention ablations in matched futures books."""

import argparse
import gzip
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from distribution_run import BIN, CODES, OUT, PANEL, ROOT, build, job

SEEDS = range(92801, 92813)
MODES = ("original", "price", "target", "both")
FOLLOW_MODES = ("original", "target", "mixed", "mixed_target")
FOLLOW_SEEDS = range(92901, 92913)
CONFIRM_SEEDS = range(93101, 93109)
DEST = ROOT / "docs/retail-intent"


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--follow", dest="stage", action="store_const", const="follow")
    group.add_argument("--confirm", dest="stage", action="store_const", const="confirm")
    parser.set_defaults(stage="primary")
    return parser.parse_args()


def seeds_for(stage):
    return {"primary": SEEDS, "follow": FOLLOW_SEEDS, "confirm": CONFIRM_SEEDS}[stage]


def validate(d):
    plan = d["job"]["acceptance"]
    q = next(iter(plan.values()))
    assert [a["mode"] for a in d["arms"]] == list(
        FOLLOW_MODES if "intent_mixture" in plan else MODES
    )
    for a in d["arms"]:
        paths = a["paths"]
        assert len(paths) == 4 and a["grid"]["rule"] == "grid"
        for n, case in enumerate(paths):
            b = case["bars"]
            assert case["rounds"] == n and len(case["support"]) == n
            assert len(b) == (120 + 50 * n if n else 480)
            assert all(b[i][0] == b[i - 1][3] for i in range(1, len(b)))
            assert all(
                x[2] > 0
                and x[2] <= min(x[0], x[3]) <= max(x[0], x[3]) <= x[1]
                and 0 <= x[9] <= x[4]
                for x in b
            )
            assert all(
                x[9] == 0
                for t, x in enumerate(b)
                if t < 60 or t >= 60 + 50 * n or (t - 60) % 50 >= 30
            )
            assert all(0 <= s[1] <= s[0] and s[2] >= 0 for s in case["support"])
            assert len(case["decisions"]) == len(b)
            assert all(
                0 <= met <= active and sold >= 0 and bought >= 0
                for active, met, sold, bought in case["decisions"]
            )
            assert all(
                s[1] + s[2] == s[3] + s[4] and min(s) >= 0 for s in case["support"]
            )
            if n:
                start = 60 + 50 * (n - 1)
                assert paths[n - 1]["bars"][:start] == b[:start]
                assert paths[n - 1]["support"] == case["support"][: n - 1]
                assert sum(x[9] for x in b[start : start + 30]) <= q


def product(code, folder, stage):
    scale = json.loads((OUT / "scale.json").read_text("utf8"))[code]
    shift = json.loads((ROOT / "docs/retail-v5/calibration.json").read_text("utf8"))[
        code
    ]["shift"]
    args = [
        BIN,
        ROOT / "models/retail-v5",
        code,
        ROOT / "models/retail-v3",
        "macd",
        PANEL,
    ]
    with subprocess.Popen(
        args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as engine:
        for seed in seeds_for(stage):
            spec = job(
                seed,
                population=scale["population"],
                mixed=True,
                allocation="diverse",
                shift=shift,
                acceptance={
                    ("intent_study" if stage == "primary" else "intent_mixture"): scale[
                        "doses"
                    ][0]
                },
            )
            engine.stdin.write(json.dumps(spec) + "\n")
            engine.stdin.flush()
            line = engine.stdout.readline()
            if not line:
                raise RuntimeError(f"{code} {seed} engine status {engine.wait()}")
            d = json.loads(line)
            validate(d)
            with gzip.open(
                folder / f"{code}-{seed}.json.gz",
                "wt",
                encoding="utf8",
                compresslevel=1,
            ) as f:
                f.write(line)
        engine.stdin.close()
        if engine.wait():
            raise RuntimeError(code)
    print(code, flush=True)


if __name__ == "__main__":
    args = arguments()
    budget = build()
    args.folder.mkdir(parents=True)
    with ThreadPoolExecutor(min(5, budget)) as pool:
        list(pool.map(lambda code: product(code, args.folder, args.stage), CODES))
