"""Aggregate paired branches and draw the preselected PVC seed."""

import argparse
import gzip
import json
from pathlib import Path
from statistics import median

from acceptance_report import natural, reference, strategies
from intent_report import path_rows, resistance, summary
from lines_study import CODES, CONFIRM, ROOT, SEEDS, check
from waves_figures import BLUE, SHADE, draw, np, plt, style

DEST = ROOT / "docs/retail-lines"


def read(folder, mode, code, seed):
    with gzip.open(folder / f"{mode}-{code}-{seed}.json.gz") as f:
        world = json.load(f)
    check(world)
    return world


def compare(folder):
    calibration, reference_bars = (
        reference(20260701, 20260831),
        reference(20260901, 20261030),
    )
    result = {}
    studies = [
        (mode, CODES, seeds)
        for mode in ("two-lines", "budget")
        for seeds in (SEEDS, CONFIRM)
    ]
    studies += [
        ("macd", ["v"], SEEDS),
        ("mirror", ["v"], CONFIRM),
        ("budget-mirror", ["v"], CONFIRM),
        ("neutral", ["v"], CONFIRM),
        ("trade-quote", ["v"], CONFIRM),
    ]
    for mode, codes, seeds in studies:
        groups, rows, products = [], [], {}
        for code in codes:
            worlds = [read(folder, mode, code, s) for s in seeds]
            groups.append(worlds)
            b = np.array([w["paths"][0]["bars"] for w in worlds]).reshape(-1, 60, 13)
            n = natural(b, calibration[code], reference_bars[code], b)
            product_rows = [
                r
                for w in worlds
                for r in path_rows(w, {"mode": mode, "paths": w["paths"]}, code)
            ]
            rows.extend(product_rows)
            products[code] = {
                "natural": n,
                "waves": summary(product_rows),
                "resistance": resistance(product_rows),
                "volume": float(np.median(b[:, :, 4])),
                "warm_end": [w["warm"]["close"][-1] for w in worlds],
                "warm_floor_paths": sum(w["warm"]["floor_minutes"] > 0 for w in worlds),
                "median_fill_fraction": float(
                    np.median([r["filled"] / r["q"] for r in product_rows])
                ),
                "real_volume": float(np.median(reference_bars[code][:, :, 4])),
                "both_sides": float(b[:, :, 5].mean() / 30),
                "minute_range_pct": float(
                    np.median(100 * (b[:, :, 1] - b[:, :, 2]) / b[:, :, 0])
                ),
                "impacts": [summary(product_rows[k::3])["impact"] for k in range(3)],
                "net_medians": {
                    r["rule"]: median(w["rules"][j]["net"] for w in worlds)
                    for j, r in enumerate(worlds[0]["rules"])
                },
            }
        key = ("confirm-" if seeds == CONFIRM else "") + mode
        result[key] = {
            "products": products,
            "by_wave": [summary(rows[k::3]) for k in range(3)],
            "all": summary(rows),
            "resistance": resistance(rows),
        }
        if codes == CODES:
            result[key]["strategies"] = strategies(groups)
    (DEST / "results.json").write_text(
        json.dumps(result, indent=2, allow_nan=False) + "\n", "utf8"
    )


