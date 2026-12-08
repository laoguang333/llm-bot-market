"""v4 paired experiments. Run from any directory with a new output path."""

import gzip
import hashlib
import json
import subprocess
import sys
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from retail_run import BIN, MODELS, ROOT, build

PLAN = tomllib.loads((ROOT / "docs/retail-v4-plan.toml").read_text("utf8"))
ACT = ROOT / "models/retail-v3"


def verify(d, seed):
    assert d["seed"] == seed
    assert [m["regime"] for m in d["modes"]] == PLAN["modes"]
    for m in d["modes"]:
        a = dict(m["market"])
        assert list(a) == ["idle", "up", "rise", "fall"]
        for case, bars in a.items():
            assert len(bars) == (480 if case == "idle" else 70)
            last = m["start"]
            for t, b in enumerate(bars):
                o, h, l, c, v, sb, ss, ob, os, cb, cs, q, rate, forced = b
                assert o == last and 0 < l <= min(o, c) <= max(o, c) <= h
                assert v == ob + os + cb + cs + abs(q) and cb >= sb and cs >= ss
                assert 30 <= rate <= 720 and forced <= cb + cs
                if t >= 10 or case == "idle":
                    assert q == 0
                last = c
        assert a["up"][:9] == a["idle"][:9]
        regime = m["regime"]
        scenarios = (
            [0, 1 if seed % 2 else -1]
            if regime in ("mixed", "base")
            else ([0] if regime in ("hard", "joint", "slow", "local") else [])
        )
        assert [k for k, _ in m["trials"]] == scenarios
        for shock, rows in m["trials"]:
            assert [r["rule"] for r in rows] == PLAN["rules"]
            for r in rows:
                assert 0 <= r["far_passive"] <= r["passive"] <= r["volume"]
                assert abs(r["whale_end"]) <= abs(r["whale_entry"]) <= abs(shock) * 300
                assert abs(r["residual"]) <= r["peak_lots"] <= 15
                assert (
                    r["volume"] >= r["peak_lots"]
                    and (r["volume"] - r["residual"]) % 2 == 0
                )
                assert r["drawdown2"] >= max(0, r["volume"] - 2 * r["gross"])
                if "path" in r:
                    peak = dd = vol = pos = 0
                    assert len(r["path"]) == 480
                    for close, new, gross, total in r["path"]:
                        assert close > 0 and abs(new - pos) <= total - vol
                        peak = max(peak, 2 * gross - total)
                        dd = max(dd, peak - 2 * gross + total)
                        vol, pos = total, new
                    assert (pos, vol, gross, dd) == (
                        r["residual"],
                        r["volume"],
                        r["gross"],
                        r["drawdown2"],
                    )


def execute(out, code, seed, kind):
    p = subprocess.run(
        [BIN, MODELS, code, ACT, kind],
        input=str(seed) + "\n",
        check=False,
        capture_output=True,
        text=True,
    )
    if p.returncode:
        raise RuntimeError((code, seed, p.stderr))
    data = json.loads(p.stdout)
    if kind == "experiment":
        verify(data, seed)
    else:
        assert data["seed"] == seed
    with gzip.open(
        out / f"{code}-{seed}.json.gz", "xt", encoding="utf8", compresslevel=2
    ) as f:
        f.write(p.stdout)


def main(out, phase):
    assert phase in ("pilot", "main", "bench", "diagnose")
    budget = build()
    out.mkdir(parents=True)
    bench = phase == "bench"
    codes = ["v"] if bench else PLAN["products"]
    seeds = (
        PLAN["performance"]
        if bench
        else PLAN["development"]
        if phase == "pilot"
        else list(range(PLAN["first"], PLAN["first"] + PLAN["seeds"]))
    )
    if phase == "diagnose":
        seeds = list(range(87001, 87025))
    todo = [(code, s) for s in seeds for code in codes]
    workers = 1 if bench else min(8, budget)
    files = [
        BIN,
        ROOT / "docs/retail-v4-plan.toml",
        ACT.with_name("retail-v3-reliability.json"),
    ]
    for code in codes:
        files.extend(
            [
                ACT / f"{code}.json",
                MODELS / f"{code}.json",
                MODELS / f"{code}.bin",
                MODELS / f"{code}.loss.bin",
            ]
        )
    hashes = {
        str(p.relative_to(ROOT).as_posix()): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in files
    }
    start = time.monotonic()
    with ThreadPoolExecutor(workers) as pool:
        jobs = [
            pool.submit(
                execute,
                out,
                c,
                s,
                phase if phase in ("bench", "diagnose") else "experiment",
            )
            for c, s in todo
        ]
        for i, job in enumerate(jobs, 1):
            job.result()
            if i % 10 == 0 or i == len(todo):
                print(i, len(todo), round(time.monotonic() - start, 2), flush=True)
    info = {
        "phase": phase,
        "seeds": seeds,
        "codes": codes,
        "workers": workers,
        "seconds": round(time.monotonic() - start, 2),
        "hashes": hashes,
    }
    (out / "manifest.json").write_text(json.dumps(info, indent=2) + "\n", "utf8")


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2])
