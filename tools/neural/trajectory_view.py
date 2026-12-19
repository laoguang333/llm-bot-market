"""Export an offline, inspectable price comparison and a three-way trader experiment."""

import argparse
import gzip
import json
import os
from pathlib import Path

import numpy as np
import trajectory_scales as scales
from horizon_run import ROOT, loads, verify, windows_build_budget
from ladder_features import bars
from ladder_replay import reconstruct, roles
from ladder_report import chart_hours
from plan_stats import BARS, STARTS, controls
from trajectory_audit import aggregate, closed, group, reaction_counts
from trajectory_book import CACHE, HISTORY
from trajectory_impact import feedback
from trajectory_report import HOME, TIMES


def publish(path, name, payload):
    path.parent.mkdir(exist_ok=True, parents=True)
    text = json.dumps(
        payload, allow_nan=False, separators=(",", ":"), ensure_ascii=False
    )
    path.write_text(f"window.{name}={text}\n", encoding="utf8", newline="\n")
    print(path.name, len(text), flush=True)


def load_run(folder):
    return loads((folder / "run.json").read_bytes())


def read(folder, code, arm, seed, side):
    file = folder / f"{code}-{arm}-{seed}-{side:+d}.json.gz"
    return loads(gzip.decompress(file.read_bytes()))


def stress(paths):
    """Both the full path and the counterfactual skipping only the current wave."""
    base = load_run(paths[0])
    data = {k: base[k] for k in ("codes", "seed", "count")}
    data["doses"] = {}
    data["runs"] = {}
    for path in paths:
        cfg = load_run(path)
        assert not cfg["idle_only"] and cfg["arms"] == ["private"]
        assert set(cfg["side"]) == {-1, 1}
        assert all(cfg[k] == base[k] for k in ("codes", "seed", "count", "warm"))
        runs = {}
        for code in cfg["codes"]:
            for seed in range(cfg["seed"], cfg["seed"] + cfg["count"]):
                for side in cfg["side"]:
                    w = read(path, code, "private", seed, side)
                    assert w["job"]["dose"] == data["doses"].setdefault(
                        code, w["job"]["dose"]
                    )
                    actual = w["live"]
                    control = controls(w)
                    assert all(
                        other[0][0] == actual[t]["bar"][0]
                        for t, other in zip(STARTS, control, strict=True)
                    )
                    runs[f"{code}/{seed}/{side}"] = {
                        "close": [r["bar"][3] for r in actual[59:310]],
                        "skip": [[x[3] for x in rows] for rows in control],
                        "fills": [
                            side * sum(row["whale"] for row in actual[t : t + 30])
                            for t in STARTS
                        ],
                    }
                    if path.name == "stress-response":
                        first = feedback(w)
                        record = runs[f"{code}/{seed}/{side}"]
                        assert first["live"]["close"] == record["close"][1:51]
                        assert first["idle"]["close"] == record["skip"][0]
                        assert first["live"]["fills"] == record["fills"][0]
                        # Reuse the two existing lines for live and idle.
                        record["first"] = {k: first[k] for k in ("frozen", "relative")}
        data["runs"][path.name] = runs
    return data


