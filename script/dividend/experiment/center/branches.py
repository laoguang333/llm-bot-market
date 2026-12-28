"""Paired 40-tick V4 order restrictions after the first and second strokes."""

import argparse
import mmap
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from script.dividend.experiment.center.study import BAR, DEST, SESSION, WORK, picks, triples
from script.dividend.experiment.formation_branches import check_book, check_prefix, extract
from script.dividend.analysis.liquidity import ROOT, require, sha
from script.dividend.analysis.macd_tape import DAY, NAMES, read_tape, tick
from script.dividend.experiment.sell.results import save_csv


def branch(row, rule, launch):
    exe = ROOT / "formation/branch.exe"
    folder = WORK / f"{row['stock']}-{tick(row['u'])}-{rule}"
    first = tick(row["u"]) + 1
    end = first + 199
    length = (end // DAY + 13) * DAY
    stock = row["stock"]
    if launch and not (folder / "summary.json").exists():
        require(
            sha(exe)
            == "0c1f069f170831c70595525a8b634a539fa81f5891fe091d7ddeb01f7eec4504",
            "binary",
        )
        args = [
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
            "--fund-intent",
            "--calendar-ticks",
            "600000",
            "--ticks",
            str(length),
            "--book-study",
            f"{stock}:{first - 5}:{end}",
            "--intervene",
            f"{rule}:rotation:{first}:{first + 39}",
            "--out",
            str(folder),
        ]
        print(folder, flush=True)
        subprocess.run([str(exe), *args], check=True, stdout=subprocess.DEVNULL)
    case = {"pull": first - 1, "extreme": first + 39, "observed": end}
    plan = check_book(ROOT / "formation", stock, folder, case, rule, "rotation", length)
    with (
        (ROOT / "official/bars.json").open("rb") as f,
        (folder / "bars.json").open("rb") as g,
        mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as original,
        mmap.mmap(g.fileno(), 0, access=mmap.ACCESS_READ) as variant,
    ):
        check_prefix(original, variant, first)
        y, stamps = extract(variant, stock, case)
    x = np.zeros((row["u"] + 41, 5), dtype=np.int64)
    x[stamps // DAY * SESSION + stamps % DAY // BAR] = y
    require(x[row["u"] + 1 :, 4].all(), "empty counterfactual bar")
    return x, plan["changed"]


def stages(tape):
    for r in picks(tape):
        x = tape[NAMES.index(r["stock"])]
        prev = next(p for p in triples(x) if p["b"] == r["a"] and p["c"] == r["b"])
        require(prev["u"] < r["c"] and r["t"] <= prev["u"] + 40, "early window")
        yield 1, dict(r, u=prev["u"])
        yield 2, r


def study(tape, launch):
    WORK.mkdir(exist_ok=True)
    rows = []
    cases = list(stages(tape))
    jobs = {
        (r["stock"], r["u"], rule): (r, rule)
        for _, r in cases
        for rule in ("no-buy", "no-sell")
    }
    with ThreadPoolExecutor(
        max_workers=min(3, max(1, (os.cpu_count() or 1) // 2))
    ) as pool:
        variants = dict(
            zip(
                jobs,
                pool.map(lambda job: branch(*job, launch), jobs.values()),
                strict=True,
            )
        )
    for stage, r in cases:
        u = r["u"]
        for rule in ("original", "no-buy", "no-sell"):
            x, changed = (
                (tape[NAMES.index(r["stock"]), : u + 41], 0)
                if rule == "original"
                else variants[r["stock"], u, rule]
            )
            matches = [
                z
                for z in triples(x)
                if z["a"] == r["a"]
                and (stage == 1 or z["b"] == r["b"])
                and z["side"] == r["side"]
                and z["t"] > u
            ]
            z = next(iter(matches), None)
            if rule == "original":
                require(z and z["t"] == r["t"] and z["dense"], "original")
            rows.append(
                {
                    "stock": r["stock"],
                    "stage": stage,
                    "state": r["state"],
                    "side": r["side"],
                    "start": tick(r["a"]),
                    "at": tick(u),
                    "rule": rule,
                    "changed": changed,
                    "close40": x[u + 8, 3],
                    "close200": x[u + 40, 3],
                    "fixed40": sum(
                        r["lo"] <= p <= r["hi"] for p in x[u + 1 : u + 9, 3]
                    ),
                    "fixed200": sum(
                        r["lo"] <= p <= r["hi"] for p in x[u + 1 : u + 41, 3]
                    ),
                    "confirmed": tick(z["t"]) if z else "",
                    "lo": z["lo"] if z else "",
                    "hi": z["hi"] if z else "",
                    "hits": z["hits"] if z else "",
                    "bars": z["t"] - r["a"] if z else "",
                    "dense": z["dense"] if z else "",
                }
            )
    DEST.mkdir(exist_ok=True)
    save_csv(DEST / "branches.csv", rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launch", action="store_true")
    study(read_tape(ROOT / "official"), parser.parse_args().launch)
