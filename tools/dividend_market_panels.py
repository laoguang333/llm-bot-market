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
    draw_ohlc(ax, x, o, c, hi, lo, width)
    ax.set_xlim(start - 1, stop - 1)


def draw_ohlc(ax, x, o, c, hi, lo, width):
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
    ax.set_ylim(min(lo) - span * 0.09, max(hi) + span * 0.09)


def price_grid(
    tapes,
    seed,
    start,
    dest,
    title="五股同场，只有 S5 的分红中心升至十倍",
    policy="原机制",
    scale=1000,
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
            f"全程分红中心　1/{scale} 分",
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


def session_grid(source, summary, start, dest):
    """Draw real daily OHLC. Align all five books at a single reopening."""
    from dividend_five_check import centers, read

    data = read(source / "sessions.json")
    require(data["stocks"] == NAMES, "five stocks required")
    series = data["bars"]
    days = len(series[0])
    period, closed = data["period"], data["closed"]
    require(days and all(len(s) == days for s in series), "empty or unequal sessions")
    if start is None:

        def size(day):
            return (
                abs(day["range_gap"] or 0) / (day["previous_close"] or 1),
                abs(day["gap_bps"] or 0),
            )

        focus = max(range(days), key=lambda j: max(size(s[j]) for s in series))
    else:
        require(0 <= start < summary["ticks"], "tick outside this run")
        focus = start // period
    levels, _ = centers(summary, read(source / "regimes.json"), [])
    lo = max(0, min(focus - 12, days - 29))
    hi = min(days, lo + 29)
    day_no = focus + 1
    x = np.arange(1, days + 1)
    setup()
    fig, axes = plt.subplots(
        5, 3, figsize=(15.8, 10.2), gridspec_kw={"width_ratios": [1.45, 1.04, 1.0]}
    )
    fig.subplots_adjust(
        left=0.098, right=0.977, top=0.814, bottom=0.095, wspace=0.19, hspace=0.61
    )
    fig.text(
        0.024, 0.937, f"五股分时交易　{days:,} 个交易日", weight="bold", fontsize=21
    )
    fig.text(
        0.024,
        0.895,
        f"开局 {summary['seed']}　·　{summary['roster']['initial']:,} 户　·　每日 {period - closed:,} 期连续撮合，休市 {closed:,} 期　·　红涨绿跌，各行纵轴分别缩放",
        color=FADE,
        fontsize=11,
    )
    for ax, heading in zip(
        axes[0],
        [
            "全程日 K 线（元）",
            f"第 {day_no} 日前后（元）",
            "收市分红中心折算（元／股／日）",
        ],
    ):
        fig.text(ax.get_position().x0, 0.85, heading, weight="bold", fontsize=12)
    for i, (rows, (a, b, c)) in enumerate(zip(series, axes, strict=True)):
        box = a.get_position()
        y = (box.y0 + box.y1) / 2
        fig.text(
            0.024, y + 0.008, NAMES[i], fontsize=17, weight="bold", color=COLORS[i]
        )
        latest = next((r["close"] for r in reversed(rows) if r["close"]), None)
        fig.text(
            0.024,
            y - 0.019,
            f"{latest / 100:.2f} 元" if latest else "无成交",
            fontsize=9,
            color=FADE,
        )
        for ax, left, right in [(a, 0, days), (b, lo, hi)]:
            valid = [j for j in range(left, right) if rows[j]["open"] is not None]
            if valid:
                price = (
                    np.array(
                        [
                            [rows[j][key] for j in valid]
                            for key in ("open", "close", "high", "low")
                        ]
                    )
                    / 100
                )
                draw_ohlc(ax, x[valid], *price, 1)
            ax.set_xlim(left + 0.5, right + 0.5)
        selected = rows[focus]
        change = selected["gap_bps"]
        if change is not None:
            daily_return = 100 * (selected["close"] / selected["previous_close"] - 1)
            for xpos, label, rate in [
                (0.005, "开盘", change / 100),
                (0.31, "收盘", daily_return),
            ]:
                b.text(
                    xpos,
                    1.04,
                    f"{label} {rate:+.2f}%",
                    transform=b.transAxes,
                    weight="bold",
                    fontsize=9.4,
                    color=UP if rate > 0 else DOWN if rate < 0 else FADE,
                )
            if selected["range_gap"]:
                b.text(
                    0.995,
                    1.04,
                    f"全天缺口 {selected['range_gap'] / 100:+.2f} 元",
                    transform=b.transAxes,
                    ha="right",
                    color=GOLD,
                    weight="bold",
                    fontsize=9.4,
                )
            b.scatter(
                [day_no],
                [selected["open"] / 100],
                s=28,
                color=GOLD,
                edgecolors="white",
                linewidths=0.7,
                zorder=4,
            )
        b.axvspan(day_no - 0.5, day_no + 0.5, color=GOLD, alpha=0.17, zorder=-1)
        daily = period / (100 * summary["scale"])
        level = levels[i, [r["end"] - 1 for r in rows]] * daily
        c.text(
            0.005,
            1.04,
            f"开局 {summary['settings']['centers'][i] * daily:.3f}　→　第 {days} 日收市 {level[-1]:.3f}",
            transform=c.transAxes,
            fontsize=9.4,
            weight="bold",
            color=COLORS[i],
        )
        c.plot(x, level, color=COLORS[i], linewidth=0.85)
        c.axhline(0, color=FADE, alpha=0.7, linestyle="--", lw=0.7)
        c.set_xlim(0.5, days + 0.5)
        for ax in (a, c):
            ax.axvline(day_no, color=GOLD, ls="--", lw=1.0)
        for ax in (a, b, c):
            ax.grid(axis="y")
            ax.yaxis.set_major_locator(MaxNLocator(3))
            ax.xaxis.set_major_locator(MaxNLocator(6, integer=True))
            ax.tick_params(labelsize=8.5, labelbottom=i == 4)
    fig.text(
        0.024,
        0.039,
        f"金色标记对齐第 {day_no} 日，圆点为当天首笔成交。开盘和收盘涨跌幅均相对前一日收盘价计算。空日不补价。",
        fontsize=10,
    )
    fig.text(
        0.024,
        0.014,
        "横轴为交易日序号。右图以每日收市中心乘以全天期数，含休市期。每户实际分红取决于逐期资格、个人样本、持仓与股票组合。",
        color=FADE,
        fontsize=9.5,
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(dest, dpi=140)
    plt.close(fig)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument(
        "--start",
        type=int,
        help="tick to magnify, defaults to the widest full-day gap for sessions",
    )
    a = p.parse_args()
    j = json.loads((a.source / "summary.json").read_bytes())
    if "sessions" in j:
        session_grid(a.source, j, a.start, a.out)
    else:
        price_grid(
            load_prices(a.source),
            j["seed"],
            188624 if a.start is None else a.start,
            a.out,
            scale=j["scale"],
        )