def markets(a):
    ref = (ROOT / "docs/retail-retrieval/markets.js").read_text("utf8")
    real = loads(ref.split("=", 1)[1].strip().rstrip(";"))["real"]
    scores = loads(a.summary.read_bytes())
    first = load_run(a.before)
    export = {
        "seed": first["seed"],
        "count": first["count"],
        "warm": first["warm"],
        "codes": first["codes"],
        "real": {c: real[c] for c in first["codes"]},
        "metrics": {"real": scores["real"]},
        "paths": {},
    }
    export["selected"] = a.after.name
    if a.probe:
        export["changes"] = {
            "real": scales.summarize(
                {c: scales.observed(a.cache, c) for c in first["codes"]}
            )
        }
    for label, directory in [
        ("before", a.before),
        ("after", a.after),
        *((path.name, path) for path in a.compare),
    ]:
        cfg = load_run(directory)
        assert all(
            cfg[k] == first[k]
            for k in ("seed", "count", "codes", "warm", "arms", "side")
        )
        arm = a.arm
        row = scores["arms"][arm][directory.name]
        export["metrics"][label] = row["metrics"]
        export["paths"][label] = {}
        clocks = {}
        for code in cfg["codes"]:
            all_rows = []
            anchors = []
            for seed in range(cfg["seed"], cfg["seed"] + cfg["count"]):
                w = read(directory, code, arm, seed, cfg["side"][0])
                assert w["job"]["seed"] == seed
                all_rows.extend([r["bar"] for r in w["idle"]])
                if a.probe:
                    anchors.append(scales.projected(w["idle"]))
            if a.probe:
                clocks[code] = scales.simulated(anchors)
            hours = np.asarray(all_rows).reshape(-1, 60, 5)
            assert np.isclose(
                (hours[:, :, 1] - hours[:, :, 2]).mean(),
                row["by_code"][code]["range_ticks"],
            )
            export["paths"][label][code] = chart_hours(hours)
        if a.probe:
            export["changes"][label] = scales.summarize(clocks)
    export["variants"] = {
        name: {
            **item["metrics"],
            "reversed": item["clocks"]["1m"]["reversed"],
        }
        for name, item in scores["arms"][a.arm].items()
    }
    if a.stress:
        export["stress"] = stress(a.stress)
    publish(a.dest / "markets.js", "marketStudy", export)


def candles(px, lines, outcome):
    assert px.shape == (HISTORY, 5) and lines.shape == (HISTORY, 3)
    assert px[-1, 3] == outcome[0]
    assert (px[1:, 0] == px[:-1, 3]).all()
    return {
        "bars": px.astype("i8").tolist(),
        "macd": lines.astype(float).round(5).tolist(),
        "next": [int(x) for x in outcome],
    }


