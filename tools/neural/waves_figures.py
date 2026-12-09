"""Plot executed OHLCV on individual seeds. Never use cross-seed averaged candles."""

import gzip
import json
import os
import sys
from pathlib import Path

import matplotlib
import numpy as np
from retail_run import windows_build_budget
from waves_run import CODES, DEST

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.collections import LineCollection, PolyCollection
from matplotlib.patches import Patch
from matplotlib.ticker import FuncFormatter, MaxNLocator

NAMES = {"v": "PVC", "l": "聚乙烯", "pp": "聚丙烯", "p": "棕榈油", "bu": "沥青"}
UP, DOWN, FLAT = "#b8423b", "#18765e", "#647480"
SHADE = "#f4dfbd"
BLUE = "#265a84"
PERIOD = 50


def world(folder, code, seed):
    with gzip.open(folder / f"{code}-{seed}.json.gz") as f:
        return json.load(f)


def aggregate(b, width):
    z = b.reshape(-1, width, b.shape[1])
    return np.column_stack(
        [
            z[:, 0, 0],
            z[:, :, 1].max(1),
            z[:, :, 2].min(1),
            z[:, -1, 3],
            z[:, :, 4].sum(1),
            z[:, :, 9].sum(1),
        ]
    )


def draw(ax, b, start, width, volume=None):
    z = aggregate(b, width)
    x = start + np.arange(len(z)) * width + width / 2
    colors = np.where(z[:, 3] > z[:, 0], UP, np.where(z[:, 3] < z[:, 0], DOWN, FLAT))
    ax.add_collection(
        LineCollection(
            [[(t, l), (t, h)] for t, (_, h, l, *_) in zip(x, z, strict=True)],
            colors=colors,
            linewidths=0.9,
        )
    )
    bodies = []
    for t, (o, _, _, c, *_) in zip(x, z, strict=True):
        lo, hi = sorted((o, c))
        bodies.append(
            [
                (t - width * 0.35, lo),
                (t - width * 0.35, hi),
                (t + width * 0.35, hi),
                (t + width * 0.35, lo),
            ]
        )
    ax.add_collection(
        PolyCollection(bodies, facecolors=colors, edgecolors=colors, linewidths=0.7)
    )
    ax.update_datalim([(start, z[:, 2].min()), (start + len(b), z[:, 1].max())])
    ax.autoscale_view()
    if volume is not None:
        volume.bar(x, z[:, 4], width=width * 0.76, color="#a8b7c1")
        volume.bar(x, z[:, 5], width=width * 0.76, color=BLUE)
    return z


def style(ax):
    ax.grid(axis="y", alpha=0.2)
    ax.spines[["top", "right"]].set_visible(False)
    ax.set_axisbelow(True)


def highlight(ax):
    for i in range(5):
        ax.axvspan(PERIOD * i, PERIOD * i + 30, facecolor=SHADE, alpha=0.65, zorder=-2)


def title_labels(ax):
    for i in range(5):
        ax.text(
            15 + PERIOD * i,
            1.013,
            f"第{i + 1}波",
            transform=ax.get_xaxis_transform(),
            ha="center",
            va="bottom",
            fontsize=9,
            color="#805626",
        )


def zoom(b):
    return lambda x, p: f"{(x / b - 1) * 100:+.1f}%"


def detailed(d, code, arm, out):
    i = 1 if arm == "low" else 4
    three, four, five = d["cases"][i : i + 3]
    b = np.asarray(five["bars"])
    fig = plt.figure(figsize=(13.4, 8.9), layout="constrained")
    gs = fig.add_gridspec(3, 5, height_ratios=[2.5, 1, 1.45])
    ax = fig.add_subplot(gs[0, :])
    vol = fig.add_subplot(gs[1, :], sharex=ax)
    start, stop = 40, 410
    draw(ax, b[start:stop], -20, 5, vol)
    for a, at, c, label in [
        (three, 210, "#8465a2", "第三波后停手"),
        (four, 260, "#2d7292", "第四波后停手"),
        (d["cases"][0], 60, "#68736d", "全程无大户"),
    ]:
        z = np.asarray(a["bars"])
        ax.plot(
            np.arange(at, stop) - 60 + 1,
            z[at:stop, 3],
            color=c,
            lw=1.25,
            ls="--",
            label=label,
        )
    for a in (ax, vol):
        highlight(a)
        style(a)
        a.set_xlim(-20, 350)
    title_labels(ax)
    ax.legend(loc="upper left", ncol=3, fontsize=8)
    ax.tick_params(labelbottom=False)
    ax.set_ylabel("模拟成交价")
    vol.set_xlabel("自第一波开始的分钟数")
    vol.yaxis.set_major_formatter(FuncFormatter(lambda v, p: f"{v / 1000:g}"))
    vol.set_ylabel("成交量（千手）")
    vol.legend(
        handles=[
            Patch(color="#a8b7c1", label="全市场成交"),
            Patch(color=BLUE, label="其中大户主动买入"),
        ],
        loc="upper right",
        ncol=2,
        fontsize=8,
    )
    for k in range(5):
        t = 60 + 50 * k
        panel = fig.add_subplot(gs[2, k])
        phase = b[t : t + 50]
        draw(panel, phase, 0, 1)
        panel.axvspan(0, 30, facecolor=SHADE, alpha=0.65, zorder=-2)
        panel.axvline(30, color="#9e856b", ls=":", lw=1)
        panel.yaxis.set_major_formatter(FuncFormatter(zoom(phase[0, 0])))
        panel.yaxis.set_major_locator(MaxNLocator(4))
        panel.set_xlim(0, 50)
        panel.set_xticks([0, 30, 50])
        panel.set_title(f"第{k + 1}波　实买 {phase[:, 9].sum():,} 手", fontsize=10)
        if k == 0:
            panel.set_ylabel("相对本波起点")
            panel.set_xlabel("波内分钟")
        style(panel)
    fig.suptitle(
        f"{NAMES[code]}  ·  每波目标 {five['dose']:,} 手  ·  {d['job']['population']:,} 户  ·  种子 {d['job']['seed']}\n上图为 5 分钟 K 线，末波停买后观察 120 分钟　｜　下排为逐波 1 分钟 K 线，底色为买入期",
        fontsize=14,
    )
    fig.savefig(DEST / out, dpi=145)
    plt.close(fig)


