"""One path comparison for the historical S1 case, using only simulated prints."""

import argparse
import json
from pathlib import Path

import numpy as np

from script.dividend.analysis.liquidity import ROOT, require
from script.dividend.replay.macd_plot import BLUE, GOLD, INK, TEAL, candles_on, plt


def paths(folder):
    group = folder / "long-history-run"
    require((group / "verified.json").is_file(), "unverified S1 branches")
    original = held = None
    with (group / "results.jsonl").open(encoding="utf-8") as file:
        for line in file:
            row = json.loads(line)
            p = row["plan"]
            if p["style"] == "control":
                original = np.array(row["bars"])
            if p["style"] == "even" and p["cap"] == 1600 and not p["lag"] and not p["cover"]:
                require(row["sold"] == 1600 and row["bought"] == 0, "wrong trial")
                held = np.array(row["bars"])
    require(original is not None and held is not None, "missing comparison")
    require(
        (original[:, 1].max(), held[:, 1].max(), held[:32, 2].min()) == (3540, 3603, 2706),
        "unexpected path",
    )
    return original, held


def axes(fig, box, n, ticks):
    ax = fig.add_axes(box)
    ax.set_xlim(-1, n)
    ax.set_xticks([max(i / 5 - 1, -1) for i in ticks], ticks)
    ax.set_axisbelow(True)
    ax.grid(axis="y", color="#e0e6ec", lw=0.7)
    ax.tick_params(length=0, labelsize=10, pad=5)
    return ax


def label(ax, xy, text, offset, color):
    ax.annotate(
        text,
        xy=xy,
        xytext=offset,
        textcoords="offset points",
        ha="center",
        color=color,
        fontsize=11,
        fontweight="bold",
        arrowprops={"arrowstyle": "-", "color": color, "lw": 0.8},
    )


def plot(folder, output):
    original, held = paths(folder)
    fig = plt.figure(figsize=(13, 7.85), facecolor="white")
    fig.text(0.055, 0.932, "S1  卖出 1,600 股后停手，股价仍然回升", size=21, weight="bold")
    fig.text(
        0.055,
        0.882,
        "五股模拟  /  T433974 确认  /  每根 K 线 5 个开市 tick  /  横轴为确认后经过的开市 tick",
        size=11,
        color="#4b6274",
    )
    fig.text(0.945, 0.932, "80 tick 卖完，此后不回补", ha="right", size=12, color=GOLD)

    ax = axes(fig, [0.066, 0.50, 0.88, 0.31], 64, [])
    candles_on(ax, held[:64])
    ax.set_xticks([n - 1 for n in range(0, 65, 8)], range(0, 321, 40))
    ax.set_ylim(26.55, 31.9)
    ax.set_yticks([27, 28, 29, 30, 31])
    ax.axvspan(-1, 15, color="#fff1d5", alpha=0.70, zorder=-1)
    ax.axhspan(27.51, 27.66, color="#92b9d3", alpha=0.35, zorder=-1)
    ax.text(62.5, 27.37, "原中枢 27.51–27.66", ha="right", va="top", color=BLUE, size=10)
    ax.plot(range(64), original[:64, 3] / 100, lw=1.9, c=BLUE, alpha=0.95)
    ax.text(0, 31.35, "实验卖出期", color=GOLD, weight="bold", size=11)
    ax.axhline(28.76, color="#647d8f", ls=(0, (4, 4)), lw=1.0)
    ax.text(62.5, 28.46, "第二个高点 28.76", ha="right", size=10, color=INK)
    ax.text(0, 1.035, "前 320 tick 的股价（元）", transform=ax.transAxes, size=13, weight="bold")
    ax.text(0.69, 1.035, "蓝线为原局收盘价", transform=ax.transAxes, size=11, color=BLUE)
    ax.text(1, 1.035, "红绿 K 线为实验分支", transform=ax.transAxes, size=11, ha="right", color=INK)
    k = int(held[:32, 2].argmin())
    label(ax, (k, 27.06), "低点 27.06", (66, -3), TEAL)
    ax.axvline(31, ymax=0.74, color="#6b7c89", lw=0.8, ls=":")
    ax.text(31, 31.3, "观察点", size=10, ha="center", color=INK)
    ax.text(31, 30.76, "末 4 根平均收盘价 28.15", size=10, ha="center", color=INK)

    fig.text(0.066, 0.387, "三家原有大户累计净买入（股）", size=13, weight="bold")
    fig.text(0.54, 0.387, "跟踪至第 1,600 tick（元）", size=13, weight="bold")
    fig.text(0.885, 0.387, "原局", color=BLUE, size=11, ha="right")
    fig.text(0.945, 0.387, "卖出后", color=GOLD, size=11, ha="right")
    funds = axes(fig, [0.066, 0.106, 0.39, 0.24], 32, [0, 40, 80, 120, 160])
    funds.set_ylim(-80, 2520)
    funds.set_yticks([0, 500, 1000, 1500, 2000])
    funds.axvspan(-1, 15, color="#fff1d5", alpha=0.7, zorder=-1)
    price = axes(fig, [0.54, 0.106, 0.406, 0.24], 320, [0, 400, 800, 1200, 1600])
    price.set_ylim(26.1, 38.4)
    price.set_yticks([27, 30, 33, 36])
    for data, color in ((original, BLUE), (held, GOLD)):
        net = data[:32, 5:8].sum(axis=1).cumsum()
        funds.plot(np.arange(-1, 32), np.r_[0, net], lw=2, c=color)
        funds.text(30, net[-1] + 140, f"{net[-1]:,}", ha="right", size=11, weight="bold", color=color)
        price.plot(data[:, 3] / 100, lw=1.4, c=color)
        k = int(data[:, 1].argmax())
        high = data[k, 1] / 100
        price.scatter([k], [high], s=15, color=color)
        label(price, (k, high), f"{high:.2f}", (-37 if color == BLUE else 24, 13), color)
    fig.text(
        0.066,
        0.028,
        "下两图均以蓝色表示原局，棕色表示实验分支。右图画收盘价，标注最高成交价。",
        size=10,
        color="#4b6274",
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output, dpi=145, facecolor="white")
    plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, default=ROOT / "sell-study")
    args = parser.parse_args()
    plot(args.folder, args.folder / "s1.png")
