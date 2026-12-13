"""Five paired stops, two order sizes and an idle book per neural market."""

import argparse
import gzip
import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from acceptance_run import BIN, CODES, OUT, PANEL, ROOT, job
from retail_run import windows_build_budget

ARMS = {
    "lines": {},
    "risk": {"compare_trim": True},
    "lines_trim": {"trim": True},
    "lines_live": {"live_pct": 65},
    "lines_stall": {"live_pct": 65, "harvest_pct": 25},
    "blend": {"live_pct": 30, "harvest_pct": 25},
    "lines_exit": {"harvest_pct": 25},
    "budget": {"execution": "line_budget"},
    "budget_live": {"execution": "line_budget", "live_pct": 65},
    "budget_stall": {"execution": "line_budget", "live_pct": 65, "harvest_pct": 25},
    "slow": {"responsive_pct": 80},
    "gentle": {"live_pct": 65, "responsive_pct": 40},
    "responsive": {"live_pct": 65, "responsive_pct": 80},
    "budget_slow": {"execution": "line_budget", "responsive_pct": 80},
    "value": {"value_pct": 25},
    "value_live": {"live_pct": 65, "value_pct": 25},
    "value_light": {"live_pct": 65, "value_pct": 12},
    "v6": {},
    "v6_trim": {"trim": True},
    "v6_half": {"execution": "mixed_target"},
    "v6_exit": {"harvest_pct": 25},
    "v6_half_exit": {"execution": "mixed_target", "harvest_pct": 25},
}
STAGES = {
    "screen": (["v"], range(95201, 95205)),
    "confirm": (CODES, range(95301, 95309)),
    "pilot": (["p", "pp", "v"], range(95301, 95303)),
    "follow": (CODES, range(95401, 95409)),
}


def spec(code, arm, seed, prefix):
    scale = json.loads((OUT / "scale.json").read_text("utf8"))[code]
    doses = scale["doses"]
    opts = ARMS[arm].copy()
    mode = opts.pop("execution", "original")
    params = job(
        seed,
        population=scale["population"],
        execution=mode,
        acceptance={"resilience": {"doses": doses, **opts}},
    )
    if arm.startswith("v6"):
        cfg = ROOT / "docs/retail-v5/calibration.json"
        params.update(
            mixed=True,
            allocation="diverse",
            shift=json.loads(cfg.read_text("utf8"))[code]["shift"],
        )
    else:
        params.update(fixed=True, line_prefix=prefix, line_quotes="chart_protected")
    return params


def check(world):
    doses = world["job"]["acceptance"]["resilience"]["doses"]
    idle, *cases = world["cases"]
    assert len(cases) == len(set(doses)) * 5
    assert [s["rule"] for s in world["rules"]] == ["cross", "grid", "martingale"]
    for k, path in enumerate([idle, *cases]):
        bars, exits = path["bars"], path["exits"]
        n = path["rounds"]
        assert n == (1 + (k - 1) % 5 if k else 0)
        assert path["dose"] == (doses[(k - 1) // 5] if k else 0)
        assert len(bars) == len(exits) == 480 and len(path["episode"]) == 420
        assert path["held"] == sum(b[9] for b in bars)
        if n and world["job"]["acceptance"]["resilience"].get("compare_trim"):
            assert len(path["trimmed"]) == 20
        for t, (b, e) in enumerate(zip(bars, exits, strict=True)):
            assert 0 < b[2] <= min(b[0], b[3]) <= max(b[0], b[3]) <= b[1]
            assert t == 0 or b[0] == bars[t - 1][3]
            assert b[9] >= 0 and b[4] == sum(b[9:12]) + sum(e[:2])
            assert b[12] == e[2] + e[3]
            assert e[2] + e[4] <= e[0] and e[3] + e[5] <= e[1]
            if not 60 <= t < 60 + n * 50 or (t - 60) % 50 >= 30:
                assert b[9] == 0
        if n:
            start = 60 + (n - 1) * 50
            stop = idle if n == 1 else cases[k - 2]
            assert bars[:start] == stop["bars"][:start]
            assert exits[:start] == stop["exits"][:start]
            assert path["episode"][: start - 60] == stop["episode"][: start - 60]
            if "mid_close_twice" in path:
                assert (
                    path["mid_close_twice"][:start] == stop["mid_close_twice"][:start]
                )
            assert sum(b[9] for b in bars[start : start + 30]) <= path["dose"]


def run(folder, code, legacy, specs, binary):
    command = [
        binary,
        ROOT / "models/retail-v5",
        code,
        ROOT / "models/retail-v3",
        "macd" if legacy else "two-lines",
        PANEL if legacy else ROOT / "models/retail-lines",
    ]
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as engine:
        for arm, params in specs:
            seed = params["seed"]
            engine.stdin.write(json.dumps(params) + "\n")
            engine.stdin.flush()
            line = engine.stdout.readline()
            if not line:
                raise RuntimeError(f"{code} {arm} {seed} engine exited {engine.wait()}")
            world = json.loads(line)
            check(world)
            path = folder / f"{code}-{arm}-{seed}.json.gz"
            with gzip.open(path, "wt", encoding="utf8", compresslevel=1) as f:
                f.write(line)
            print(code, arm, seed, flush=True)
        engine.stdin.close()
        if engine.wait():
            raise RuntimeError(f"{code} engine failed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("stage", choices=STAGES)
    parser.add_argument("arms", nargs="+", choices=ARMS)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--binary", type=Path, default=BIN)
    args = parser.parse_args()
    args.folder.mkdir(parents=True, exist_ok=True)
    budget = windows_build_budget() if os.name == "nt" else os.cpu_count() or 1
    codes, seeds = STAGES[args.stage]
    with ThreadPoolExecutor(min(budget, args.workers)) as pool:
        futures = []
        for code in codes:
            for arm in args.arms:
                specs = [
                    (arm, spec(code, arm, seed, 1 + k % 4))
                    for k, seed in enumerate(seeds)
                ]
                split = 2 if len(args.arms) == 1 and not arm.startswith("v6") else 1
                for offset in range(split):
                    futures.append(
                        pool.submit(
                            run,
                            args.folder,
                            code,
                            arm.startswith("v6"),
                            specs[offset::split],
                            args.binary,
                        )
                    )
        for future in futures:
            future.result()


if __name__ == "__main__":
    main()
