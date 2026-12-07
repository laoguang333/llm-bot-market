"""Aggregate every intervention against its own idle branch. Units are simulated lots and price steps."""

import gzip
import itertools
import json
import sys
from collections import defaultdict
from pathlib import Path
from statistics import mean, stdev

from retail_run import MODELS, PLAN, os, windows_build_budget


def price_range(b):
    return max(x["h"] for x in b) - min(x["l"] for x in b)


def center(b):
    return mean(x["c"] for x in b)


def activity(b):
    return sum(x["v"] for x in b)


def amplitude(b):
    return mean(x["h"] - x["l"] for x in b)


def depth(b):
    return sum(sum(x["depth"]) for x in b) / max(1, 2 * sum(x["quotes"] for x in b))


def flow(b, k, j):
    return sum(x[k][j] for x in b)


def metrics(d, case):
    runs = dict(d["runs"])
    pre = d["pre"]
    before = price_range(pre)
    w = runs[case]
    ctrl = runs["concentrated_idle" if case == "concentrated" else "idle"]
    post = w[10:]
    ref = ctrl[10:]
    j = int(case in ("down", "fall"))
    s = 1 - 2 * j
    base = (
        w[8]["c"]
        if case in ("up", "down")
        else w[7]["c"]
        if case == "breakout"
        else pre[-1]["c"]
    )
    move = s * (w[9]["c"] - base)
    impact = s * (w[9]["c"] - ctrl[9]["c"])
    width = max(3, before / 2)
    early = post[:10]
    middle = post[14:45]
    last = post[50:]
    elevated = s * (center(middle) - base)
    drift = abs(center(middle[-15:]) - center(middle[:15]))
    displaced = move >= width and impact > 0
    above = s * (center(middle) - center(ref[14:45])) > 0
    new_box = (
        displaced
        and above
        and elevated >= move / 2
        and drift <= price_range(middle) / 3
    )
    mcenter = center(middle)
    mids = [x["c"] > mcenter for x in middle if x["c"] != mcenter]
    strict_box = new_box and sum(a != b for a, b in itertools.pairwise(mids)) >= 2
    edge = max(s * x["h" if s == 1 else "l"] for x in middle)
    renewed = (
        strict_box
        and s * center(last) > edge
        and s * (center(last) - center(ref[50:])) > 0
    )
    leg = (
        displaced
        and s * (center(last) - w[9]["c"]) >= width
        and s * (center(last) - center(ref[50:])) > 0
    )
    fade = displaced and s * (center(last) - base) <= 0
    # Centered last-price excursions, ignoring the exact middle.
    mid = (max(r["h"] for r in last + post[:50]) + min(r["l"] for r in post)) / 2
    signs = [r["c"] > mid for r in post if r["c"] != mid]
    crossings = sum(a != b for a, b in itertools.pairwise(signs))
    out = {
        "pre": before,
        "drift": pre[-1]["c"] - 10000,
        "abs_drift": abs(pre[-1]["c"] - 10000),
        "order": s * sum(x["whale"] for x in w),
        "move": move,
        "impact": impact,
        "big": move >= 1.5 * amplitude(pre),
        "positive": move > 0,
        "displaced": displaced,
        "box": new_box,
        "leg": leg,
        "fade": fade,
        "box_leg": new_box and leg,
        "strict_box": strict_box,
        "renewed": renewed,
        "mid_delta": price_range(middle) - price_range(ref[14:45]),
        "wider": price_range(middle) > price_range(ref[14:45]),
        "wide_box": new_box and price_range(middle) > price_range(ref[14:45]),
        "strict_wide": strict_box and price_range(middle) > price_range(ref[14:45]),
        "strict_both": strict_box
        and price_range(middle) > max(before, price_range(ref[14:45])),
        "above_pre": price_range(middle) > before,
        "wide_both": new_box
        and price_range(middle) > max(before, price_range(ref[14:45])),
        "middle": price_range(middle),
        "normal": price_range(ref[14:45]),
        "obs60": price_range(post),
        "abs_net": abs(post[-1]["c"] - w[9]["c"]),
        "crossings": crossings,
        "oscillates": crossings >= 2 and price_range(post) >= 3,
        "volume": activity(post),
        "empty": sum(x["v"] == 0 for x in post),
        "book": depth(post),
        "oi": post[-1]["oi"],
        "efficiency": abs(post[-1]["c"] - w[9]["c"]) / max(1, price_range(post)),
        "early": price_range(early),
        "early0": price_range(ref[:10]),
        "first_shift": s * (center(early) - center(ref[:10])),
        "last_shift": s * (center(last) - center(ref[50:])),
        "late_ext": s * (center(last) - w[9]["c"]),
        "active_open": flow(early, "open", j),
        "active_close": flow(early, "close", j),
        "active_loss": flow(early, "loss", j),
        "active_stop": flow(early, "stop", j),
        "impulse_volume": activity(w[:10]) - s * sum(x["whale"] for x in w),
    }
    for name, a, b in [
        ("during", w[:10], ctrl[:10]),
        ("first", post[:1], ref[:1]),
        ("early", early, ref[:10]),
        ("mid", post[10:30], ref[10:30]),
        ("late", post[30:], ref[30:]),
    ]:
        for k in ("open", "close", "loss", "stop", "forced", "first"):
            out[f"{name}_{k}"] = flow(a, k, j) - flow(b, k, j)
        out[f"{name}_netopen"] = (
            out[f"{name}_open"] - flow(a, "open", 1 - j) + flow(b, "open", 1 - j)
        )
        out[f"{name}_range"] = price_range(a) - price_range(b)
        out[f"{name}_volume"] = activity(a) - activity(b)
        out[f"{name}_depth"] = depth(a) - depth(b)
        out[f"{name}_spread"] = sum(x["spread"] for x in a) / max(
            1, sum(x["quotes"] for x in a)
        )
        out[f"{name}_book"] = depth(a)
        out[f"{name}_lots_per_minute"] = activity(a) / len(a)
        out[f"{name}_amp"] = amplitude(a) - amplitude(b)
        out[f"{name}_move"] = s * (a[-1]["c"] - b[-1]["c"])
    out["more_open"] = out["early_open"] > 0
    out["more_close"] = out["early_close"] > 0
    out["more_both"] = out["more_open"] and out["more_close"]
    return out


