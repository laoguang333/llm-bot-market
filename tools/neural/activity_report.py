"""Model checks, mechanism contrasts and execution frontier for the v3 experiment."""

import json
import sys
from collections import defaultdict
from pathlib import Path
from statistics import mean

from activity_run import NEW, PLAN, os, read, windows_build_budget

if os.name == "nt":
    windows_build_budget()
os.environ["OPENBLAS_NUM_THREADS"] = "1"
import numpy as np
from retail_report import metrics


def quality(b):
    # Each input is exactly one 60-minute window. No jumps across breaks.
    o, h, l, c, v = b.T
    r = h - l

    def corr(x, y):
        x = x - x.mean()
        y = y - y.mean()
        return float((x @ y) / max(1e-12, ((x @ x) * (y @ y)) ** 0.5))

    span = h.max() - l.min()
    mid = (h.max() + l.min()) / 2
    sign = np.sign(c[c != mid] - mid)
    return {
        "volume_cv": float(v.std() / v.mean()),
        "volume_ac": corr(v[:-1], v[1:]),
        "range_ac": corr(r[:-1], r[1:]),
        "volume_range": corr(v, r),
        "efficiency": float(abs(c[-1] - o[0]) / max(1e-8, span)),
        "volume": float(v.mean()),
        "amplitude": float(r.mean()),
        "width": float(span),
        "oscillates": int(np.sum(sign[1:] != sign[:-1]) >= 2 and span >= 3),
    }


def contrast(a, b):
    return {k: a[k] - b[k] for k in a}


def summarize(rows, ci=()):
    # Balance products by design. The uncertainty unit for simulation is the
    # common seed across products, not each path or each minute.
    by = defaultdict(list)
    for seed, d in rows:
        by[seed].append(d)
    result = {"n": len(rows)}
    for k in rows[0][1]:
        mu = mean(r[k] for _, r in rows)
        result[k] = round(mu, 6)
        if k in ci and len(by) > 1:
            sums = [sum(r[k] - mu for r in block) for block in by.values()]
            half = 1.96 * float(np.std(sums, ddof=1)) * len(sums) ** 0.5 / len(rows)
            result[k + "_ci"] = [round(mu - half, 5), round(mu + half, 5)]
    return result


def activity(bars, j):
    def flow(k):
        return sum(t[k][j] for t in bars)

    def trace(k):
        return sum(t["trace"][k][j] for t in bars)

    v = sum(x["v"] for x in bars)
    opening = flow("open")
    opp = sum(x["open"][1 - j] for x in bars)
    assert v > 0
    return {
        "volume": v,
        "opens": opening,
        "close": flow("close"),
        "loss": flow("loss"),
        "opposite": opp,
        "net": opening - opp,
        "share": 100 * opening / v,
        "net_share": 100 * (opening - opp) / v,
        "fresh": trace("fresh"),
        "add": trace("add"),
        "reversal": trace("reversal"),
        "other": 100 * opp / v,
        "fresh_share": 100 * trace("fresh") / v,
        "flat": sum(x["trace"]["flat"] for x in bars),
        "rate": sum(x["trace"]["rate"] for x in bars),
        "amp": mean(x["h"] - x["l"] for x in bars),
    }


def responses(d, case):
    runs = dict(d["runs"])
    b = runs[case]
    ctrl = runs["idle"]
    j = int(case in ("down", "fall"))
    a = activity(b[10:20], j)
    base = activity(ctrl[10:20], j)
    delta = contrast(a, base)
    # Symmetric, exact accounting identity: lots = V * share.
    scale = (a["volume"] - base["volume"]) * (a["share"] + base["share"]) / 200
    direction = (a["share"] - base["share"]) * (a["volume"] + base["volume"]) / 200
    assert abs(scale + direction - delta["opens"]) < 1e-6
    m = metrics(d, case)
    delta.update(
        scale=scale,
        composition=direction,
        raw_open=a["opens"],
        raw_share=a["share"],
        more_open=int(delta["opens"] > 0),
        more_share=int(delta["share"] > 0),
        big=int(m["big"]),
        box=int(m["strict_box"]),
        wide=int(m["strict_wide"]),
        renewed=int(m["renewed"]),
        wider=int(m["wider"]),
        fill=m["order"],
        impact=m["impact"],
        width_delta=m["mid_delta"],
        early_width=m["early_range"],
        late_range=m["late_range"],
        late_amp=m["late_amp"],
        late_volume=m["late_volume"],
        fade=int(m["fade"]),
    )
    return delta


