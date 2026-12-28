"""Redraw the V4 S1 counterfactuals from the compact CSVs beside the episode."""

import csv
from collections import defaultdict

import numpy as np

from script.dividend.analysis.liquidity import require
from script.dividend.replay.macd_plot import BLUE, GOLD, INK, RED, TEAL, plt, style
from script.dividend.analysis.episodes.s1_episode import DEST
from script.dividend.replay.s1_episode_plot import GREY, PURPLE
from script.dividend.analysis.episodes.s1_evolution import ANCHOR, CLOSE, FIRST, NEXT, SECOND, later

TITLE = ("原局", "只停大户", "只停轮动组", "两组同时停")


def curves(path):
    paths = defaultdict(list)
    with path.open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            off = int(row["offset"])
            require(int(row["tick"]) == later(ANCHOR, off), "calendar mismatch")
            o, h, l, c, v, buy, sell = [
                int(row[k])
                for k in ("open", "high", "low", "close", "volume", "active_buy", "active_sell")
            ]
            require(v == buy + sell and min(sell, buy) >= 0, "turnover")
            require((0 < l <= min(o, c) <= max(o, c) <= h) if v else not any((o, h, l, c)), "OHLC")
            paths[row["path"]].append([off, o, h, l, c, v, buy, sell])
    return {k: np.asarray(v) for k, v in paths.items()}


def bars_on(ax, part):
    traded = part[part[:, 5] > 0]
    x = traded[:, 0]
    o, h, l, c = traded[:, 1:5].T / 100
    colors = np.where(c >= o, RED, TEAL)
    ax.vlines(x, l, h, colors=colors, lw=1.1)
    ax.bar(x, np.maximum(abs(c - o), 0.005), bottom=np.minimum(o, c), width=0.68, color=colors, lw=0)
    style(ax, len(part))
    ax.set_xlim(part[0, 0] - 0.6, part[-1, 0] + 0.6)


def pullback_chart(folder):
    paths = curves(folder / "pullbacks.csv")
    fig = plt.figure(figsize=(15.5, 10.6), facecolor="white")
    fig.text(0.047, 0.942, "S1    两次回踩，哪一组买单能守住中枢上沿？", weight="bold", size=22)
    fig.text(
        0.952,
        0.944,
        "五股同场    /    1 tick K 线    /    价格单位为元",
        ha="right",
        size=11,
        color=GREY,
    )
    fig.text(
        0.048,
        0.900,
        "只暂停 S1 新买单，原有挂单可以成交，卖出和撤单照常。竖虚线后恢复下单，右下角标记暂停期内的低点。",
        size=12,
        color=GREY,
    )
    lefts = (0.153, 0.585)
    for j, (names, begin, pause, length, zone, yticks, ylim, color, shade) in enumerate(
        [
            (
                FIRST,
                0,
                9,
                20,
                (24.07, 24.23),
                [23.80, 24.07, 24.23, 24.48],
                (23.74, 24.59),
                GOLD,
                "#fff1d8",
            ),
            (
                SECOND,
                50,
                14,
                25,
                (24.10, 24.48),
                [24.10, 24.48, 24.68, 24.84],
                (24.02, 25.02),
                BLUE,
                "#e9f3ff",
            ),
        ]
    ):
        left = lefts[j]
        heading = ("首次回踩   24.48 元后，暂停 9 tick", "再次回踩   24.84 元后，暂停 14 tick")[j]
        fig.text(left, 0.837, heading, size=14, weight="bold")
        fig.text(
            left,
            0.806,
            ("反弹小中枢   24.07～24.23", "原下跌中枢   24.10～24.48")[j],
            color=color,
            size=11,
            weight="bold",
        )
        for k, name in enumerate(names):
            part = paths[name]
            part = part[(part[:, 0] > begin) & (part[:, 0] <= begin + length)]
            require(
                np.array_equal(part[:, 0], np.arange(begin + 1, begin + length + 1)), "incomplete window"
            )
            bottom = 0.636 - k * 0.178
            ax = fig.add_axes([left, bottom, 0.365, 0.15])
            bars_on(ax, part)
            ax.set_ylim(*ylim)
            ax.set_yticks(yticks, [f"{p:.2f}" for p in yticks])
            ax.axhspan(*zone, color=shade, zorder=0, lw=0)
            ax.axhline(zone[1], color=color, ls=":", lw=1.1)
            ax.axvline(begin + pause + 0.5, color=GREY, alpha=0.85, ls="--", lw=0.98)
            if k == 3:
                steps = ([1, 5, 9, 15, 20], [51, 55, 60, 64, 70, 75])[j]
                ax.set_xticks(steps, [f"+{x}" for x in steps])
            early = part[:pause]
            low = early[early[:, 5] > 0, 3].min() / 100
            flag = color if low <= zone[1] else INK
            ax.text(
                begin + length + 0.05,
                ylim[0] + 0.035,
                f"低点  {low:.2f}",
                color=flag,
                weight="bold",
                fontsize=11,
                va="bottom",
                ha="right",
                bbox={"fc": "white", "ec": "none", "alpha": 0.93, "pad": 1},
            )
            if not j:
                fig.text(0.045, bottom + 0.082, TITLE[k], size=13, weight="bold", ha="left")
                fig.text(0.045, bottom + 0.050, f"成交 {early[:, 5].sum():,} 股", size=10, color=GREY)
            if j == 0 and k == 3:
                lo = part[:, 3].copy()
                lo[part[:, 5] == 0] = 9999
                px = lo.argmin()
                ax.annotate(
                    f"{lo[px] / 100:.2f}",
                    xy=(part[px, 0], lo[px] / 100),
                    xytext=(7, 23.82),
                    ha="right",
                    fontsize=10,
                    weight="bold",
                    color=GREY,
                    arrowprops={"arrowstyle": "-", "color": GREY, "lw": 0.8},
                )
    fig.text(
        0.047,
        0.033,
        "右图从原局独立分支。横轴从 T438477 收完起计，左侧成交量只统计首次回踩的前 9 tick。原局虚线标出同期截止点。",
        size=11,
        color=GREY,
    )
    fig.savefig(folder / "evolution.png", dpi=135, facecolor="white")
    plt.close(fig)


