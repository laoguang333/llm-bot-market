"""Audit decision boundaries and trader shocks. Audit-only, never loaded by bots."""

import argparse
import gzip
import os
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
from cohort_book import BOOK, OUT
from cohort_ledger import attribution
from cohort_match import Archive, audit_search
from historical_report import write
from horizon_run import loads, verify, windows_build_budget
from plan_stats import BARS
from trajectory_audit import (
    activity_breakdown,
    burst_effect,
    check_tape,
    due_flow,
    flow_summary,
    group,
)
from trajectory_report import TIMES


def transfer(rows, records):
    """Each print has one initiator. Resting deadline fills count only under their taker."""
    if not records[1][0][2].get("session"):
        return None
    due = due_flow(rows)
    flow = np.array([r["flow"] for r in rows])
    target = np.asarray(
        [
            [
                c["session"]["volume"],
                c["session"].get("adjusted", c["session"]["volume"]),
                c["ohlcv"][4],
            ]
            for _, _, c in records[1]
        ]
    )
    data = np.column_stack(
        (target, due, flow[:, :4].sum(1), flow[:, 4:].sum(1), flow.sum(1))
    )
    assert np.array_equal(data[:, -1], [r["bar"][4] for r in rows])
    if "outcomes" in rows[0]["plans"]:
        return np.column_stack((data, attribution(rows, due)))
    return data


def conditional(items):
    """Compare the *same* high-activity minutes across stages, not unrelated percentiles."""
    outputs = {}
    for code in sorted({k[0] for k in items}):
        x = np.concatenate([v["transfer"] for k, v in items.items() if k[0] == code])
        n = (len(x) + 99) // 100
        ids = np.argsort(-x[:, 0], kind="stable")[:n]

        def describe(y):
            ref, aim, local, *rest = y.mean(axis=0).tolist()
            return {
                "n": len(y),
                "reference": ref,
                "adjusted": aim,
                "local": local,
                "clock_due": rest[:4],
                "due": sum(rest[:4]),
                "taking": rest[4],
                "other": rest[5],
                "volume": rest[6],
                **(
                    dict(
                        zip(
                            (
                                "expired",
                                "current_taking",
                                "current_making",
                                "later_taking",
                                "later_making",
                                "earlier_taking",
                            ),
                            rest[7:],
                            strict=True,
                        )
                    )
                    if len(rest) > 7
                    else {}
                ),
            }

        out = {"all": describe(x), "hot": describe(x[ids])}
        for stage, series in {
            "due": x[:, 3:7].sum(1),
            "taking": x[:, 7],
            "volume": x[:, 9],
        }.items():
            out["correlation_" + stage] = (
                float(np.corrcoef(x[:, 0], series)[0, 1])
                if x[:, 0].std() and series.std()
                else 0.0
            )
        outputs[code] = out
    return outputs


def inspect_one(pair):
    folder, book, code, seed, side = pair
    file = folder / f"{code}-private-{seed}-{side:+d}.json.gz"
    w = loads(gzip.decompress(file.read_bytes()))
    job = w["job"]
    assert job["direction"] == side and job["seed"] == seed
    assert job["audit"] and job["plan_detail"] and job["shock"]
    verify(w)
    archive = Archive(book, code)
    result = {}
    histories = []
    for k in ("idle", "shock"):
        rows = w[k]
        data = group(rows)
        check_tape(rows, data, job)
        histories.append(data)
        result[k] = audit_search(rows, job, archive)
    changes = burst_effect(*histories, job)
    for i, (a, b) in enumerate(zip(*histories, strict=True)):
        n = 360 // BARS[i]
        # Compare the effective, not just the globally nearest, source.
        diff = next(
            (
                t
                for t in range(1, len(b) - n)
                if a[n + t][2]["row"] != b[n + t][2]["row"]
            ),
            None,
        )
        changes[TIMES[i]]["changed_early"] = bool(
            diff and t_before_next_half_hour(diff, BARS[i])
        )
        changes[TIMES[i]]["seconds"] = 10 * BARS[i] * diff if diff else None
    result["change"] = changes
    result["filled"] = abs(w["shock"][60]["whale"])
    result["requested"] = job["shock"]
    result["case"] = [code, seed, side]
    result["activity"] = activity_breakdown(w["idle"])
    result["transfer"] = transfer(w["idle"], histories[0])
    return result


def t_before_next_half_hour(periods, width):
    return periods * width < 180


def summary(items):
    # The idle market is identical for both shock directions.
    unique = {tuple(x["case"][:2]): x for x in items}
    totals = {}
    active = [r for r in items if r["filled"]]
    for time in TIMES:
        base = [r["idle"][time] for r in unique.values()]
        counts = {k: sum(c[k] for c in base) for k in base[0]}
        rates = [x["change"][time] for x in active]
        totals[time] = {
            **counts,
            "changed": {
                k: sum(r[k] for r in rates)
                for k in (
                    "changed_search",
                    "changed_case",
                    "changed_budget",
                    "changed_input",
                    "changed_early",
                )
            },
            "impact": float(np.mean([r["observed_impact"] for r in rates]))
            if rates
            else None,
        }
    return {
        "pairs": len(items),
        "filled_pairs": len(active),
        "sent": sum(r["requested"] for r in items),
        "traded": sum(r["filled"] for r in items),
        "checks": sum(
            x[k][t]["n"] for x in items for k in ("idle", "shock") for t in TIMES
        ),
        "times": totals,
        "flow": flow_summary([r["activity"] for r in unique.values()]),
        "transfer": conditional(unique) if items[0]["transfer"] is not None else {},
        "details": [
            {k: v for k, v in r.items() if k not in ("activity", "transfer")}
            for r in items
        ],
    }


def run(args):
    output = {}
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for folder in args.folders:
            meta = loads((folder / "run.json").read_bytes())
            assert meta["arms"] == ["private"] and meta["audit"] and meta["shock"]
            jobs = [
                (folder, args.book, c, s, d)
                for c in meta["codes"]
                for s in range(meta["seed"], meta["seed"] + meta["count"])
                for d in meta["side"]
            ]
            data = summary(list(pool.map(inspect_one, jobs)))
            output[folder.name] = data
            print(
                folder.name,
                data["checks"],
                data["filled_pairs"],
                [(k, x["changed"]["changed_case"]) for k, x in data["times"].items()],
                flush=True,
            )
    write(args.out, output)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folders", nargs="+", type=Path)
    p.add_argument("--book", default=BOOK, type=Path)
    p.add_argument("--out", default=OUT / "probe.json", type=Path)
    p.add_argument("--workers", type=int, default=5)
    args = p.parse_args()
    if os.name == "nt":
        args.workers = min(args.workers, windows_build_budget())
    run(args)