def paired(output, rows, keys):
    for (a, b), name in [
        (("calibrated", "flow"), "calibrated_minus_flow"),
        (("neutral", "flow"), "neutral_minus_flow"),
        (("flow", "fixed"), "flow_minus_fixed"),
        (("flow", "iid"), "flow_minus_iid"),
        (("adaptive", "flow"), "memory_on_flow"),
        (("memory", "fixed"), "memory_on_fixed"),
        (("calibrated", "calibrated_locked"), "calibrated_minus_locked"),
        (("flow", "locked"), "flow_minus_locked"),
    ]:
        if a in rows and b in rows:
            assert rows[a].keys() == rows[b].keys()
            output[name] = summarize(
                [(s, contrast(r, rows[b][c, s])) for (c, s), r in rows[a].items()], keys
            )


def evaluate(folder, source):
    group = defaultdict(dict)
    effects = defaultdict(lambda: defaultdict(dict))
    controls = {}
    for c in PLAN["products"]:
        raw = np.load(source / f"{c}.npz")
        controls[c] = summarize(
            [
                (int(t), quality(x))
                for t, x in zip(raw["dates"], raw["windows"], strict=True)
            ]
        )
    real = {
        k: round(mean(r[k] for r in controls.values()), 6)
        for k in controls["v"]
        if k != "n"
    }
    real["n"] = sum(r["n"] for r in controls.values())
    for code, j, pre, paths in read(folder):
        mode = j["mode"]
        idx = code, j["seed"]
        runs = dict(paths)
        bars = runs["idle"][10:]
        q = quality(np.array([[b[k] for k in ("o", "h", "l", "c", "v")] for b in bars]))
        rates = [x["trace"]["rate"] for x in bars]
        q.update(
            rate=mean(rates),
            limited=mean(int(x in (30, 720)) for x in rates),
            changed=sum(x["trace"]["changed"] for x in bars),
            flat=sum(x["trace"]["flat"] for x in bars),
            feedback=sum(x["trace"]["feedback"] for x in bars),
        )
        group[mode][idx] = q
        for case in PLAN["cases"][1:]:
            d = {"pre": pre, "runs": runs}
            row = responses(d, case)
            effects[case][mode][idx] = row
            if "locked_" + case in runs:
                test = {
                    "pre": pre,
                    "runs": {case: runs["locked_" + case], "idle": runs["idle"]},
                }
                label = "locked" if mode == "flow" else "calibrated_locked"
                effects[case][label][idx] = responses(test, case)

    def report(data, keys):
        overall = {}
        separate = {}
        for mode, items in data.items():
            overall[mode] = summarize([(s, r) for (c, s), r in items.items()], keys)
            separate[mode] = {
                name: summarize([(s, r) for (c, s), r in items.items() if c == name])
                for name in PLAN["products"]
            }
        paired(overall, data, keys)
        return overall, separate

    keys = PLAN["quality"] + ["rate", "volume", "width"]
    quality_table, by_product = report(group, keys)
    quality_table["real"] = real
    by_product["real"] = controls
    summary = {
        "quality": quality_table,
        "products": by_product,
        "effects": {},
        "effects_by_product": {},
    }
    for case, rows in effects.items():
        keys = [
            "volume",
            "opens",
            "close",
            "share",
            "net_share",
            "fresh",
            "fresh_share",
            "scale",
            "composition",
            "width_delta",
            "rate",
            "amp",
            "box",
        ]
        summary["effects"][case], summary["effects_by_product"][case] = report(
            rows, keys
        )
        if "calibrated" in rows and case in ("up", "down"):
            selected = [(s, r) for (_, s), r in rows["calibrated"].items() if r["big"]]
            summary["effects"][case]["realized_large"] = summarize(selected, keys)
    summary["fit"] = {
        c: json.loads((NEW / f"{c}.json").read_text())["test"] for c in PLAN["products"]
    }
    return summary


def key(g):
    if g["peg"]:
        return "peg_joint" if g["joint"] else "peg"
    if g["joint"]:
        return "exact_joint"
    return str(g["band"])