def read(folder):
    stops = json.loads((folder / "run.json").read_text("utf8"))["stage"] == "stop_check"
    for code in PLAN["products"]:
        with gzip.open(folder / (code + ".jsonl.gz"), "rt", encoding="utf8") as stream:
            for line in stream:
                d = json.loads(line)
                j = d["job"]
                mode = (
                    "guard"
                    if j["guards"]
                    else "loss"
                    if j["loss_only"]
                    else j["variant"]
                )
                if stops:
                    mode = f"stop{j['protection']}"
                yield code, mode, j["seed"], d


def summarize(rows):
    byseed = defaultdict(list)
    for seed, row in rows:
        byseed[seed].append(row)
    m = {"n": len(rows)}
    for k in rows[0][1]:
        vals = [mean(row[k] for row in block) for block in byseed.values()]
        v = mean(row[k] for _, row in rows)
        m[k] = round(v, 5)
        if (
            k
            in (
                "early_open",
                "early_netopen",
                "early_stop",
                "early_loss",
                "early_range",
                "early_close",
                "mid_delta",
                "during_loss",
                "during_open",
                "mid_range",
                "late_range",
                "late_amp",
                "last_shift",
                "early_volume",
                "early_depth",
            )
            and len(vals) > 1
        ):
            sums = [sum(r[k] - v for r in block) for block in byseed.values()]
            h = 1.96 * stdev(sums) * len(vals) ** 0.5 / len(rows)
            m[k + "_ci"] = [round(v - h, 4), round(v + h, 4)]
    for k in (
        "leg",
        "fade",
        "box",
        "strict_box",
        "renewed",
        "box_leg",
        "wide_box",
        "wide_both",
        "strict_wide",
        "strict_both",
        "displaced",
        "big",
        "positive",
        "oscillates",
        "more_open",
        "more_close",
        "more_both",
    ):
        m[k + "_count"] = sum(int(row[k]) for _, row in rows)
    return m


def main(folder):
    meta = json.loads((folder / "run.json").read_text("utf8"))
    group = defaultdict(list)
    quiet = defaultdict(list)
    examples = {}
    for code, mode, seed, d in read(folder):
        for case in (
            "idle",
            "up",
            "down",
            "rise",
            "fall",
            "breakout",
            "retry",
            "concentrated",
        ):
            r = metrics(d, case)
            group[mode, case].append((seed, r))
            if mode == "stop0":
                group[code, case].append((seed, r))
            if case == "breakout":
                quiet[code, mode].append((seed, r))
            if mode == "full":
                group[code, case].append((seed, r))
                if case in ("up", "down") and r["big"]:
                    group["large", case].append((seed, r))
                if case == "rise":
                    for key in (
                        "leg",
                        "fade",
                        "box",
                        "wide_box",
                        "wide_both",
                        "renewed",
                        "strict_box",
                    ):
                        if r[key] and key not in examples:
                            examples[key] = {"product": code, "seed": seed}
    for (code, mode), rows in quiet.items():
        subset = sorted(rows, key=lambda pair: pair[1]["pre"])[: len(rows) // 3]
        group[mode, "quiet"].extend(subset)
    result = defaultdict(dict)
    for (name, case), rows in group.items():
        result[name][case] = summarize(rows)
    report = {
        "meta": meta,
        "summary": result,
        "examples": examples,
        "fit": {
            c: json.loads((MODELS / f"{c}.fit.json").read_text("utf8"))
            for c in PLAN["products"]
        },
    }
    (folder / "summary.json").write_text(json.dumps(report, indent=2) + "\n", "utf8")
    print(examples)


if __name__ == "__main__":
    if os.name == "nt":
        windows_build_budget()
    main(Path(sys.argv[1]))
