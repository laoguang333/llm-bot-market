"""Paired v3 interventions or fully inventoried entry / hold / liquidation trials."""

import gzip
import hashlib
import json
import subprocess
import sys
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from retail_run import BIN, MODELS, ROOT, build, os, windows_build_budget

PLAN = tomllib.loads((ROOT / "docs/retail-v3-plan.toml").read_text("utf8"))
NEW = ROOT / "models/retail-v3"
CHECKS = tomllib.loads((ROOT / "docs/retail-v3-checks.toml").read_text("utf8"))
DIRECTION = tomllib.loads((ROOT / "docs/retail-v3-direction.toml").read_text("utf8"))
FINAL = tomllib.loads((ROOT / "docs/retail-v3-final.toml").read_text("utf8"))


def followup(mode):
    tasks = []
    if mode == "flow":
        for sign in [1, -1]:
            for minutes in CHECKS["minutes"]:
                for band in CHECKS["bands"]:
                    for release in (80, 100):
                        tasks.append(
                            {
                                "qty": sign * CHECKS["quantity"],
                                "minutes": minutes,
                                "band": band,
                                "hold": CHECKS["hold"],
                                "release": release,
                            }
                        )
    for qty in CHECKS["flat_sizes"]:
        for flat in [False, True]:
            for peg in [False, True]:
                tasks.append(
                    {
                        "qty": qty,
                        "minutes": CHECKS["flat_minutes"],
                        "band": 0,
                        "hold": CHECKS["hold"],
                        "joint": True,
                        "peg": peg,
                        "flat": flat,
                        "release": 0,
                    }
                )
    return tasks


def grid(full):
    tasks = []
    for amount in PLAN["sizes"] if full else [300]:
        for minutes in PLAN["minutes"] if full else [10, 30]:
            for band in PLAN["bands"]:
                tasks.append(
                    {
                        "qty": amount,
                        "minutes": minutes,
                        "band": band,
                        "hold": PLAN["hold"],
                    }
                )
            # Set the same limit on both legs, and compare strict taker with resting orders.
            for peg, joint in [(True, False), (True, True), (False, True)]:
                tasks.append(
                    {
                        "qty": amount,
                        "minutes": minutes,
                        "band": 0,
                        "hold": PLAN["hold"],
                        "peg": peg,
                        "joint": joint,
                    }
                )
    return tasks


def checked(req, pre, runs):
    assert len(pre) == 30
    if req["grid"]:
        for g, r in zip(req["grid"], runs, strict=True):
            x, y = r["entry"], r["exit"]
            assert abs(g["qty"]) >= x["lots"] >= y["lots"] >= 0
            assert 0 <= x["passive"] <= x["lots"] and 0 <= y["passive"] <= y["lots"]
            assert r["residual"] == x["lots"] - y["lots"]
            assert r["market_span"] >= r["round_span"] >= max(x["span"], y["span"])
            if g["band"] == 0:
                assert x["span"] == y["span"] == 0
                if g["joint"]:
                    assert r["round_span"] == 0
            if not g["peg"]:
                assert x["passive"] == y["passive"] == 0
            if g.get("flat"):
                assert r["market_span"] == x["quiet_range"] == y["quiet_range"] == 0
            if g["path"]:
                assert len(r["bars"]) == g["minutes"] * 2 + g["hold"]
    else:
        cases = dict(runs)
        extra = (
            ["locked_" + k for k in PLAN["cases"][1:]]
            if req["mode"] in ("flow", "calibrated")
            else []
        )
        assert list(cases) == PLAN["cases"] + extra
        for c, b in runs:
            assert len(b) == 70
            if c in ("up", "down"):
                assert b[:9] == cases["idle"][:9]
            if c.startswith("locked_"):
                assert [r["trace"]["rate"] for r in b] == [
                    r["trace"]["rate"] for r in cases["idle"]
                ]
                if c in ("locked_up", "locked_down"):
                    assert b[:10] == cases[c[7:]][:10]
            assert all(bar["whale"] == 0 for bar in b[0 if c == "idle" else 10 :])
            for r in b:
                t = r["trace"]
                assert r["v"] == abs(r["whale"]) + sum(r["open"]) + sum(r["close"])
                assert all(
                    t["fresh"][j] + t["add"][j] + t["reversal"][j] == r["open"][j]
                    for j in (0, 1)
                )


