"""Replay matched PVC books to separate purchase intensity, prior rallies and retail order flow."""

import argparse
import gzip
import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import median

from distribution_run import BIN, DEST, PANEL, ROOT, build
from retail_run import windows_build_budget

SEEDS = range(92501, 92513)
DURATIONS = (0, 30, 60, 120)


def replay(folder, reference, seed):
    with gzip.open(reference / f"v-{seed}-0.json.gz") as f:
        old = json.load(f)
    job = old["job"].copy()
    dose = job["acceptance"]["distribution"]["dose"]
    job["acceptance"] = {"buy_pace": dose}
    command = [
        BIN,
        ROOT / "models/retail-v5",
        "v",
        ROOT / "models/retail-v3",
        "macd",
        PANEL,
    ]
    process = subprocess.run(
        command,
        input=json.dumps(job) + "\n",
        text=True,
        capture_output=True,
        check=True,
    )
    world = json.loads(process.stdout)
    for state in world["states"]:
        hot = bool(state["prior_dose"])
        assert state["prefix"] == old["prefix" if hot else "idle_prefix"]
        assert [a["minutes"] for a in state["cases"]] == list(DURATIONS)
        for a in state["cases"]:
            bars, flow, duration = a["bars"], a["closes"], a["minutes"]
            assert (
                len(bars) == len(flow) == 150 and bars[0][0] == state["prefix"][-1][3]
            )
            assert len(a["decisions"]) == 150
            assert sum(b[9] for b in bars) <= dose and not any(
                b[9] for b in bars[duration:]
            )
            assert all(
                0 <= b[9] <= b[4]
                and b[2] <= min(b[0], b[3]) <= max(b[0], b[3]) <= b[1]
                and b[9] + b[10] + b[11] + f[0] + f[1] == b[4]
                and f[0] >= f[2]
                and f[1] >= f[3]
                for b, f in zip(bars, flow, strict=True)
            )
            if duration == 0 or (hot and duration == 30):
                ref = old["cases"][int(duration != 0)] if hot else old["idle"]
                assert bars == ref["bars"] + ref["normal"]["bars"]
    with gzip.open(
        folder / f"v-{seed}.json.gz", "wt", encoding="utf8", compresslevel=1
    ) as f:
        json.dump(world, f, separators=(",", ":"))
    return world


def sample(arm, hold, n):
    bars = arm["bars"][:n]
    flows = arm["closes"][:n]
    start = bars[0][0]
    moves = [b[3] - b[0] for b in bars]
    gross = sum(map(abs, moves))
    whale = sum(b[9] for b in bars)
    forced_buy = sum(f[2] for f in flows)
    forced_sell = sum(f[3] for f in flows)
    discretionary_sell = (
        sum(b[11] + f[1] for b, f in zip(bars, flows, strict=True)) - forced_sell
    )
    discretionary_buy = (
        sum(b[10] + f[0] for b, f in zip(bars, flows, strict=True)) - forced_buy
    )
    decisions, changed = arm["decisions"][n - 1]
    return {
        "return_pct": 100 * sum(moves) / start,
        "extra_points_pct": 100 * (bars[-1][3] - hold["bars"][n - 1][3]) / start,
        "efficiency": abs(sum(moves)) / gross if gross else 0,
        "down": sum(m < 0 for m in moves),
        "up": sum(m > 0 for m in moves),
        "flat": sum(m == 0 for m in moves),
        "bought": whale,
        "whale_volume_pct": 100 * whale / sum(b[4] for b in bars),
        "nn_sell": discretionary_sell,
        "nn_buy": discretionary_buy,
        "nn_open_short": sum(b[11] for b in bars),
        "nn_close_long": sum(f[1] for f in flows) - forced_sell,
        "forced_buy": forced_buy,
        "forced_sell": forced_sell,
        "decision_changes_pct": 100 * changed / decisions,
    }


