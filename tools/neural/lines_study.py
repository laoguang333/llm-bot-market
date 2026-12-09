"""Run matched autonomous / one / two / three-wave branches of the two-line market."""

import argparse
import gzip
import itertools
import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from acceptance_run import BIN, CODES, OUT, ROOT
from retail_run import windows_build_budget

SEEDS = range(94301, 94309)
CONFIRM = range(94601, 94605)


def check(world):
    paths = world["paths"]
    q = world["job"]["acceptance"]["line_waves"]
    for n, path in enumerate(paths):
        bars = path["bars"]
        assert path["rounds"] == n and len(bars) == (120 + 50 * n if n else 480)
        assert all(
            0 < b[2] <= min(b[0], b[3]) <= max(b[0], b[3]) <= b[1] and 0 <= b[9] <= b[4]
            for b in bars
        )
        assert all(b[0] == a[3] for a, b in itertools.pairwise(bars))
        assert all(
            b[9] == 0
            for t, b in enumerate(bars)
            if t < 60 or t >= 60 + 50 * n or (t - 60) % 50 >= 30
        )
        if n:
            at = 60 + 50 * (n - 1)
            assert bars[:at] == paths[n - 1]["bars"][:at]
            assert sum(b[9] for b in bars[at : at + 30]) <= q
    assert [r["rule"] for r in world["rules"]] == ["cross", "grid", "martingale"]


def run(folder, code, mode, seeds):
    scale = json.loads((OUT / "scale.json").read_text("utf8"))[code]
    legacy = mode == "macd"
    model = "retail-v6" if legacy else "retail-lines"
    command = [
        BIN,
        ROOT / "models/retail-v5",
        code,
        ROOT / "models/retail-v3",
        "macd" if legacy else "two-lines",
        ROOT / "models" / model,
    ]
    with subprocess.Popen(
        command, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as engine:
        for seed in seeds:
            spec = {
                "seed": seed,
                "population": scale["population"],
                "minutes": 480,
                "mixed": legacy,
                "fixed": True,
                "market_pct": 25,
                "life_seconds": 16,
                "acceptance": {"line_waves": scale["doses"][0]},
            }
            if legacy:
                spec["allocation"] = "diverse"
            if "budget" in mode:
                spec["execution"] = "line_budget"
            if "mirror" in mode:
                spec["mirror_line_prefix"] = True
            if mode == "neutral":
                spec["neutral_line_direction"] = True
            if mode == "trade-quote":
                spec["quote_at_live_trade"] = True
            if seed in CONFIRM:
                spec["line_prefix"] = seed - CONFIRM.start + 1
            engine.stdin.write(json.dumps(spec) + "\n")
            engine.stdin.flush()
            line = engine.stdout.readline()
            if not line:
                raise RuntimeError(
                    f"{code} {mode} {seed}: engine exited {engine.wait()}"
                )
            check(json.loads(line))
            with gzip.open(
                folder / f"{mode}-{code}-{seed}.json.gz",
                "wt",
                encoding="utf8",
                compresslevel=1,
            ) as f:
                f.write(line)
        engine.stdin.close()
        if engine.wait():
            raise RuntimeError(f"{code} {mode} failed")
    print(code, mode, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    args.folder.mkdir(parents=True, exist_ok=True)
    budget = windows_build_budget() if os.name == "nt" else os.cpu_count() or 1
    # The PVC v6 control also uses fixed opportunities, at the same population and doses.
    jobs = [(c, m, (*SEEDS, *CONFIRM)) for c in CODES for m in ("two-lines", "budget")]
    jobs += [
        ("v", "macd", SEEDS),
        ("v", "mirror", CONFIRM),
        ("v", "budget-mirror", CONFIRM),
        ("v", "neutral", CONFIRM),
        ("v", "trade-quote", CONFIRM),
    ]
    with ThreadPoolExecutor(min(len(jobs), budget, 6)) as pool:
        results = [
            pool.submit(run, args.folder, code, mode, seeds)
            for code, mode, seeds in jobs
        ]
        for result in results:
            result.result()