COLORS = (TEAL, BLUE, PURPLE, "#7b6958")
NAMES = ("两组都恢复", "只恢复大户", "只恢复轮动组", "两组继续停买")


def end_tags(ax, marks, end, low, high):
    """Separate close labels without moving the actual trades."""
    heights = {}
    gap = (high - low) * 0.088
    bottom = low + gap * 0.4
    for k in np.argsort(marks):
        heights[k] = max(marks[k], bottom)
        bottom = heights[k] + gap
    top = high - gap * 0.4
    for k in reversed(heights):
        heights[k] = min(heights[k], top)
        top = heights[k] - gap
    for j, (name, c, mark) in enumerate(zip(NAMES, COLORS, marks, strict=True)):
        ax.scatter(end, mark, s=28, color=c, clip_on=False, zorder=4)
        ax.annotate(
            f"{name}    {mark:.2f}",
            xy=(end, mark),
            xytext=(end * 1.036, heights[j]),
            weight="bold",
            va="center",
            ha="left",
            fontsize=11.5,
            color=c,
            arrowprops={"arrowstyle": "-", "lw": 1, "color": c},
            annotation_clip=False,
        )


def restart_chart(folder):
    paths = curves(folder / "restart-bars.csv")
    with (folder / "restart.csv").open(encoding="utf-8") as src:
        info = {r["name"]: r for r in csv.DictReader(src)}
    fig = plt.figure(figsize=(15.5, 10.15), facecolor="white")
    fig.text(0.055, 0.94, "S1    跌破前低后，谁回到买方才能收复 26.07？", weight="bold", size=22)
    fig.text(
        0.95, 0.943, "五股同场    /    5 tick 收盘价    /    单位为元", color=GREY, ha="right", size=11
    )
    fig.text(
        0.056,
        0.893,
        "每次从相同的盘口和账户出发，只调整两组恢复提交 S1 买单的时间。下图延续上图两组都停买至收盘的路径。",
        size=12,
        color=GREY,
    )
    for j, labels in enumerate(
        [
            ("both_50", "funds_back_50", "rotation_back_50", "both_482"),
            ("both_482", "funds_back_482", "rotation_back_482", "both_1442"),
        ]
    ):
        end = (CLOSE, NEXT - CLOSE)[j]
        left = (0, CLOSE)[j]
        split = (50, 0)[j]
        bottom = (0.547, 0.105)[j]
        start = int(info["both_50"]["mark_1_50"] if j == 0 else info["both_482"]["close_day"]) / 100
        header = (
            f"当天    两组先停买 50 tick，在 {start:.2f} 元分开恢复",
            f"次日    从前收 {start:.2f} 元出发，开盘时分开恢复",
        )[j]
        fig.text(0.056, bottom + 0.287, header, size=14, weight="bold")
        fig.text(
            0.81,
            bottom + 0.287,
            ("T438477 后的交易 tick", "次日开盘后的交易 tick")[j],
            size=11,
            color=GREY,
            ha="right",
        )
        ax = fig.add_axes([0.062, bottom, 0.747, 0.259])
        style(ax, end)
        ax.set_xlim(0, end)
        curves_here = []
        for label in labels:
            a = paths[label]
            require(np.array_equal(a[:, 0], np.arange(2, NEXT + 1, 5)), "missing 5-tick bars")
            part = a[(a[:, 0] > left + split) & (a[:, 0] <= left + end)]
            x = part[:, 0] - left
            y = np.where(part[:, 5] > 0, part[:, 4] / 100, np.nan)
            require(y[-1] == int(info[label][("close_day", "close_next")[j]]) / 100, "day close")
            curves_here.append((np.r_[split, x], np.r_[start, y]))
        prices = np.concatenate([y for _, y in curves_here])
        low = np.floor(min(np.nanmin(prices) - 0.3, 23.15) * 2) / 2
        high = np.ceil(max(np.nanmax(prices) + 0.3, 26.52) * 2) / 2
        ax.set_ylim(low, high)
        ax.set_yticks(np.arange(np.ceil(low), high + 0.01, 1 if high - low < 9 else 2))
        for level, label in ((26.07, "前高"), (23.58, "前低")):
            ax.axhline(level, color=GREY, alpha=0.8, ls="--", lw=0.95, zorder=0)
            ax.text(
                (0.63 if not j and level == 23.58 else 0.014) * end,
                level + 0.018 * (high - low),
                f"{label} {level:.2f}",
                size=10,
                color=GREY,
                weight="bold",
                bbox={"fc": "white", "ec": "none", "pad": 1, "alpha": 0.91},
                zorder=5,
            )
        if not j:
            a = paths["both_50"]
            part = a[a[:, 0] <= split]
            ax.axvspan(0, split, fc="#eff4f7", lw=0, zorder=0)
            ax.plot(
                np.r_[0, part[:, 0], split], np.r_[24.44, part[:, 4] / 100, start], lw=1.9, color=INK
            )
            ax.axvline(split, color=INK, lw=0.8, ls=":")
            steps = [0, 50, 100, 200, 300, 400, CLOSE]
        else:
            steps = [0, 120, 240, 360, 480, 600, 720, 840, 960]
        ax.set_xticks(steps, [str(i) for i in steps])
        for k, (x, y) in reversed(list(enumerate(curves_here))):
            ax.plot(x, y, lw=2 if k == 0 else 1.6, color=COLORS[k])
        # These labels explicitly show intrabar extremes, not plotted closes.
        rot = paths[labels[2]]
        part = rot[(rot[:, 0] > left + split) & (rot[:, 0] <= left + end)]
        peak = part[part[:, 2].argmax()]
        x, y = peak[0] - left, peak[2] / 100
        ax.scatter(x, y, color=PURPLE, s=18, zorder=6)
        ax.annotate(
            f"轮动组单独恢复  最高 {y:.2f}",
            xy=(x, y),
            xytext=(x + end * 0.045, y + (high - low) * 0.072),
            va="bottom",
            size=10,
            color=PURPLE,
            weight="bold",
            arrowprops={"arrowstyle": "-", "color": PURPLE, "lw": 0.8},
            bbox={"fc": "white", "ec": "none", "alpha": 0.94, "pad": 1.2},
        )
        if not j:
            low_mark = int(info["both_50"]["low_1_50"]) / 100
            low_bar = a[(a[:, 0] <= split) & (a[:, 3] == round(low_mark * 100))][0]
            ax.scatter(low_bar[0], low_mark, color=GREY, s=18, zorder=6)
            ax.annotate(
                f"最低 {low_mark:.2f}",
                xy=(low_bar[0], low_mark),
                xytext=(25, 22.5),
                size=10,
                ha="center",
                color=INK,
                weight="bold",
                arrowprops={"arrowstyle": "-", "lw": 0.8, "color": GREY},
            )
        ax.scatter(split, start, s=30, color=INK, zorder=5, clip_on=False)
        end_tags(ax, [a[-1] for _, a in curves_here], end, low, high)
    fig.text(
        0.056,
        0.031,
        "两组指潮汐、北辰、回澜三家大户和跨股轮动户。暂停期内仍可撤单、卖出，原有挂买单可成交。分支点取末笔成交，高低点取对应 K 线内的极值。",
        size=10.5,
        color=GREY,
    )
    fig.savefig(folder / "restart.png", dpi=135, facecolor="white")
    plt.close(fig)


def render(folder):
    pullback_chart(folder)
    restart_chart(folder)


if __name__ == "__main__":
    render(DEST)
