"""On the same already-accelerating histories, change the share of fast exits."""

from __future__ import annotations

import argparse
import json
from dataclasses import replace
from pathlib import Path
from statistics import mean

from dividend_lab import DEFAULT, digest
from dividend_pressure import FORKS, forks, jobs, main_arms, validate_run
from dividend_pressure_metrics import anchor, fork_effect, prices
from dividend_pressure_report import raw
from dividend_reversal_report import grouped, seed_interval, write_csv
from dividend_reversals import ECONOMIC, batch, check_files
from dividend_turn_metrics import require
from dividend_windows import read

LEVELS = (0, 10, 25, 50, 75, 100)
MEASURES = (
    "runup200",
    "peak_delay",
    "drop40",
    "ret40",
    "ret200",
    "drop6_by60",
    "drop6_by100",
    "drop6_by200",
    "high_a",
    "broad_a",
    "chase",
    "sprint_filled",
    "early_sprint_filled",
)
HIGH_MEASURES = MEASURES + (
    "retraced40",
    "retraced100",
    "erase40",
    "erase100",
    "erase200",
)


def erase_from_switch(p, i):
    """Freeze the level and the clock before any exit policy can change prices."""
    window = p[i - 3 : i + 11]
    require(len(window) == 14 and all(window) and p[i] > p[i - 3], "incomplete burst")
    floor = p[i - 3]
    return {
        "pre_burst_cents": floor,
        "switch_cents": p[i],
        **{
            f"erase{t}": int(min(p[i + 1 : i + 1 + t // 20]) <= floor)
            for t in (40, 100, 200)
        },
    }


def choices(root):
    for plan, source in FORKS.items():
        original = read(root / source / "manifest.json")
        branch = read(root / plan / "manifest.json")
        for m in forks(root, original["binary"], plan):
            if m.arm != "fast":
                continue
            check_files(root / plan, branch, m)
            control = main_arms(m.seed)["rotate"]
            for pct in LEVELS:
                run = replace(m, arm=f"mix{pct}", fast_pct=pct)
                expected = None
                if pct == 0:
                    expected = original["runs"][control.name]["hashes"]
                if pct == 100:
                    expected = branch["runs"][m.name]["hashes"]
                yield run, source, expected


def high_kind(m):
    return "high_s3" if m.case == "diffuse" else "high"


def high_choices(root):
    """Branch on a live high-level advance without requiring a later fall."""
    for plan in ("core", "repeat", "diffusion"):
        original = read(root / plan / "manifest.json")
        for m in jobs(plan):
            if m.arm != "rotate":
                continue
            check_files(root / plan, original, m)
            hit = anchor(root / plan / m.name, high_kind(m))
            if hit is None:
                continue
            i, stock = hit
            for pct in (0, 50, 100):
                run = replace(
                    m,
                    arm=f"high{pct}",
                    rotate=False,
                    fast_pct=pct,
                    exit_from=(i + 1) * 20,
                    selected=stock,
                )
                expected = original["runs"][m.name]["hashes"] if pct == 0 else None
                yield run, plan, expected


def collect(root, folder, selected, high=False):
    manifest = read(folder / "manifest.json")
    require(
        manifest["jobs"] == list(manifest["runs"]) == [m.name for m, _, _ in selected],
        "incomplete mix",
    )
    data = []
    prev = -1
    totals = {"trades": 0, "rejects": 0, "skipped": 0, "over_budget": 0}
    for m, plan, expected in selected:
        check_files(folder, manifest, m)
        work = folder / m.name
        u = read(work / "summary.json")
        totals["trades"] += u["trades"]
        for name in ("rejects", "skipped", "over_budget"):
            totals[name] += sum(g[name] for g in u["groups"].values())
        if expected is not None:
            hashes = manifest["runs"][m.name]["hashes"]
            for f in (*ECONOMIC, "pressure.json", "flows.json"):
                require(hashes[f] == expected[f], f"mismatched endpoint {f} {m.name}")
        if m.fast_pct == 0:
            prev = -1
            parent = raw(root / plan / main_arms(m.seed, m.case)["rotate"].name)
        fast = u["cohorts"]["fast"]
        require(
            prev <= fast <= 600 and u["cohorts"]["chasers"] == 600, "cohort changed"
        )
        prev = fast
        branch = raw(work)
        i = m.exit_from // 20 - 1
        effect = fork_effect(
            parent,
            branch,
            i,
            m.selected,
            high_kind(m) if high else "rotate",
        )
        extra = {}
        if high:
            extra = erase_from_switch(prices(branch[0][m.selected]), i)
            extra.update(
                {k: effect["after_" + k] for k in ("retraced40", "retraced100")}
            )
        data.append(
            {
                "plan": plan,
                "seed": m.seed,
                "stock": m.selected + 1,
                "tick": effect["tick"],
                "pct": m.fast_pct,
                "fast": fast,
                **{k: effect["after_" + k] for k in MEASURES},
                **extra,
            }
        )
    require(not totals["skipped"] and not totals["rejects"], "failed transactions")
    return data, dict(
        totals,
        binary=manifest["binary"],
        manifest=digest(folder / "manifest.json"),
        worlds=len(data),
        matched_endpoints=sum(expected is not None for _, _, expected in selected),
    )


def effects(data, draws=10000, high=False):
    for ident, group in grouped(data, ["plan", "pct"]):
        baseline = {
            r["seed"]: r for r in data if r["plan"] == ident["plan"] and r["pct"] == 0
        }
        require(
            set(baseline) == {r["seed"] for r in group} and len(group) == len(baseline),
            "missing mix arm",
        )
        measures = HIGH_MEASURES if high else MEASURES
        for k in measures:
            scale = (
                100
                if k.startswith(("drop6_", "retraced", "erase")) or k.endswith("_a")
                else 1
            )
            before = [baseline[r["seed"]][k] * scale for r in group]
            after = [r[k] * scale for r in group]
            diffs = [(y - x, 1) for x, y in zip(before, after, strict=True)]
            yield {
                **ident,
                "measure": k,
                "slow_mean": mean(before),
                "mean": mean(after),
                "mean_fast_desks": mean(r["fast"] for r in group),
                "lower": sum(d < 0 for d, _ in diffs),
                "higher": sum(d > 0 for d, _ in diffs),
                **seed_interval(diffs, draws=draws),
            }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--runs", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--workers", type=int, default=1)
    p.add_argument("--exe", type=Path, default=DEFAULT)
    p.add_argument("--verify", action="store_true")
    p.add_argument(
        "--high",
        action="store_true",
        help="require a high-level advance before the switch",
    )
    a = p.parse_args()
    name = "high" if a.high else "mix"
    selected = list(high_choices(a.runs) if a.high else choices(a.runs))
    if not a.verify:
        exe = a.exe.resolve(strict=True)
        batch(
            a.out.resolve(),
            name,
            [m for m, _, _ in selected],
            a.workers,
            exe,
            digest(exe),
            validate_run,
            None,
        )
    folder = a.out / name
    data, meta = collect(a.runs, folder, selected, high=a.high)
    pool = [{**r, "plan": "pooled"} for r in data if r["plan"] != "diffusion"]
    write_csv(folder / f"{name}.csv", data)
    write_csv(folder / f"{name}_effects.csv", list(effects(data + pool, high=a.high)))
    (folder / "verified.json").write_text(
        json.dumps(meta, indent=2) + "\n", encoding="utf8"
    )
    print(meta)


if __name__ == "__main__":
    main()
