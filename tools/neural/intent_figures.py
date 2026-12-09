"""Executed PVC candles and volumes for the four matched policies."""

import gzip
import json
import os
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from intent_run import DEST, SEEDS
from matplotlib.ticker import MaxNLocator, PercentFormatter
from retail_run import windows_build_budget
from waves_figures import BLUE, SHADE, draw, style

NAMES = {
    "original": "原网络",
    "price": "只改心理价位",
    "target": "只改目标仓位",
    "both": "两项并用",
    "mixed_target": "半数目标仓位",
}


def relative(b, anchor):
    b = np.asarray(b, dtype=float).copy()
    b[:, :4] = b[:, :4] / anchor - 1
    return b


def main(folder, confirm=False):
    seed = 93101 if confirm else 92801
    with gzip.open(folder / f"v-{seed}.json.gz") as f:
        d = json.load(f)
    arms = [
        a for a in d["arms"] if not confirm or a["mode"] in ("original", "mixed_target")
    ]
    fig = plt.figure(figsize=(14, 3.3 * len(arms)), layout="constrained")
    layout = fig.add_gridspec(len(arms), 2, width_ratios=(1, 1.65))
    for i, a in enumerate(arms):
        paths = a["paths"]
        idle = np.array(paths[0]["bars"])
        whale = np.array(paths[3]["bars"])
        for j in (0, 1):
            gs = layout[i, j].subgridspec(2, 1, height_ratios=(3.2, 1), hspace=0.03)
            ax = fig.add_subplot(gs[0])
            vol = fig.add_subplot(gs[1], sharex=ax)
            if j:
                anchor = whale[60, 0]
                candles = relative(whale[50:250], anchor)
                start = -10
                width = 2
                for n in range(3):
                    for p in (ax, vol):
                        p.axvspan(50 * n, 50 * n + 30, color=SHADE, alpha=0.6)
                one = np.array(paths[1]["bars"])
                two = np.array(paths[2]["bars"])
                for short, at, col, label in [
                    (one, 110, "#716180", "第一波后不再加买"),
                    (two, 160, BLUE, "第二波后不再加买"),
                ]:
                    end = min(250, len(short))
                    ax.plot(
                        np.arange(at, end) - 59,
                        short[at:end, 3] / anchor - 1,
                        color=col,
                        lw=1.05,
                        ls="--",
                        label=label,
                    )
                if i == 0:
                    ax.legend(fontsize=8, loc="upper left")
                ax.set_title(NAMES[a["mode"]] + "　｜　三次主动买入", loc="left")
            else:
                candles = relative(idle[:60], idle[0, 0])
                start = 0
                width = 1
                ax.set_title(NAMES[a["mode"]] + "　｜　只有散户", loc="left")
            draw(ax, candles, start, width, vol)
            for axis in (ax, vol):
                style(axis)
                axis.set_xlim(start, start + len(candles))
            ax.yaxis.set_major_formatter(PercentFormatter(1, decimals=2))
            ax.yaxis.set_major_locator(MaxNLocator(4))
            vol.yaxis.set_major_locator(MaxNLocator(2))
            vol.set_ylabel("手数")
            ax.set_ylabel("涨跌")
            ax.tick_params(labelbottom=False)
            if i + 1 == len(arms):
                vol.set_xlabel("自第一波开始的分钟数" if j else "观察分钟数")
    fig.suptitle(
        f"PVC · 90,000 户 · 种子 {seed} · 每波目标 11,000 手\n左列为自然行情的一分钟 K 线，右列为两分钟 K 线。浅黄为买入期，成交量蓝色部分为大户。各图纵轴独立。",
        fontsize=14,
    )
    fig.savefig(DEST / ("pvc-confirm.png" if confirm else "pvc-four.png"), dpi=140)
    plt.close(fig)
    if not confirm:
        outcomes(folder)


def outcomes(folder):
    with gzip.open(DEST / "waves.json.gz") as f:
        rows = [
            r
            for r in json.load(f)
            if r["code"] == "v"
            and r["mode"] == "target"
            and r["wave"] == 2
            and r["breakout"]
        ]
    fig = plt.figure(figsize=(13, 6.8), layout="constrained")
    gs = fig.add_gridspec(3, 3, height_ratios=[2.5, 1, 1.8])
    for col, (key, label) in enumerate(
        (("up", "续涨"), ("range", "双向震荡"), ("down", "回落"))
    ):
        group = [r for r in rows if r["outcome"] == key]
        r = min(group, key=lambda r: r["seed"])
        with gzip.open(folder / f"v-{r['seed']}.json.gz") as f:
            arm = next(a for a in json.load(f)["arms"] if a["mode"] == "target")
        bars = np.array(arm["paths"][2]["bars"])
        end = 140
        ax = fig.add_subplot(gs[0, col])
        vol = fig.add_subplot(gs[1, col], sharex=ax)
        draw(ax, relative(bars[end - 34 : end + 40], bars[end - 30, 0]), -34, 1, vol)
        for p in (ax, vol):
            p.axvspan(-30, 0, color=SHADE, alpha=0.55)
            p.axvline(20, color=BLUE, ls=":", lw=1)
            p.set_xlim(-34, 40)
            style(p)
        ax.set_title(f"{label}　{len(group)}/{len(rows)}　·　种子 {r['seed']}")
        ax.yaxis.set_major_formatter(PercentFormatter(1, decimals=2))
        ax.tick_params(labelbottom=False)
        vol.set_xlabel("距第二波停手的分钟数")
        vol.yaxis.set_major_locator(MaxNLocator(2))
        zoom = fig.add_subplot(gs[2, col])
        draw(zoom, relative(bars[end : end + 20], r["end"]), 0, 1)
        zoom.axhline(0, color="#78909c", ls=":", lw=1)
        zoom.set_xlim(0, 20)
        zoom.set_xlabel("停手后分钟数")
        style(zoom)
        zoom.yaxis.set_major_formatter(PercentFormatter(1, decimals=2))
        if col == 0:
            ax.set_ylabel("相对第二波起点")
            vol.set_ylabel("手数")
            zoom.set_ylabel("相对停手价")
    assert all(r["filled"] == 11000 for r in rows)
    fig.suptitle(
        f"PVC · 只改目标仓位 · 第二波买满 11,000 手后停手\n{len(SEEDS)} 条路径中 {len(rows)} 条形成有效突破。每类取首个种子，下排放大随后 20 分钟的实际成交。",
        fontsize=14,
    )
    fig.savefig(DEST / "pvc-outcomes.png", dpi=145)
    plt.close(fig)


if __name__ == "__main__":
    if os.name == "nt":
        windows_build_budget()
    plt.rcParams.update(
        {
            "font.family": "sans-serif",
            "font.sans-serif": ["Microsoft YaHei", "DejaVu Sans"],
            "font.size": 9,
            "axes.unicode_minus": False,
        }
    )
    main(Path(sys.argv[1]), sys.argv[2:] == ["--confirm"])