def simulate(code, requests):
    proc = subprocess.run(
        [BIN, MODELS, code, NEW],
        text=True,
        check=False,
        capture_output=True,
        input="".join(json.dumps(x) + "\n" for x in requests),
    )
    if proc.returncode:
        raise RuntimeError(proc.stderr)
    lines = proc.stdout.splitlines()
    for line, j in zip(lines, requests, strict=True):
        req, pre, runs = json.loads(line)
        assert req["seed"] == j["seed"] and req["mode"] == j["mode"]
        assert len(req["grid"]) == len(j.get("grid", []))
        for a, b in zip(j.get("grid", []), req["grid"], strict=True):
            assert all(b[k] == v for k, v in a.items())
        checked(req, pre, runs)
    return lines


def hashes(direction=False):
    files = [
        p for folder in (MODELS, NEW) for p in sorted(folder.iterdir()) if p.is_file()
    ]
    if direction:
        files.append(NEW.with_name("retail-v3-reliability.json"))
    return {
        p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in files
    }


def study(dest, stage):
    workers = min(5, build())
    dest.mkdir(parents=True, exist_ok=False)
    start = time.perf_counter()
    if stage in ("final", "paired"):
        a, b = FINAL["seeds"]
    elif stage == "direction":
        a, b = DIRECTION["interventions"]
    elif stage == "checks":
        a, b = CHECKS["seeds"]
    else:
        a, b = PLAN[stage]
    jobs = []
    for seed in range(a, b + 1):
        if stage == "paired":
            # Repeat after inspecting the final table. Same seeds and deadlines.
            subset = [
                g
                for g in followup("flow")
                if abs(g["qty"]) == 300 and g["minutes"] == 30
            ]
            for mode in ("flow", "calibrated"):
                jobs.append({"mode": mode, "seed": seed, "grid": subset})
        elif stage == "final":
            jobs.append({"mode": FINAL["mode"], "seed": seed, "grid": grid(True)})
        elif stage == "direction":
            jobs.extend({"mode": m, "seed": seed} for m in DIRECTION["modes"])
        elif stage == "checks":
            for mode in ["flow", "fixed"]:
                jobs.append({"mode": mode, "seed": seed, "grid": followup(mode)})
        elif stage == "replication":
            for mode in ["flow", "fixed", "adaptive"]:
                jobs.append({"mode": mode, "seed": seed, "grid": grid(mode == "flow")})
        else:
            jobs.extend({"mode": m, "seed": seed} for m in PLAN["modes"])

    def run(code):
        with gzip.open(
            dest / (code + ".jsonl.gz"), "wt", encoding="utf8", compresslevel=2
        ) as stream:
            for k in range(0, len(jobs), 6):
                for line in simulate(code, jobs[k : k + 6]):
                    stream.write(line + "\n")
        print(code, len(jobs), round(time.perf_counter() - start, 2), flush=True)

    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(run, PLAN["products"]))
    meta = {
        "plan": PLAN,
        "stage": stage,
        "workers": workers,
        "seconds": round(time.perf_counter() - start, 2),
        "jobs": len(jobs) * len(PLAN["products"]),
        "paths": sum(
            len(j["grid"])
            if "grid" in j
            else (9 if j["mode"] in ("flow", "calibrated") else 5)
            for j in jobs
        )
        * len(PLAN["products"]),
        "models": hashes(),
    }
    if stage == "checks":
        meta["checks"] = CHECKS
    if stage == "direction":
        meta.update(direction=DIRECTION, models=hashes(True))
    if stage in ("final", "paired"):
        meta.update(final=FINAL, models=hashes(True))
    if stage == "paired":
        meta["checks"] = CHECKS
    (dest / "run.json").write_text(json.dumps(meta, indent=2) + "\n", "utf8")
    print(meta["paths"], meta["seconds"])


def read(folder):
    for code in PLAN["products"]:
        with gzip.open(folder / (code + ".jsonl.gz"), "rt", encoding="utf8") as stream:
            for line in stream:
                job, pre, paths = json.loads(line)
                yield code, job, pre, paths


if __name__ == "__main__":
    if os.name == "nt":
        windows_build_budget()
    study(Path(sys.argv[1]), sys.argv[2])
