"""Rebuild the local operator study from independent market and clock trials.

All confidence intervals resample whole seed numbers, keeping products,
directions, fees, roles and repeated interventions from a seed together.
"""

import argparse
import json
from collections import defaultdict
from pathlib import Path
from statistics import fmean, median

from ..scenario import CODES, ROOT
from . import main as simulate
from .phase import phase_stats, read_effects, read_natural
from .replay import game, handover_check, time_blocks
from .stats import REASONS, check_scene, interval, records

METHODS = ("ambush", "nudge", "fade", "wait", "push", "follow", "random")


def read_runs(
    directory, methods=("manual", *METHODS), *, anchor="normal", execution="curve"
):
    out = {}
    for data in records(directory):
        code, seed = check_scene(data, anchor, execution)
        starts = {}
        seen = set()
        for row in data["rows"]:
            crowd = row["roles"]["crowd"]
            method = row["roles"]["operator"]
            key = (code, seed, crowd, method)
            if key in out:
                raise ValueError(f"duplicate run {key}")
            if row["open"] != starts.setdefault(crowd, row["open"]):
                raise ValueError(f"inconsistent opening {key}")
            if (
                row["account"]["position"] == 0
                and row["execution"]["lots"] > 0
                and row["net_flat"] != sum(row["execution"]["pnl"])
            ):
                raise ValueError(f"settlement mismatch {key}")
            seen.add((crowd, method))
            out[key] = row
        if seen != {(k, m) for k in (False, True) for m in methods}:
            raise ValueError(f"incomplete methods {code} {seed}")
    ids = {seed for _, seed, _, _ in out}
    if len(out) != len(ids) * len(CODES) * 2 * len(methods):
        raise ValueError("seed panel is not balanced across products")
    return out


def summarize(lines):
    filled = [(s, r) for s, r in lines if r["net_flat"] is not None]
    vals = [r["net_flat"] for _, r in filled]
    traded = sum(r["execution"]["lots"] for _, r in lines)
    direct = {
        key: sum(
            sum(r["behavior"]["against_player"][key]) for _, r in lines if r["behavior"]
        )
        for key in REASONS
    }
    buckets = {
        k: [sum(col) for col in zip(*(r["execution"][k] for _, r in lines))]
        for k in ("entries", "build_orders", "pnl")
    }
    return dict(
        n=len(lines),
        flat=len(filled),
        skipped=sum(not r["account"]["traded"] for _, r in lines),
        residual=sum(r["account"]["position"] != 0 for _, r in lines),
        rejected=sum(r["status"]["rejected"] for _, r in lines),
        mean=fmean(vals) if vals else None,
        median=median(vals) if vals else None,
        low=min(vals, default=None),
        high=max(vals, default=None),
        win=sum(x > 0 for x in vals),
        ci=interval((s, r["net_flat"]) for s, r in filled),
        fees=fmean(r["account"]["fees"] for _, r in lines),
        double_fees=fmean(r["net_flat"] - r["account"]["fees"] for _, r in filled)
        if filled
        else None,
        double_fees_ci=interval(
            (s, r["net_flat"] - r["account"]["fees"]) for s, r in filled
        ),
        drawdown=fmean(r["account"]["drawdown"] for _, r in lines),
        worst_dd=max(r["account"]["drawdown"] for _, r in lines),
        rounds=sum(r["execution"]["exit_trades"] for _, r in lines),
        positive=sum(r["execution"]["win_trades"] for _, r in lines),
        lots=traded,
        passive=sum(r["execution"]["passive"] for _, r in lines),
        added=sum(r["execution"]["added"] for _, r in lines),
        direct=direct,
        **buckets,
    )