def gallery(folder):
    fig = plt.figure(figsize=(13, 14), layout="constrained")
    grid = fig.add_gridspec(5, 2)
    for row, c in enumerate(CODES):
        d = world(folder, c, 92401)
        for col, idx in enumerate((3, 6)):
            a = d["cases"][idx]
            b = np.asarray(a["bars"])
            gs = grid[row, col].subgridspec(2, 1, height_ratios=[2.4, 1])
            ax = fig.add_subplot(gs[0])
            vol = fig.add_subplot(gs[1], sharex=ax)
            draw(ax, b[40:410], -20, 5, vol)
            for p in (ax, vol):
                highlight(p)
                style(p)
                p.set_xlim(-20, 350)
            ax.tick_params(labelbottom=False)
            ax.yaxis.set_major_formatter(FuncFormatter(zoom(b[60, 0])))
            ax.yaxis.set_major_locator(MaxNLocator(4))
            ax.set_title(f"{NAMES[c]}　每波 {a['dose']:,} 手", fontsize=11, loc="left")
            vol.yaxis.set_major_locator(MaxNLocator(2))
            vol.yaxis.set_major_formatter(
                FuncFormatter(lambda value, _: f"{value / 1000:g}")
            )
            vol.set_xticks([0, 100, 200, 350])
            if row != 4:
                vol.tick_params(labelbottom=False)
            if col == 0:
                vol.set_ylabel("千手", fontsize=8)
            if row == 4:
                vol.set_xlabel("自第一波开始的分钟数")
    fig.suptitle(
        "五品种五轮拉升　｜　5 分钟 K 线与成交量\n同一新种子 92401　·　纵轴为相对第一波起点的涨幅，各图独立刻度　·　浅黄为买入期，蓝色为大户成交",
        fontsize=15,
    )
    fig.savefig(DEST / "five-products.png", dpi=130)
    plt.close(fig)


def cover_figure(original, delayed):
    frame, axes = plt.subplots(
        2,
        2,
        figsize=(12, 5.4),
        height_ratios=[2.6, 1],
        sharex=True,
        sharey="row",
        layout="constrained",
    )
    for j, (case, label) in enumerate(
        [(original, "原市场"), (delayed, "诊断分支 · 停手后暂缓空头强平 20 分钟")]
    ):
        px, vol = axes[:, j]
        b = np.asarray(case["bars"])
        e = np.asarray(case["episode"])
        draw(px, b[280:340], -10, 1)
        x = np.arange(-10, 50) + 0.5
        vol.bar(x, b[280:340, 4], width=0.8, color="#a8b7c1", label="全市场成交")
        vol.bar(x, e[220:280, 8], width=0.8, color=BLUE, label="其中空头强平买入")
        vol.legend(loc="upper right", fontsize=8)
        for a in (px, vol):
            style(a)
            a.axvspan(-10, 0, color=SHADE, alpha=0.65, zorder=-2)
            a.axvline(0, ls=":", color="#805626")
            a.axvline(20, ls=":", color=BLUE)
            a.set_xlim(-10, 50)
        px.axhline(b[289, 3], color="#747979", ls="--", lw=0.9)
        px.set_title(label)
        vol.set_xlabel("相对第五波停买的分钟数")
        if j == 0:
            px.set_ylabel("模拟成交价")
            vol.set_ylabel("成交手数")
    frame.suptitle(
        "PVC · 第五波停手前后的一分钟 K 线　｜　每波目标 11,000 手，种子 92401",
        fontsize=14,
    )
    frame.savefig(DEST / "pvc-cover.png", dpi=145)
    plt.close(frame)


def main(folder):
    plt.rcParams.update(
        {
            "font.family": "sans-serif",
            "font.sans-serif": ["Microsoft YaHei", "DejaVu Sans"],
            "axes.unicode_minus": False,
            "font.size": 9,
        }
    )
    d = world(folder, "v", 92401)
    detailed(d, "v", "low", "pvc-low.png")
    detailed(d, "v", "high", "pvc-high.png")
    gallery(folder)
    diagnostic = folder / "cover-v-92401.json.gz"
    if diagnostic.is_file():
        with gzip.open(diagnostic) as f:
            cover_figure(d["cases"][3], json.load(f))
    with gzip.open(DEST / "paths.json.gz") as f:
        rows = json.load(f)
    reversals = [
        r
        for r in rows
        if r["seed"] >= 92401 and r["wave"] == 5 and r["stop"]["20"]["reverse"]
    ]
    if reversals:
        r = min(
            reversals,
            key=lambda r: (CODES.index(r["code"]), r["arm"] != "low", r["seed"]),
        )
        detailed(
            world(folder, r["code"], r["seed"]), r["code"], r["arm"], "reversal.png"
        )
        print("first fifth-wave reversal", r["code"], r["arm"], r["seed"])


if __name__ == "__main__":
    if os.name == "nt":
        windows_build_budget()
    main(Path(sys.argv[1]))
