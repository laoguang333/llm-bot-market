"""Matched V4 comparisons for co-movement. No trial buyer in these worlds."""

import argparse
import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from script.dividend.experiment.buy.runs import WORK, folder
from script.dividend.experiment.buy.strict import EXTRA
from script.dividend.analysis.liquidity import require
from script.dividend.analysis.macd_tape import read_match
from script.dividend.experiment.sell.results import digest, read

CHECK_SEEDS = EXTRA[:3]
SWITCHES = {
    "hold": ["--fund-probe", "hold"],
    "no-pairs": ["--no-pairs", "--fund-intent"],
}


def match(seed, mode):
    base = folder(seed)
    parent = read(base / "source.manifest.json")
    ref = read(base / "source-summary.json")
    binary = WORK / "baseline.exe"
    require(digest(binary) == parent["binary"], "different V4 engine")
    dest = base / ("background-" + mode)
    args = parent["command"]
    i = args.index("--out")
    require(
        args[0] == str(binary)
        and args[i + 2 :] == ["--liquidity-audit", "--fund-intent"],
        "different V4 reference command",
    )
    command = [*args[: i + 1], str(dest), *SWITCHES[mode]]
    spec = {"seed": seed, "binary": parent["binary"], "command": command}
    manifest = dest.with_suffix(".manifest.json")
    summary = dest / "summary.json"
    if not dest.exists():
        manifest.write_text(json.dumps(spec, indent=2), encoding="utf8")
        print("start", seed, mode, flush=True)
        with dest.with_suffix(".log").open("wb") as f:
            subprocess.run(command, stdout=f, stderr=subprocess.STDOUT, check=True)
    require(read(manifest) == spec and summary.is_file(), "different or incomplete run")
    info = read(summary)
    for name in (
        "seed",
        "ticks",
        "accounts",
        "threads",
        "settings",
        "audits",
        "audited_account_ticks",
    ):
        require(info[name] == ref[name], f"changed {name}")
    pop = dict(ref["population"])
    if mode == "no-pairs":
        pop["pair_aware"] = False
    require(
        info["population"] == pop and info["args"] == command[1:],
        "different population or arguments",
    )
    require(
        info.get("fund_probe") == ("hold" if mode == "hold" else None),
        "wrong fund state",
    )
    require(
        info["audits"] > 0
        and info["audited_account_ticks"] == info["ticks"] * info["accounts"],
        "audit",
    )
    rules = read(dest / "regimes.json")
    require(bool(rules["pairs"]) == (mode == "hold"), "wrong pair rules")
    x = read_match(dest, seed)
    if mode == "hold":
        require(
            not x[:, :, 5:].any()
            and all(a["cash_change"] == 0 for a in info["funds"]["accounts"]),
            "inactive funds traded",
        )
    np.save(dest / "tape.npy", x)
    outputs = [
        "tape.npy",
        "summary.json",
        "regimes.json",
        "rights.json",
        "fund_days.json",
        "sessions.json",
        "bars.json",
    ]
    files = {n: digest(dest / n) for n in outputs}
    require(digest(binary) == parent["binary"], "changed binary")
    (dest / "background-verified.json").write_text(
        json.dumps(files, indent=2), encoding="utf8"
    )
    print("verified", seed, mode, info["trades"], flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--seeds", nargs="+", type=int, default=CHECK_SEEDS, choices=CHECK_SEEDS
    )
    p.add_argument("--modes", nargs="+", default=list(SWITCHES), choices=SWITCHES)
    p.add_argument("--workers", type=int, default=1)
    a = p.parse_args()
    tasks = [(s, m) for s in a.seeds for m in a.modes]
    limit = max(1, (os.cpu_count() or 1) // 2) if os.name == "nt" else len(tasks)
    require(
        len(tasks) == len(set(tasks)) and 0 < a.workers <= limit,
        "duplicate task or CPU limit",
    )
    with ThreadPoolExecutor(max_workers=a.workers) as pool:
        jobs = [pool.submit(match, *t) for t in tasks]
        for job in jobs:
            job.result()


if __name__ == "__main__":
    main()