def compare(lines):
    trials = [(s, p) for s, r in lines for p in r["pairs"]]
    if not trials:
        return None
    settled = []
    for seed, p in trials:
        q, t = p["quiet"], p["test"]
        side = 1 if p["held"] > 0 else -1
        flow = [
            side * ((a[0] - a[1]) - (b[0] - b[1]))
            for a, b in zip(t["flow10"], q["flow10"])
        ]
        if t["net_flat"] is None or q["net_flat"] is None:
            continue
        settled.append(
            dict(
                seed=seed,
                added=t["added"],
                direction=side,
                quiet=q["net_flat"],
                test=t["net_flat"],
                delta=t["net_flat"] - q["net_flat"],
                price=(t["price10"] - q["price10"]) * side,
                mark=t["marked10"] - q["marked10"],
                fees=t["fees"] - q["fees"],
                **dict(zip(REASONS, flow)),
            )
        )
    if not settled:
        return {"n": len(trials), "flat": 0}
    names = ("added", "quiet", "test", "delta", "price", "mark", "fees", *REASONS)
    means = {key: fmean(r[key] for r in settled) for key in names}
    ci = {
        k: interval((r["seed"], r[k]) for r in settled)
        for k in ("delta", "price", "mark", "chase", "stop", "bank")
    }
    sides = {}
    for sign, name in ((1, "long"), (-1, "short")):
        pairs = [(r["seed"], r["delta"]) for r in settled if r["direction"] == sign]
        sides[name] = {
            "n": len(pairs),
            "mean": fmean(x for _, x in pairs) if pairs else None,
            "ci": interval(pairs),
        }
    diff = [r["delta"] for r in settled]
    return {
        "n": len(trials),
        "flat": len(settled),
        "means": means,
        "sides": sides,
        "ci": ci,
        "win": sum(x > 0 for x in diff),
        "tie": sum(x == 0 for x in diff),
        "median": median(diff),
        "low": min(diff),
        "high": max(diff),
        "avg_win": fmean(x for x in diff if x > 0) if max(diff) > 0 else None,
        "avg_loss": fmean(x for x in diff if x < 0) if min(diff) < 0 else None,
    }


def regimes(rows):
    return {
        "volume": fmean(r["market"]["volume"] / 480 for _, r in rows),
        "span": fmean(r["market"]["range"] / 480 for _, r in rows),
        "change": fmean(r["market"]["movement"] / 480 for _, r in rows),
        "phase": [sum(sum(r["crowd_phase"][j][:6]) for _, r in rows) for j in range(6)],
        "decisions": sum(r["behavior"]["decisions"] for _, r in rows if r["behavior"]),
        "accounts": {
            k: sum(r["behavior"][k] for _, r in rows if r["behavior"])
            for k in (
                "accounts",
                "active",
                "positive_mark",
                "net_mark",
                "gross_inventory",
            )
        },
        "fills": {
            k: sum(sum(r["behavior"]["fills"][k]) for _, r in rows if r["behavior"])
            for k in REASONS
        },
    }


def crowd_accounts(data, code):
    """Gross inventory stays open. Report marked results, including actual fees."""
    results = {}
    for method in ("manual", *METHODS):
        group = [
            (c, s, r["behavior"])
            for (c, s, enabled, m), r in data.items()
            if enabled and method == m and (code == "all" or code == c)
        ]
        count = sum(r["accounts"] for _, _, r in group)
        net = sum(r["net_mark"] for _, _, r in group)
        fees = sum(sum(v) for _, _, r in group for v in r["fills"].values()) / 2
        change = []
        for c, s, r in group:
            idle = data[c, s, True, "manual"]["behavior"]
            if r["accounts"] != idle["accounts"]:
                raise ValueError("different number of accounts after intervention")
            change.append((s, r["net_mark"] - idle["net_mark"]))
        results[method] = {
            "n": len(group),
            "accounts": count,
            "positive": sum(r["positive_mark"] for _, _, r in group),
            "fees": fees / count,
            "per_account": net / count,
            "net": net / len(group),
            "residual": sum(r["gross_inventory"] for _, _, r in group) / len(group),
            "delta": fmean(x for _, x in change),
            "ci": interval(change),
        }
    return results


def panel(data, code, crowd):
    lines = defaultdict(list)
    change = defaultdict(list)
    for (c, s, k, m), r in data.items():
        if (c != code and code != "all") or k != crowd:
            continue
        lines[m].append((s, r))
        if m != "manual":
            on = data[c, s, True, m]["net_flat"]
            off = data[c, s, False, m]["net_flat"]
            if on is not None and off is not None:
                change[m].append((s, on - off))
    return {
        "operators": {m: summarize(lines[m]) for m in METHODS},
        "paired": {m: compare(lines[m]) for m in ("ambush", "wait")},
        "market": regimes(lines["manual"]),
        "crowd": crowd_accounts(data, code) if crowd else None,
        "differences": {
            m: {"mean": fmean(x for _, x in pairs), "ci": interval(pairs)}
            for m, pairs in change.items()
        },
    }


