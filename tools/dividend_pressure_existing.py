"""Sell only inventory already under water on the selected stock at the split."""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path
from statistics import mean

from dividend_lab import DEFAULT, digest
from dividend_pressure import FORKS, forks, main_arms, validate_run
from dividend_pressure_inspect import Inspection, check_timeline, inventory
from dividend_pressure_metrics import fork_effect, price_change, prices
from dividend_pressure_report import raw
from dividend_reversal_report import grouped, seed_interval, write_csv
from dividend_reversals import batch, check_files
from dividend_turn_metrics import require
from dividend_windows import read


@dataclass(frozen=True)
class Existing(Inspection):
    def args(self):
        return [*super().args(), "--release-existing", f"S{self.selected + 1}"]

    @property
    def adaptive(self):
        payload = super().adaptive
        payload["pressure"]["existing_stock"] = self.selected
        return payload


def selections(study):
    for group, source in FORKS.items():
        origin = read(study / source / "manifest.json")
        manifest = read(study / group / "manifest.json")
        for branch in forks(study, origin["binary"], group):
            if branch.arm in ("unlock", "premium"):
                check_files(study / group, manifest, branch)
                yield group, Existing(**vars(branch))


def validate(work, m):
    u = validate_run(work, m)
    pressure = read(work / "pressure.json")
    for s, series in enumerate(pressure):
        if s != m.selected:
            require(
                not any(r["release_offered"] or r["release_filled"] for r in series),
                "other stock targeted",
            )
    return u


def follow(bars, stock, start, timeline):
    prices_by_arm = [prices(b[stock]) for b in bars]
    for horizon in (20, 40, 100, 200, 400, 600, 800, 1000):
        i = start + horizon // 20
        if i >= len(prices_by_arm[0]):
            continue
        # Keep only fully observed horizons; include the split in each maximum.
        windows = [p[start : i + 1] for p in prices_by_arm]
        if any(None in w for w in windows):
            continue
        result = {"horizon": horizon}
        for prefix, w in zip(("before", "after"), windows, strict=True):
            result[prefix + "_peak"] = price_change(w[0], max(w))
            result[prefix + "_return"] = price_change(w[0], w[-1])
        t = (start + 1) * 20
        result["sales"] = sum(x["release_filled"] for x in timeline[t : t + horizon])
        yield result


def summarize(data, draws=10000):
    for key, rows in grouped(data, ["plan", "arm", "horizon"]):
        require(len(rows) == len({r["seed"] for r in rows}), "duplicate seeds")
        for field in ("peak", "return"):
            before = [r["before_" + field] for r in rows]
            after = [r["after_" + field] for r in rows]
            diff = [x - y for x, y in zip(after, before, strict=True)]
            yield {
                **key,
                "measure": field,
                "before": mean(before),
                "after": mean(after),
                "higher": sum(d > 0 for d in diff),
                "lower": sum(d < 0 for d in diff),
                "mean_sales": mean(r["sales"] for r in rows),
                **seed_interval([(d, 1) for d in diff], draws=draws),
            }


def collect(study, folder, selected):
    manifest = read(folder / "manifest.json")
    require(
        manifest["jobs"] == list(manifest["runs"]) == [m.name for _, m in selected],
        "missing old-only markets",
    )
    outcomes = []
    cohorts = []
    totals = {"trades": 0, "rejects": 0, "skipped": 0, "over_budget": 0}
    for group, m in selected:
        check_files(folder, manifest, m)
        work = folder / m.name
        summary = read(work / "summary.json")
        totals["trades"] += summary["trades"]
        for name in ("rejects", "skipped", "over_budget"):
            totals[name] += sum(q[name] for q in summary["groups"].values())
        before = raw(study / FORKS[group] / main_arms(m.seed)["hold"].name)
        after = raw(work)
        i, s = m.release_from // 20 - 1, m.selected
        point = fork_effect(before, after, i, s, "hold")
        data = read(work / "inspection.json")
        check_timeline(after[0][s], after[2][s], data["timeline"])
        old, _, pool = inventory(data, after[2][s], m)
        require(
            pool["new_sales"] == 0
            and all((sale["id"], sale["since"]) in old for sale in data["sales"]),
            "new inventory sold",
        )
        require(
            pool["held"] == point["locked_shares"]
            and pool["sold"] == point["after_release_filled"],
            "reconciliation",
        )
        if m.arm == "unlock":
            reference = old
        else:
            require(old == reference, "different historical inventory")
        label = {
            "plan": FORKS[group],
            "seed": m.seed,
            "stock": s + 1,
            "arm": m.arm,
            "tick": point["tick"],
        }
        cohorts.append(
            {
                **label,
                **pool,
                **{
                    k: point[k]
                    for k in (
                        "start_cents",
                        "after_clear_cost",
                        "before_clear_cost",
                        "after_reach_cost",
                        "before_reach_cost",
                    )
                },
            }
        )
        for row in follow((before[0], after[0]), s, i, data["timeline"]):
            outcomes.append({**label, **row})
    require(not totals["skipped"] and not totals["rejects"], "missed execution")
    return (
        cohorts,
        outcomes,
        dict(
            totals,
            binary=manifest["binary"],
            manifest=digest(folder / "manifest.json"),
            worlds=len(selected),
        ),
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--runs", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--workers", type=int, default=1)
    p.add_argument("--exe", type=Path, default=DEFAULT)
    p.add_argument("--verify", action="store_true")
    args = p.parse_args()
    selected = list(selections(args.runs))
    if not args.verify:
        exe = args.exe.resolve(strict=True)
        batch(
            args.out.resolve(),
            "existing",
            [m for _, m in selected],
            args.workers,
            exe,
            digest(exe),
            validate,
            None,
        )
    folder = args.out / "existing"
    cohorts, outcomes, meta = collect(args.runs, folder, selected)
    all_seeds = [dict(r, plan="pooled") for r in outcomes]
    mature = {(r["seed"], r["arm"]) for r in outcomes if r["horizon"] == 800}
    balanced = [
        dict(r, plan="balanced800")
        for r in outcomes
        if (r["seed"], r["arm"]) in mature and r["horizon"] <= 800
    ]
    write_csv(folder / "existing.csv", cohorts)
    write_csv(folder / "durations.csv", outcomes)
    write_csv(
        folder / "duration_effects.csv",
        list(summarize(outcomes + all_seeds + balanced)),
    )
    (folder / "verified.json").write_text(
        json.dumps(meta, indent=2) + "\n", encoding="utf8"
    )
    print(meta)


if __name__ == "__main__":
    main()
