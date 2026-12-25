"""Render one market at a time, keeping the five order books and time axes distinct."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import NamedTuple

import matplotlib as mpl
import numpy as np

mpl.use("Agg")
import matplotlib.pyplot as plt
from dividend_cycle_figures import (
    BLUE,
    FADE,
    GOLD,
    INK,
    LINE,
    TEAL,
    VIOLET,
    setup,
    short_num,
)
from dividend_five_check import require
from matplotlib.collections import LineCollection, PolyCollection
from matplotlib.ticker import FuncFormatter, MaxNLocator

NAMES = ["S1", "S2", "S3", "S4", "S5"]
GROUPS = ["S1  同持奖励", "S2  同持奖励", "S3  同持扣减", "S4  同持扣减", "S5  独立"]
COLORS = [BLUE, BLUE, VIOLET, VIOLET, TEAL]
UP, DOWN = "#c64137", "#007959"


class Tape(NamedTuple):
    end: np.ndarray
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray
    turnover: np.ndarray
    center: np.ndarray


def load_prices(path):
    raw = json.loads((path / "bars.json").read_bytes())
    require(raw["stocks"] == NAMES and raw["width"] == 5, "five 5-tick series required")
    tapes = []
    for row in raw["bars"]:
        columns = [
            np.fromiter(
                (b[k] for b in row),
                dtype=np.float64 if k == "mean_center" else np.int64,
            )
            for k in (
                "end",
                "open",
                "high",
                "low",
                "close",
                "volume",
                "turnover_cents",
                "mean_center",
            )
        ]
        t = Tape(*columns)
        require(
            (t.volume > 0).all()
            and np.array_equal(t.end, 5 * np.arange(1, len(row) + 1) - 1),
            "incomplete market",
        )
        require(
            (
                (t.low <= np.minimum(t.open, t.close))
                & (np.maximum(t.open, t.close) <= t.high)
            ).all(),
            "ohlc",
        )
        tapes.append(t)
    return tapes


def candles(ax, series, start, stop, width):
    require(
        start % 5 == stop % 5 == width % 5 == 0 and (stop - start) % width == 0,
        "alignment",
    )

    def parts(a):
        return a[start // 5 : stop // 5].reshape(-1, width // 5) / 100

    o = parts(series.open)[:, 0]
    c = parts(series.close)[:, -1]
    hi = parts(series.high).max(axis=1)
    lo = parts(series.low).min(axis=1)
    x = np.arange(start, stop, width) + width / 2 - 0.5
    colors = np.where(c > o, UP, np.where(c < o, DOWN, "#70888b"))
    ax.add_collection(
        LineCollection(
            [[(i, a), (i, b)] for i, a, b in zip(x, lo, hi)],
            colors=colors,
            linewidths=0.68,
        )
    )
    w = width * 0.35
    rects = [
        [(i - w, a), (i + w, a), (i + w, b), (i - w, b)] for i, a, b in zip(x, o, c)
    ]
    ax.add_collection(
        PolyCollection(rects, facecolors=colors, edgecolors=colors, linewidths=0.56)
    )
    span = max(0.01, max(hi) - min(lo))
    ax.set(
        xlim=(start - 1, stop - 1), ylim=(min(lo) - span * 0.09, max(hi) + span * 0.09)
    )


def price_grid(
    tapes,
    seed,
    start,
    dest,
    title="五股同场，只有 S5 的分红中心升至十倍",
    policy="原机制",
):
    setup()
    ticks = int(tapes[0].end[-1]) + 1
    step = ticks // 400
    lo = min(max(0, start - 174), ticks - 500)
    hi = lo + 500
    require(0 <= lo < hi <= ticks and lo % 5 == 0, "detail window")
    fig, axes = plt.subplots(
        5, 3, figsize=(15.8, 10.4), gridspec_kw={"width_ratios": [1.3, 1.18, 0.91]}
    )
    fig.subplots_adjust(
        left=0.102, right=0.974, top=0.821, bottom=0.104, wspace=0.19, hspace=0.63
    )
    fig.text(0.022, 0.93, title, fontsize=21.5, weight="bold", color=INK)
    fig.text(
        0.022,
        0.89,
        f"开局 {seed}　·　{policy}　·　{ticks:,} tick　·　每股初价 12 元　·　单局实际成交，红涨绿跌　·　各行价格刻度独立",
        fontsize=11,
        color=FADE,
    )
    for ax, heading in zip(
        axes[0],
        [
            f"全程价格　每根 {step:,} tick",
            "同一时段放大　每根 5 tick",
            "全程分红中心　千分之一分",
        ],
    ):
        fig.text(
            ax.get_position().x0, 0.845, heading, fontsize=12, weight="bold", color=INK
        )
    for i, (v, (a, b, c)) in enumerate(zip(tapes, axes)):
        y = a.get_position().y0 + a.get_position().height / 2
        fig.text(
            0.023,
            y + 0.022,
            NAMES[i],
            fontsize=17,
            weight="bold",
            color=COLORS[i],
            va="center",
        )
        fig.text(
            0.023,
            y - 0.012,
            GROUPS[i].split()[-1],
            fontsize=9.3,
            color=FADE,
            va="center",
        )
        fig.text(
            0.023,
            y - 0.04,
            ["与 S2", "与 S1", "与 S4", "与 S3", "十倍"][i],
            fontsize=8.7,
            color=COLORS[i],
            va="center",
        )
        candles(a, v, 0, ticks, step)
        a.axvline(start, color=GOLD, alpha=0.95, lw=1.05, ls=(0, (3, 2)))
        a.text(
            0.015,
            0.94,
            f"收 {v.close[-1] / 100:.2f} 元",
            transform=a.transAxes,
            va="top",
            weight="bold",
            fontsize=9.7,
        )
        candles(b, v, lo, hi, 5)
        b.axvspan(start, start + 30, color="#f3ca79", alpha=0.42, zorder=-1)
        x1, x2 = v.close[start // 5] / 100, v.close[(start + 30) // 5] / 100
        change = x2 / x1 - 1
        b.text(
            0.008,
            1.055,
            f"{x1:.2f} → {x2:.2f} 元　{change:+.2%}",
            transform=b.transAxes,
            fontsize=9.4,
            weight="bold",
            color=UP if change > 0 else DOWN,
        )
        # Keep the real turning points even when many regime segments share pixels.
        c.plot(v.end, v.center, color=COLORS[i], lw=0.52, alpha=0.98)
        c.axhline(25, lw=0.65, color=FADE, ls="--")
        c.axvline(start, color=GOLD, lw=1.05, ls=(0, (3, 2)))
        c.text(
            0.008,
            1.05,
            f"25 → {v.center[-1]:.2f}",
            transform=c.transAxes,
            fontsize=9.5,
            color=COLORS[i],
            weight="bold",
        )
        c.set_xlim(0, ticks)
        c.set_ylim((-22, 300) if i == 4 else (-21, 71))
        c.set_yticks([0, 125, 250] if i == 4 else [0, 25, 50])
        for ax in (a, b, c):
            ax.grid(axis="y", alpha=0.78)
            ax.spines["left"].set_visible(False)
            ax.tick_params(labelsize=8.5, labelbottom=i == 4)
            if ax != c:
                ax.yaxis.set_major_locator(MaxNLocator(3))
            if ax == b:
                ax.set_xticks(np.arange(lo + 49, hi, 100))
                ax.xaxis.set_major_formatter(FuncFormatter(lambda x, _: f"{x:,.0f}"))
            else:
                ax.set_xticks(np.linspace(0, ticks, 6))
                ax.xaxis.set_major_formatter(FuncFormatter(short_num))
        if i != 4:
            fig.add_artist(
                plt.Line2D(
                    [0.022, 0.976],
                    [a.get_position().y0 - 0.028] * 2,
                    color=LINE,
                    lw=0.63,
                    transform=fig.transFigure,
                )
            )
    fig.text(
        0.022,
        0.044,
        f"金色虚线定位到第 {start:,} 期。中列浅金区域对应第 {start:,} 至 {start + 30:,} 期，涨跌按两端收盘价计算。",
        color=INK,
        fontsize=10.1,
    )
    fig.text(
        0.022,
        0.019,
        "左列为实际开高低收，右列按每 5 tick 末期的真实中心绘制。每个点只代表本局，分红中心不等于每个持有人的实收。",
        color=FADE,
        fontsize=9.5,
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(dest, dpi=145)
    plt.close(fig)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--start", type=int, default=188624)
    a = p.parse_args()
    j = json.loads((a.source / "summary.json").read_bytes())
    price_grid(load_prices(a.source), j["seed"], a.start, a.out)
