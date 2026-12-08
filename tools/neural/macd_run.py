"""Run v5 without any scripted retail or external liquidity provider."""

import gzip
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import mean, median

from retail_run import BIN, PLAN, ROOT, build

MODELS = ROOT / "models/retail-v5"
OUT = ROOT / "docs/retail-v5"
CODES = PLAN["products"]
SIZES = [4000, 10000, 20000, 50000, 100000]


def job(seed, **opts):
    return {
        "seed": seed,
        "population": 4000,
        "minutes": 480,
        "mixed": False,
        "market_pct": 25,
        "life_seconds": 16,
        "gain": 0.25,
    } | opts


def run(code, jobs, *, panel=None):
    args = [BIN, MODELS, code, ROOT / "models/retail-v3", "macd"]
    if panel is not None:
        args.append(panel)
    result = subprocess.run(
        args,
        input="".join(json.dumps(j) + "\n" for j in jobs),
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stderr)
    if result.stderr:
        print(result.stderr.strip(), flush=True)
    ds = [json.loads(s) for s in result.stdout.splitlines()]
    assert len(ds) == len(jobs)
    for d in ds:
        st = d["summary"]
        assert st["limit"] == st["posted"] + st["limit_crossed"]
        assert st["market"] >= st["market_filled"]
        if not d["job"]["benchmark"]:
            b = d["bars"]
            assert len(b) == d["job"]["minutes"] and sum(t[4] for t in b) == d["volume"]
            assert sum(t[8] for t in b) == d["opportunities"]
            assert sum(t[9] for t in b) == d["whale_position"]
            assert all(
                t[2] > 0 and t[1] >= max(t[0], t[3]) and t[2] <= min(t[0], t[3])
                for t in b
            )
    return ds


def calibrate(code):
    # Match the old budget on development seeds. No fitting to test-world shapes.
    lo, hi = -0.5, 0.9
    trials = []
    for _ in range(8):
        shift = round((lo + hi) / 2, 5)
        paths = run(code, [job(seed, shift=shift) for seed in range(90202, 90205)])
        rate = mean(p["opportunities"] / 480 for p in paths)
        trials.append([shift, rate])
        if rate < 180:
            lo = shift
        else:
            hi = shift
    shift, rate = min(trials, key=lambda t: abs(t[1] - 180))
    print(code, shift, round(rate, 2), flush=True)
    return {"shift": shift, "trials": trials}


def save(name, data):
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / name).write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf8"
    )


def trials(code, folder, shift):
    jobs = []
    for seed in range(90301, 90317):
        for opts in [
            {"shift": shift},
            {"shift": shift, "mixed": True},
            {"shift": shift, "mixed": True, "whale": 300},
            {"shift": shift, "mixed": True, "whale": -300},
        ]:
            jobs.append(job(seed, **opts))
    for seed in range(90301, 90305):
        for n in SIZES:
            jobs.append(job(seed, population=n, fixed=True))
    for seed in range(90301, 90305):
        jobs.append(job(seed, shift=shift, gain=1.0))
        for pct in [15, 35]:
            jobs.append(job(seed, fixed=True, market_pct=pct))
    ds = run(code, jobs)
    with gzip.open(folder / f"{code}.json.gz", "wt", encoding="utf8") as f:
        json.dump(ds, f, separators=(",", ":"))
    print(code, len(jobs), flush=True)


def bench():
    out = {}
    for n in SIZES:
        rows = run(
            "v",
            [
                job(
                    seed,
                    population=n,
                    minutes=82800 if n == 4000 else 1035,
                    benchmark=True,
                    fixed=True,
                )
                for seed in range(90401, 90404)
            ],
        )
        out[n] = rows
        print(n, median(x["seconds"] for x in rows), flush=True)
    save("bench.json", out)


if __name__ == "__main__":
    budget = build()
    mode = sys.argv[1]
    if mode == "bench":
        bench()
    elif mode == "calibrate":
        with ThreadPoolExecutor(min(5, budget)) as pool:
            save(
                "calibration.json",
                dict(zip(CODES, pool.map(calibrate, CODES), strict=True)),
            )
    elif mode == "run":
        folder = Path(sys.argv[2])
        folder.mkdir(parents=True)
        config = json.loads((OUT / "calibration.json").read_text("utf8"))
        with ThreadPoolExecutor(min(5, budget)) as pool:
            list(pool.map(lambda c: trials(c, folder, config[c]["shift"]), CODES))
    else:
        raise SystemExit("calibrate | run FOLDER | bench")