def summarise(worlds):
    groups = {}
    for s, label in enumerate(("quiet", "after_two")):
        groups[label] = {}
        for i, duration in enumerate(DURATIONS):
            samples = {}
            for n in sorted({30, 120, duration} - {0}):
                values = [
                    sample(w["states"][s]["cases"][i], w["states"][s]["cases"][0], n)
                    for w in worlds
                ]
                samples[str(n)] = {k: median(v[k] for v in values) for k in values[0]}
                samples[str(n)]["no_down_paths"] = sum(v["down"] == 0 for v in values)
                samples[str(n)]["full_paths"] = sum(
                    v["bought"] == 11000 for v in values
                )
            groups[label][str(duration)] = samples
    return groups


def figure(world):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    from matplotlib.ticker import MaxNLocator, PercentFormatter
    from waves_figures import draw, style

    plt.rcParams.update(
        {
            "font.family": "sans-serif",
            "font.sans-serif": ["Microsoft YaHei", "DejaVu Sans"],
            "font.size": 9,
            "axes.unicode_minus": False,
        }
    )
    fig, axes = plt.subplots(
        2, 3, figsize=(13.2, 6.8), sharex=True, layout="constrained"
    )
    for row, state in enumerate(world["states"]):
        cases = state["cases"]
        for ax, i in zip(axes[row], (0, 1, 3), strict=True):
            a = cases[i]
            bars = np.asarray(a["bars"][:60])
            n = a["minutes"]
            # Plot actual fills on a relative scale with enough precision for quiet books.
            relative = bars.astype(float)
            relative[:, :4] = bars[:, :4] / bars[0, 0] - 1
            draw(ax, relative, 0, 1)
            if n:
                ax.axvspan(0, min(n, 60), color="#f4dfbd", alpha=0.4, zorder=-2)
                if n < 60:
                    ax.axvline(n, color="#8b7047", lw=1, ls=":")
            ax.set_xlim(0, 60)
            ax.yaxis.set_major_formatter(PercentFormatter(1, decimals=2))
            ax.yaxis.set_major_locator(MaxNLocator(4))
            ax.set_xticks([0, 15, 30, 45, 60])
            style(ax)
            if i == 0:
                ax.set_ylabel(
                    ("此前全程无大户" if row == 0 else "此前已经拉过两波")
                    + "\n距起点涨跌"
                )
            if row == 0:
                ax.set_title(
                    {
                        0: "此后大户停手",
                        1: "11,000 手分 30 分钟买",
                        3: "11,000 手分 120 分钟买",
                    }[i]
                )
            if row == 1:
                ax.set_xlabel("本次观测起点后的分钟数")
    fig.suptitle(
        "PVC 原网络 · 同一种子 92501 · 90,000 户散户\n"
        "每行从同一盘口分出，一分钟成交 K 线。浅黄为买入时段，各图纵轴独立，请对照百分比刻度。",
        fontsize=14,
    )
    fig.savefig(DEST / "pvc-buy-pace.png", dpi=145)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--reference", type=Path, default=ROOT / "runs/retail-distribution-final"
    )
    parser.add_argument("--report-only", action="store_true")
    args = parser.parse_args()
    if args.report_only:
        worlds = []
        for seed in SEEDS:
            with gzip.open(args.output / f"v-{seed}.json.gz") as f:
                worlds.append(json.load(f))
    else:
        budget = build()
        args.output.mkdir(parents=True)
        with ThreadPoolExecutor(min(budget, 4)) as pool:
            worlds = list(
                pool.map(lambda s: replay(args.output, args.reference, s), SEEDS)
            )
    (DEST / "buy-pace.json").write_text(
        json.dumps(summarise(worlds), ensure_ascii=False, indent=2) + "\n", "utf8"
    )
    figure(worlds[0])


if __name__ == "__main__":
    if os.name == "nt":
        windows_build_budget()
    main()
