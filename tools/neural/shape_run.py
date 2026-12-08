"""Record previous hand-coded worlds without changing their trading policies."""

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from retail_run import ROOT, windows_build_budget

if os.name == "nt":
    windows_build_budget()
os.environ["OPENBLAS_NUM_THREADS"] = "1"
import numpy as np


def record(out):
    out.mkdir(parents=True)
    cli = (
        ROOT
        / "target/release"
        / ("llm-market.exe" if os.name == "nt" else "llm-market")
    )
    lab = cli.with_name("liquidity-lab" + cli.suffix)
    cfg = ROOT / "scenarios/baseline-v18.toml"
    assert cfg.read_bytes() == cfg.with_name("baseline.toml").read_bytes()
    start = time.monotonic()
    seeds = list(range(89001, 89021))
    for seed in seeds:
        folder = out / str(seed)
        p = subprocess.run(
            [cli, "run", cfg, "--out", folder, "--seed", str(seed), "--threads", "4"],
            check=True,
            capture_output=True,
        )
        if seed == seeds[0]:
            print(p.stdout[:250], flush=True)
        if seed % 5 == 0:
            print("v18", seed, round(time.monotonic() - start, 2), flush=True)
    split = time.monotonic()
    jobs = [
        {
            "seed": s,
            "policy": "idle",
            "percent": 20,
            "ticks": 2880,
            "half_width": 0,
            "side": "Buy",
            "shock": shock,
            "candles": True,
        }
        for shock in [0, 50]
        for s in range(89001, 89033)
    ]
    p = subprocess.run(
        [lab],
        input="".join(json.dumps(j) + "\n" for j in jobs),
        capture_output=True,
        text=True,
        check=True,
    )
    data = []
    for job, line in zip(jobs, p.stdout.splitlines(), strict=True):
        d = json.loads(line)
        assert all(d[k] == v for k, v in job.items()) and d["gross"] == 0
        b = np.asarray(d["bars"])
        assert b.shape == (2880, 5) and b[:, 4].sum() == d["turnover"]
        assert (
            (b[:-1, 3] == b[1:, 0]).all()
            and b[:, 1].max() == d["high"]
            and b[:, 2].min() == d["low"]
        )
        data.append(b)
    np.savez_compressed(out / "hand.npz", data=np.array(data).reshape(2, 32, 2880, 5))
    info = {
        "v18_seeds": seeds,
        "threads": 4,
        "v18_seconds": round(split - start, 2),
        "liquidity_seconds": round(time.monotonic() - split, 2),
        "sha256": {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in [cfg, cli, lab]
        },
    }
    (out / "manifest.json").write_text(json.dumps(info, indent=2) + "\n", "utf8")
    print(info, flush=True)


if __name__ == "__main__":
    record(Path(sys.argv[1]))