def reserve_control(data, code, crowd):
    """Vary direction selection, holding the distance rule fixed."""
    fixed = {}
    random_side = {}
    for (c, s, k, m), r in data.items():
        if (c != code and code != "all") or k != crowd:
            continue
        (fixed if m == "ambush" else random_side)[c, s] = r
    pairs = [
        (s, r["net_flat"] - random_side[c, s]["net_flat"])
        for (c, s), r in fixed.items()
        if r["net_flat"] is not None and random_side[c, s]["net_flat"] is not None
    ]

    extra = []
    for c, s in fixed:
        fixed_on, random_on, fixed_off, random_off = (
            data[c, s, k, m]["net_flat"]
            for k in (True, False)
            for m in ("ambush", "far_random")
        )
        if None not in (fixed_on, random_on, fixed_off, random_off):
            extra.append((s, (fixed_on - random_on) - (fixed_off - random_off)))

    def details(group):
        result = summarize([(s, r) for (_, s), r in group.items()])
        return {
            k: result[k]
            for k in (
                "n",
                "flat",
                "win",
                "lots",
                "rounds",
                "mean",
                "ci",
                "low",
                "passive",
                "fees",
            )
        }

    return {
        "fixed": details(fixed),
        "random": details(random_side),
        "interaction": {
            "n": len(extra),
            "mean": fmean(v for _, v in extra) if extra else None,
            "ci": interval(extra),
        },
        "n": len(pairs),
        "mean": fmean(v for _, v in pairs) if pairs else None,
        "ci": interval(pairs),
    }


def robustness(directories, main):
    out = defaultdict(dict)
    first = sorted({s for _, s, _, _ in main})[:12]
    for mode in ("normal", "tasks", "live", "close", "shifted", "staggered"):
        if mode == "normal":
            rows = main
        else:
            rows = read_runs(
                directories / mode,
                methods=("manual", "ambush", "nudge"),
                execution="tasks" if mode == "tasks" else "curve",
                anchor=mode if mode != "tasks" else "normal",
            )
        for (c, s, k, m), trial in rows.items():
            if s in first and main[c, s, k, m]["open"] != trial["open"]:
                raise ValueError(f"incompatible opening {c} {s} {k} {mode}")
        for code in (*CODES, "all"):
            for crowd in (False, True):
                sub = [
                    (s, r)
                    for (c, s, k, m), r in rows.items()
                    if k == crowd
                    and (code == c or code == "all")
                    and m == "ambush"
                    and s in first
                ]
                if len(sub) != (60 if code == "all" else 12):
                    raise ValueError(f"incomplete stress sample {code} {mode}")
                settled = [r["net_flat"] for _, r in sub if r["net_flat"] is not None]
                differences = [
                    (s, r["net_flat"] - main[c, s, k, m]["net_flat"])
                    for (c, s, k, m), r in rows.items()
                    if k == crowd
                    and (code == c or code == "all")
                    and m == "ambush"
                    and s in first
                    and r["net_flat"] is not None
                    and main[c, s, k, m]["net_flat"] is not None
                ]
                out[code, crowd][mode] = {
                    "difference": fmean(x for _, x in differences)
                    if differences
                    else None,
                    "difference_ci": interval(differences),
                    "skipped": sum(not r["account"]["traded"] for _, r in sub),
                    "residual": sum(r["account"]["position"] != 0 for _, r in sub),
                    "n": len(sub),
                    "flat": len(settled),
                    "net": fmean(settled) if settled else None,
                    "win": sum(x > 0 for x in settled),
                    "median": median(settled) if settled else None,
                    "ci": interval((s, r["net_flat"]) for s, r in sub),
                }
    return out


def rounded(x):
    if isinstance(x, dict):
        return {k: rounded(v) for k, v in x.items()}
    if isinstance(x, (tuple, list)):
        return [rounded(v) for v in x]
    # Keep guard digits so rounding to hundredths in the UI does not
    # push an average just below a half tick over the threshold.
    return round(x, 6) if isinstance(x, float) else x