def execution(folder):
    rows = defaultdict(dict)
    examples = {}
    for code, j, pre, paths in read(folder):
        for g, r in zip(j["grid"], paths, strict=True):
            qty = abs(g["qty"])
            x, y = r["entry"], r["exit"]
            both = int(y["lots"] == qty)
            success = int(x["lots"] == qty)
            record = {
                "success": success,
                "both": both,
                "near": int(y["lots"] * 100 >= qty * 99),
                "entry_ratio": x["lots"] / qty,
                "exit_ratio": y["lots"] / qty,
                "residual": r["residual"],
                "round_span": r["round_span"],
                "market_span": r["market_span"],
                "in_span": x["span"],
                "out_span": y["span"],
                "in_range": x["range"],
                "out_range": y["range"],
                "in_extra": x["range"] - x["quiet_range"],
                "out_extra": y["range"] - y["quiet_range"],
                "in_impact": x["impact"],
                "out_impact": y["impact"],
                "in_passive": x["passive"],
                "out_passive": y["passive"],
            }
            idx = code, j["seed"]
            name = key(g)
            if both and name == "peg_joint" and j["mode"] in ("flow", "calibrated"):
                examples.setdefault(
                    str(qty), {"code": code, "seed": j["seed"], "task": g, "result": r}
                )
            rows[j["mode"], qty, g["minutes"], name][idx] = record
    result = []
    for (mode, q, t, k), items in rows.items():
        pairs = [(s, r) for (c, s), r in items.items()]
        z = summarize(
            pairs, ["both", "in_extra", "out_extra", "in_impact", "out_impact"]
        )
        z.update(
            mode=mode,
            qty=q,
            minutes=t,
            band=k,
            entries=sum(d["success"] for d in items.values()),
            near_complete=sum(d["near"] for d in items.values()),
            completed=sum(d["both"] for d in items.values()),
            products={
                c: sum(r["both"] for (code, s), r in items.items() if code == c)
                for c in PLAN["products"]
            },
        )
        complete = [r for _, r in pairs if r["both"]]
        if complete:
            z["conditional"] = {
                f: round(mean(d[f] for d in complete), 4)
                for f in (
                    "round_span",
                    "market_span",
                    "in_span",
                    "out_span",
                    "in_range",
                    "out_range",
                )
            }
        result.append(z)
    contrasts = []
    for (mode, q, t, k), a in rows.items():
        for comparison, other in [
            ("duration", (mode, q, 10, k)),
            ("volume", (mode, 90, t, k)),
            ("fixed", ("fixed", q, t, k)),
            ("width", (mode, q, t, "4")),
        ]:
            if (
                other not in rows
                or (mode, q, t, k) == other
                or (comparison == "volume" and q != 300)
                or (comparison == "width" and k != "8")
            ):
                continue
            b = rows[other]
            d = summarize(
                [(s, {"both": r["both"] - b[c, s]["both"]}) for (c, s), r in a.items()],
                ["both"],
            )
            contrasts.append(
                dict(mode=mode, qty=q, minutes=t, band=k, comparison=comparison, **d)
            )
    return {"cells": result, "examples": examples, "contrasts": contrasts}


def followup(folder):
    data = defaultdict(dict)
    examples = {}
    for code, j, _, paths in read(folder):
        for g, r in zip(j["grid"], paths, strict=True):
            q = abs(g["qty"])
            x, y = r["entry"], r["exit"]
            index = (
                j["mode"],
                g["qty"],
                g["minutes"],
                g["band"],
                g["release"],
                g["flat"],
                g["peg"],
            )
            data[index][code, j["seed"]] = {
                "both": int(y["lots"] == q),
                "near": int(y["lots"] * 100 >= q * 99),
                "entry": x["lots"] / q,
                "exit": y["lots"] / q,
                "remaining": r["residual"],
                "in_extra": x["range"] - x["quiet_range"],
                "out_extra": y["range"] - y["quiet_range"],
                "market_span": r["market_span"],
                "round_span": r["round_span"],
            }
            if g["flat"] and g["peg"] and y["lots"] == q:
                examples.setdefault(
                    j["mode"] + str(q),
                    {"code": code, "seed": j["seed"], "task": g, "result": r},
                )
    cells = []
    for (mode, q, t, b, release, flat, peg), items in data.items():
        z = summarize(
            [(s, r) for (c, s), r in items.items()], ["both", "in_extra", "out_extra"]
        )
        z.update(
            mode=mode,
            qty=q,
            minutes=t,
            band=b,
            release=release,
            flat=flat,
            peg=peg,
            completed=sum(d["both"] for d in items.values()),
            near_complete=sum(d["near"] for d in items.values()),
        )
        other = (
            (mode, q, t, b, 100, flat, peg)
            if release == 80
            else (mode, q, t, b, release, flat, False)
            if peg
            else None
        )
        if other:
            z["contrast"] = summarize(
                [(s, contrast(r, data[other][c, s])) for (c, s), r in items.items()],
                ["both", "in_extra", "out_extra"],
            )
        if mode == "calibrated":
            raw = data["flow", q, t, b, release, flat, peg]
            z["vs_flow"] = summarize(
                [(s, contrast(r, raw[c, s])) for (c, s), r in items.items()],
                ["both", "in_extra", "out_extra"],
            )
        cells.append(z)
    return {"cells": cells, "examples": examples}


def main(folder, source):
    meta = json.loads((folder / "run.json").read_text("utf8"))
    assert meta["plan"] == PLAN
    if meta["stage"] in ("checks", "paired"):
        result = followup(folder)
    elif meta["stage"] in ("replication", "final"):
        result = execution(folder)
    else:
        result = evaluate(folder, source)
    result["meta"] = meta
    (folder / "summary.json").write_text(
        json.dumps(result, indent=2, allow_nan=False) + "\n", "utf8"
    )
    print(folder, len(result.get("cells", [])), len(result.get("quality", [])))


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]) if len(sys.argv) > 2 else None)