def plot(folder):
    plt.rcParams.update(
        {
            "font.family": "sans-serif",
            "font.sans-serif": ["Microsoft YaHei", "DejaVu Sans"],
            "font.size": 9,
            "axes.unicode_minus": False,
        }
    )
    fig = plt.figure(figsize=(13, 9.6), layout="constrained")
    layout = fig.add_gridspec(3, 2, width_ratios=[1, 1.8])
    seed = SEEDS[0]
    for i, (mode, label) in enumerate(
        [
            ("macd", "原多网络"),
            ("two-lines", "双均线 · 逐次追加"),
            ("budget", "双均线 · 扣除已有同向持仓"),
        ]
    ):
        paths = read(folder, mode, "v", seed)["paths"]
        for j in range(2):
            grid = layout[i, j].subgridspec(2, 1, height_ratios=[3, 1], hspace=0.03)
            ax = fig.add_subplot(grid[0])
            vol = fig.add_subplot(grid[1], sharex=ax)
            bars = np.array(paths[3 if j else 0]["bars"])
            start, end, width = (50, 250, 2) if j else (0, 80, 1)
            if j:
                for k in range(3):
                    for axis in (ax, vol):
                        axis.axvspan(60 + k * 50, 90 + k * 50, color=SHADE)
                for k, color in [(1, "#775e79"), (2, BLUE)]:
                    branch = np.array(paths[k]["bars"])
                    at = 60 + 50 * k
                    stop = min(end, len(branch))
                    ax.plot(
                        np.arange(at, stop) + 0.5,
                        branch[at:stop, 3],
                        ls="--",
                        lw=1,
                        color=color,
                        label=f"第{k}波后持续停手",
                    )
                ax.legend(fontsize=8, loc="best")
            draw(ax, bars[start:end], start, width, vol)
            ax.set_title(
                label + (" · 三波主动买入" if j else " · 散户自由交易"), loc="left"
            )
            for axis in (ax, vol):
                style(axis)
                axis.set_xlim(start, end)
            ax.set_ylabel("模拟价格")
            vol.set_ylabel("成交手数")
            ax.tick_params(labelbottom=False)
            if i == 2:
                vol.set_xlabel("观察开始后的分钟数")
    fig.suptitle(
        f"PVC · 90,000 户 · 种子 {seed} · 每波目标 11,000 手\n"
        "左列为一分钟 K 线，右列为两分钟 K 线。金色区间为大户买入期，深蓝为大户成交量。各图独立纵轴。"
    )
    fig.savefig(DEST / "pvc.png", dpi=135)
    plt.close(fig)

    fig, axes = plt.subplots(1, 2, figsize=(11, 4.4), layout="constrained", sharey=True)
    x = np.arange(len(CONFIRM))
    for ax, variants in zip(
        axes,
        [
            [
                ("two-lines", "两线逐次追加"),
                ("mirror", "开局图形镜像"),
                ("neutral", "方向中性对照"),
            ],
            [
                ("budget", "扣除已有同向持仓"),
                ("budget-mirror", "同一机制，开局图形镜像"),
                ("trade-quote", "逐次追加，限价跟最新成交"),
            ],
        ],
        strict=True,
    ):
        for m, label in variants:
            values = [read(folder, m, "v", s)["warm"]["close"][-1] for s in CONFIRM]
            ax.plot(x, values, marker="o", label=label)
        ax.axhline(10000, color="#555", ls=":", lw=1)
        ax.set_xticks(x, ["片段一", "片段二", "片段三", "片段四"])
        ax.set_yscale("log")
        ax.legend(fontsize=8)
        style(ax)
    axes[0].set_ylabel("3,300 分钟后模拟价格（对数坐标）")
    fig.suptitle(
        "PVC · 散户独立运行 · 四段不同开局历史\n"
        "各组都从 10,000 开始，同一列使用同一随机种子。连线仅用于识别实验组。"
    )
    fig.savefig(DEST / "pvc-starts.png", dpi=135)
    plt.close(fig)

    # First example of each observed outcome, ordered by seed and wave, at the same dose.
    examples = {}
    for seed in CONFIRM:
        world = read(folder, "budget", "v", seed)
        arm = {"mode": "budget", "paths": world["paths"]}
        for row in path_rows(world, arm, "v"):
            if row["breakout"] and row["enough"]:
                examples.setdefault(row["outcome"], (row, world))
    outcomes = [
        (k, name)
        for k, name in [("up", "续涨"), ("range", "双向震荡"), ("down", "回落")]
        if k in examples
    ]
    if outcomes:
        fig = plt.figure(figsize=(4.2 * len(outcomes), 4.3), layout="constrained")
        layout = fig.add_gridspec(2, len(outcomes), height_ratios=[3, 1])
        for j, (k, name) in enumerate(outcomes):
            row, world = examples[k]
            wave = row["wave"]
            b = np.array(world["paths"][wave]["bars"])
            start = 60 + 50 * (wave - 1)
            ax = fig.add_subplot(layout[0, j])
            vol = fig.add_subplot(layout[1, j], sharex=ax)
            for axis in (ax, vol):
                axis.axvspan(-30, 0, color=SHADE)
                style(axis)
            ax.axhline(b[start - 20 : start, 1].max(), color="#777", ls=":", lw=1)
            draw(ax, b[start - 10 : start + 50], -40, 1, vol)
            ax.set_title(f"{name} · 第{wave}波 · 种子{row['seed']}", fontsize=10)
            ax.set_xlim(-40, 20)
            ax.tick_params(labelbottom=False)
            vol.set_xlabel("距停手的分钟数")
            if j == 0:
                ax.set_ylabel("模拟价格")
                vol.set_ylabel("成交手数")
        fig.suptitle(
            "PVC 双均线 · 扣除同向持仓 · 各波实买 11,000 手\n"
            "金色为买入期，灰色虚线为突破前 20 分钟高点。每类取复验中最早的达量案例。"
        )
        fig.savefig(DEST / "pvc-outcomes.png", dpi=135)
        plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    DEST.mkdir(parents=True, exist_ok=True)
    compare(args.folder)
    plot(args.folder)