def generate(folder):
    data = read_runs(folder / "validation")
    control = ("ambush", "far_random")
    reserve = read_runs(folder / "reserve", methods=control)
    direction = read_runs(folder / "direction", methods=control)
    replay = {key: r for key, r in direction.items() if key[-1] == "ambush"}
    if replay != {
        key: dict(r, pairs=[]) for key, r in data.items() if key[-1] == "ambush"
    }:
        raise ValueError("operator results changed while adding a direction control")
    reserve_seeds = sorted({s for _, s, _, _ in reserve})
    effects, clock_seeds = read_effects(folder)
    align, same = read_effects(folder, alignment=True)
    sizes = {}
    for size in (100, 250):
        small, seeds = read_effects(folder, lots=size)
        if seeds != clock_seeds:
            raise ValueError("unequal sizes panel")
        sizes[size] = small
    if set(reserve_seeds).intersection({s for _, s, _, _ in data}.union(clock_seeds)):
        raise ValueError("reserve control is not independent")
    if same != clock_seeds:
        raise ValueError("clock panels must use the same seeds")
    if set(clock_seeds).intersection(s for _, s, _, _ in data):
        raise ValueError("price tests must be independent of operator validation")
    natural = read_natural(folder / "alignment")
    blocks = time_blocks(folder / "intraday", data)
    stress = robustness(folder, data)
    result = {}
    for code in ("all", *CODES):
        result[code] = {}
        for k in (True, False):
            stats = panel(data, code, k)
            stats["clock"] = phase_stats(effects, code, k)
            stats["alignment"] = phase_stats(align, code, k, alignment=True)
            stats["sizes"] = {
                size: phase_stats(values, code, k, lots=size)["normal"]
                for size, values in sizes.items()
            }
            stats["natural"] = natural[code, k]
            stats["blocks"] = blocks[code, k]
            stats["stress"] = stress[code, k]
            stats["reserve"] = reserve_control(reserve, code, k)
            stats["direction"] = reserve_control(direction, code, k)
            if stats["blocks"]["n"] != stats["operators"]["ambush"]["n"]:
                raise ValueError("missing full replay")
            result[code]["on" if k else "off"] = stats
    return rounded(
        {
            "study": result,
            "example": game(folder / "example"),
            "opening": handover_check(folder),
            "clock_seeds": clock_seeds,
            "reserve_seeds": reserve_seeds,
            "seeds": sorted({s for _, s, _, _ in data}),
        }
    )


def experiment_plan():
    """Holdout was locked before adding far_random. Keep panels separate."""
    common = "--seed 340001 --count 32"
    small = "--seed 340001 --count 12 --operators manual ambush nudge"
    clock = "--seed 350001 --count 12 --probes-only --probe-count 12"
    warm = "--operators ambush --seed 320001 --count 32 --crowd on --trace"
    yield (
        "example",
        "--codes p --seed 111001 --operators manual ambush --crowd on --trace --audit",
    )
    yield "validation", f"{common} --pairs 12 --operators manual {' '.join(METHODS)}"
    yield "intraday", f"{common} --trace --operators ambush"
    yield "transfer", warm
    yield "handover", f"{warm} --handover"
    yield "reserve", "--operators ambush far_random --seed 360001 --count 16"
    yield "direction", f"{common} --operators ambush far_random"
    yield "tasks", f"{small} --execution tasks"
    for anchor in ("live", "close", "shifted", "staggered"):
        yield anchor, f"{small} --anchor {anchor}"
    yield "phase", f"{clock} --seconds 0 10 20 30 40 50"
    yield "phase_mid", f"{clock} --seconds 5 15 25 35 45 55"
    yield "alignment", f"{clock} --alignment --seconds 0 10 20 30 40 50"
    for lots in (100, 250):
        yield f"size_{lots}", f"{clock} --probe-lots {lots} --seconds 0 20 50"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument(
        "--output", type=Path, default=ROOT / "docs/retail-behavior/evidence.js"
    )
    parser.add_argument(
        "--simulate",
        action="store_true",
        help="Build and run all panels in a fresh folder before summarizing",
    )
    parser.add_argument("--workers", type=int, default=3)
    args = parser.parse_args()
    if args.simulate:
        if args.folder.exists() and any(args.folder.iterdir()):
            parser.error("choose a new directory for --simulate")
        for index, (name, command) in enumerate(experiment_plan()):
            opts = ["--out", str(args.folder / name), "--workers", str(args.workers)]
            if index:
                opts.append("--no-build")
            simulate([*opts, *command.split()])
    doc = generate(args.folder)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        "const evidence = "
        + json.dumps(doc, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        + ";\n",
        encoding="utf8",
    )
    print(args.output)


if __name__ == "__main__":
    main()