def first_minute(rows, tape, records, job):
    """One joint minute from three forks. Never attribute both sides of a trade."""
    active = np.array(rows[60]["plans"]["ladder"]["by_slot"])[:, :, :2].sum(2)
    if "outcomes" in rows[60]["plans"]:
        if not (job.get("audit") and job.get("plan_detail")):
            return None
        for half, clock, task, _, qty, _ in rows[60]["plans"]["ladder"].get(
            "task_fills", []
        ):
            if task == 1 and qty < 0:
                active[half // 20, clock] += qty
        assert (active >= 0).all()
    start = HISTORY + 360
    raw = tape[start : start + 6]
    lots = abs(rows[60]["whale"])
    player = np.array([lots, 0, 0, 0, 0, 0])
    remaining = raw[:, 4] - active.sum(1) - player
    assert (remaining >= 0).all() and remaining.sum() == sum(rows[60]["flow"][4:6])
    assert active.sum(0).tolist() == rows[60]["flow"][:4]
    if not job.get("activity_response") or job.get("retail_activity"):
        return None
    minute = closed(records[1])[0]
    slots = reaction_counts(
        tape[HISTORY:], minute[HISTORY - 20 :], job["retail"], job["activity_response"]
    )[60]
    assert slots.sum() == rows[60]["retail_decisions"]
    return np.column_stack(
        [raw[:, 3] - raw[:, 0], raw[:, 4], active, player, remaining, slots]
    ).tolist()


def branch(rows, job):
    records = group(rows)
    plans = reconstruct(rows)
    result = []
    for i, step in enumerate(BARS):
        start = 360 // step
        px, lines = closed(records[i])
        actual = aggregate(rows, step // 6) if i else px[HISTORY:]
        values = {}
        for j in range(max(0, start - 2), min(len(actual), 720 // step, start + 9)):
            _, spec, source = records[i][j]
            plan = plans[i][j]
            window = slice(j, j + HISTORY)
            values[str(j - start)] = {
                "seen": candles(px[window], lines[window], actual[j]),
                "source": source,
                "plan": roles(plan["amounts"]),
                "fills": roles(plan["fills"]),
                "atr": plan["atr"],
                "cap": plan["prices"][:2],
                "base": spec["prices"][:2],
                "peg": spec.get("peg"),
                "limit": spec.get("chase"),
                "calendar": [roles(part) for part in plan["calendar"]],
                "traded": [int(x) for x in plan["fills"]],
            }
        # Keep one full window then append one completed bar per decision.
        previous = None
        for item in values.values():
            seen = item["seen"]
            if previous:
                for name in ("bars", "macd"):
                    assert previous[name][1:] == seen[name][:-1]
                item["seen"] = {k: [seen[k][-1]] for k in ("bars", "macd")}
                item["seen"]["next"] = seen["next"]
            previous = seen
        result.append(values)
    ten_seconds = closed(records[0])[0]
    trajectory = ten_seconds[HISTORY - 1 + 360 : HISTORY + 540, 3]
    assert len(trajectory) == 181 and trajectory[0] == rows[60]["bar"][0]
    return {
        "records": result,
        "prices": trajectory.tolist(),
        "lots": rows[60]["whale"],
        "minute": first_minute(rows, ten_seconds, records, job),
    }


def specimen(a, code, cfg):
    seed = cfg["seed"]
    assert (
        cfg["plan_detail"]
        and cfg["audit"]
        and cfg["history"]
        and set(cfg["side"]) == {1, -1}
    )
    scenarios = {}
    for side, label in ((1, "buy"), (-1, "sell")):
        w = read(a.probe, code, a.arm, seed, side)
        verify(w)
        if side > 0:
            scenarios["idle"] = branch(w["idle"], w["job"])
        else:
            assert scenarios["idle"] == branch(w["idle"], w["job"])
        scenarios[label] = branch(w["shock"], w["job"])
    blocks = np.load(a.cache / f"{code}-blocks.npy")
    archive = []
    for i, step in enumerate(BARS):
        native = bars(blocks, step)
        book = {}
        with np.load(a.cache / f"{code}-{step * 20}.npz") as data:
            rows, lines = data["rows"], data["lines"]
        for scenario in scenarios.values():
            for entry in scenario["records"][i].values():
                case = entry["source"]
                idx = case["row"]
                day, _, ms, *raw = rows[idx].tolist()
                assert (
                    day == case["day"] and ms == case["ms"] and raw[:5] == case["ohlcv"]
                )
                if str(idx) in book:
                    continue
                anchor = raw[5]
                ix = anchor + np.arange(1 - HISTORY, 1) * step
                assert ix[0] >= 0 and ix[-1] == anchor
                prices = native[ix].copy()
                # Undo the forward adjustment at the selected contract only.
                prices[:, :4] += raw[0] - prices[-1, 3]
                book[str(idx)] = candles(prices, lines[ix], raw[:5])
        archive.append(book)
    export = {
        "code": code,
        "seed": seed,
        "orders": cfg["shock"],
        "seconds": [s * 10 for s in BARS],
        "clocks": TIMES,
        "arms": scenarios,
        "archive": archive,
        "config": {
            k: cfg.get(k)
            for k in (
                "execution",
                "participation",
                "history",
                "live_quotes",
                "quote_floor",
                "activity_response",
                "retail_activity",
            )
        },
    }
    return export


def cases(a):
    cfg = load_run(a.probe)
    codes = cfg["codes"] if a.all_codes else [a.code]
    assert a.code in codes
    data = {c: specimen(a, c, cfg) for c in codes}
    publish(a.dest / "cases.js", "caseLibrary", {"primary": a.code, "probes": data})


if __name__ == "__main__":
    if os.name == "nt":
        windows_build_budget()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--before", type=Path)
    p.add_argument("--after", type=Path)
    p.add_argument("--compare", nargs="*", type=Path, default=[])
    p.add_argument("--all-codes", action="store_true")
    p.add_argument("--stress", nargs="+", type=Path)
    p.add_argument("--summary", type=Path)
    p.add_argument("--probe", type=Path)
    p.add_argument("--code", default="p")
    p.add_argument("--arm", default="private")
    p.add_argument("--cache", type=Path, default=CACHE)
    p.add_argument("--dest", type=Path, default=HOME)
    a = p.parse_args()
    if a.before:
        if not (a.after and a.summary):
            p.error("specify --after and --summary with --before")
        markets(a)
    if a.probe:
        cases(a)
    if not a.before and not a.probe:
        p.error("specify --before or --probe")
