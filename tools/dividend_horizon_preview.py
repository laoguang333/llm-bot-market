"""Static, offline examples from the exact price and flow tapes used by horizon.html."""

import argparse
import csv
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from dividend_horizon_diagnostics import candles, macd, package, unpack
from matplotlib import font_manager
from matplotlib.ticker import FuncFormatter, MaxNLocator

BG = "#090f18"
PANEL = "#101a27"
GRID = "#263342"
INK = "#edf3fa"
DIM = "#9cb0c3"
GOLD = "#ffce81"
UP = "#ff606d"
DOWN = "#33d9cb"
VIOLET = "#bb9cfb"
FONT = ["Microsoft YaHei", "Noto Sans CJK SC", "Source Han Sans CN", "SimHei"]
AVAILABLE = {f.name for f in font_manager.fontManager.ttflist}
plt.rcParams.update(
    {
        "font.family": next((f for f in FONT if f in AVAILABLE), "DejaVu Sans"),
        "axes.unicode_minus": False,
        "text.color": INK,
        "figure.facecolor": BG,
        "axes.facecolor": PANEL,
        "font.size": 10,
        "axes.labelcolor": DIM,
        "xtick.color": DIM,
        "ytick.color": DIM,
        "axes.edgecolor": GRID,
    }
)


def text(fig, x, y, s, size=11, color=INK, bold=False, right=False):
    fig.text(
        x,
        y,
        s,
        fontsize=size,
        c=color,
        va="center",
        ha="right" if right else "left",
        weight="bold" if bold else "normal",
    )


def page(title, desc, tag, foot):
    fig = plt.figure(figsize=(16, 9.4), dpi=120)
    text(fig, 0.025, 0.948, title, 21, INK, True)
    text(fig, 0.975, 0.948, tag, 12, GOLD, True, True)
    text(fig, 0.025, 0.9, desc, 12, DIM)
    text(fig, 0.025, 0.03, foot, 10, DIM)
    return fig


def compact(v, _):
    if abs(v) >= 1000:
        return f"{v / 1000:g}k"
    return f"{v:g}"


def area(fig, rect, labels, ratios):
    x, y, w, h = rect
    gap = 0.032
    height = h - gap * (len(labels) - 1)
    out = []
    for i, (label, ratio) in enumerate(zip(labels, ratios, strict=True)):
        a = fig.add_axes((x, y + h - height * ratio, w, height * ratio))
        text(
            fig,
            x,
            y + h + 0.014,
            label,
            11 if not i else 9.2,
            INK if not i else DIM,
            i == 0,
        )
        a.tick_params(labelsize=9, length=0, pad=5)
        a.yaxis.set_major_formatter(FuncFormatter(compact))
        a.yaxis.set_major_locator(
            MaxNLocator(5 if not i and h > 0.32 else 3, prune="both")
        )
        a.yaxis.grid(True, color=GRID, lw=0.6, zorder=0)
        a.set_axisbelow(True)
        if i != len(labels) - 1:
            a.tick_params(labelbottom=False)
        for b in a.spines.values():
            b.set_visible(False)
        out.append(a)
        h -= height * ratio + gap
    return out


def plot(
    fig, rect, raw, period, first, stop, tag, pivot, step, small=False, relative=False
):
    assert first % period == stop % period == 0
    allrows = candles(raw, period)
    left = first // period
    right = stop // period
    data = allrows[left:right]
    x = np.arange(left, right) * period + period - 1
    o, c, l, h, v, buy, sell = data[:, :7].T
    col = np.where(c >= o, UP, DOWN)
    hist = macd(allrows[:, 1])[left:right]
    labels = (
        [tag, "MACD   12 / 26 / 9"]
        if small
        else [
            tag,
            "成交量   股",
            "MACD   12 / 26 / 9",
            "追价买入（上）与快速退出（下）   股",
        ]
    )
    axes = area(
        fig, rect, labels, [0.67, 0.33] if small else [0.53, 0.115, 0.185, 0.17]
    )
    price = axes[0]
    m = axes[1 if small else 2]
    w = 0.65 * period
    price.vlines(x, l, h, color=col, lw=0.82, zorder=3)
    price.bar(
        x,
        np.maximum(abs(c - o), 0.004),
        width=w,
        bottom=np.minimum(c, o),
        color=col,
        linewidth=0,
        zorder=3,
    )
    for n, color in [(5, INK), (20, GOLD), (60, VIOLET)]:
        if small and n != 20:
            continue
        series = allrows[:, 1]
        avg = np.r_[
            [np.nan] * (n - 1), np.convolve(series, np.ones(n) / n, mode="valid")
        ]
        price.plot(x, avg[left:right], c=color, alpha=0.97, lw=0.9, zorder=4)
    price.yaxis.set_major_formatter(FuncFormatter(lambda y, j: f"{y:.2f}"))
    spread = h.max() - l.min()
    price.set_ylim(l.min() - spread * 0.1, h.max() + spread * 0.17)
    imax = int(np.argmax(h))
    price.annotate(
        f"{h[imax]:.2f}",
        (x[imax], h[imax]),
        xytext=(5 if imax < len(x) - 12 else -28, 4),
        textcoords="offset points",
        color=INK,
        fontsize=9.5,
    )
    m.axhline(0, c="#556678", lw=0.6)
    m.bar(x, hist[:, 2], width=w, color=np.where(hist[:, 2] >= 0, UP, DOWN))
    for j, k in enumerate((INK, GOLD)):
        m.plot(x, hist[:, j], c=k, lw=1.15)
    if not small:
        axes[1].bar(x, v, width=w, color=col)
        axes[3].bar(x, buy, width=w, color=UP)
        axes[3].bar(x, -sell, width=w, color=DOWN)
        axes[3].axhline(0, c="#566678", lw=0.65)
    for a in axes:
        a.set_xlim(first - 0.25 * period, stop + 0.75 * period)
        a.axvline(pivot, c=GOLD, ls=(0, (3, 3)), alpha=0.95, lw=1.15, zorder=6)
        if relative:
            ticks = np.arange(-300, 301, step)
            ticks = ticks[(ticks + pivot >= first) & (ticks + pivot < stop)]
            a.set_xticks(pivot + ticks, [f"{i:+d}" if i else "T" for i in ticks])
        else:
            ticks = np.arange(((first + step - 1) // step) * step, stop, step)
            a.set_xticks(ticks)
    return axes


def example(d):
    seed, stock, anchor = 37200006, 2, 13259
    raw = unpack(d, seed, stock)
    region = next(
        r
        for r in d["windows"]
        if r["seed"] == seed and r["stock"] == stock and r["start"] == 12000
    )
    peak = next(
        r
        for r in d["peaks"]
        if r["seed"] == seed and r["stock"] == stock and r["peak"] == anchor
    )
    fig = page(
        "横盘之后的急涨急跌",
        f"连续 1,000 tick 的均价振幅只有 {region['range_pct']:.2f}%。随后加速上行，峰值出现后 40 tick 的均价跌幅为 {-peak['fall40']:.2f}%。",
        f"第 6 局    /    S{stock}    /    种子 {seed}",
        "金色虚线标出 T 13259。K 线使用实际成交，事件使用 20 tick 成交均价。白线与金线在 MACD 图中分别为 DIF 和 DEA。",
    )
    x = plot(
        fig,
        (0.06, 0.102, 0.53, 0.733),
        raw,
        20,
        11600,
        14400,
        "20 tick     局部走势与成交归因",
        anchor,
        400,
    )
    text(fig, 0.59, 0.85, "MA 5  /  20  /  60       单位 元", 9, DIM, right=True)
    x[0].axvspan(12000, 12999, color="#82b9fc", alpha=0.08)
    volume = sum(r[4] for r in raw[12000 // 5 : 13000 // 5])
    x[0].text(
        12499,
        17.53,
        f"窄幅成交  {volume / 10000:.1f} 万股",
        color="#b2cff8",
        ha="center",
        fontsize=11,
    )
    x[0].text(12499, 17.03, "T 12000 – 12999", color=DIM, ha="center", fontsize=9)
    plot(
        fig,
        (0.644, 0.515, 0.336, 0.32),
        raw,
        5,
        13000,
        13500,
        "5 tick     冲顶与回落",
        anchor,
        100,
        True,
    )
    plot(
        fig,
        (0.644, 0.102, 0.336, 0.32),
        raw,
        100,
        0,
        15000,
        "100 tick     完整一局",
        anchor,
        3000,
        True,
    )
    return fig


def pair(d):
    seed, stock = 37200003, 3
    raw = unpack(d, seed, stock)
    fig = page(
        "同一只股票，两次相近的加速上涨",
        "两段均用 5 tick K 线，虚线为首次满足加速条件的收线。比较该时点之前 60 tick 的追价买入，以及 100 tick 后的结果。",
        f"第 3 局    /    S3    /    种子 {seed}",
        "横轴为距加速时点的 tick 数。涨跌幅取 20 tick 成交均价。追价占比只有研究后台可见，两例均为事后选取。",
    )
    for i, (t, label) in enumerate([(12479, "涨后延续"), (14599, "冲高回落")]):
        x = 0.057 + i * 0.496
        shot = next(
            r
            for r in d["surges"]
            if r["seed"] == seed and r["stock"] == stock and r["tick"] == t
        )
        text(fig, x, 0.832, label, 15, INK, True)
        text(
            fig,
            x + 0.425,
            0.832,
            f"T {t}     /     100 tick 后 {shot['ret100']:+.2f}%",
            13,
            UP if i == 0 else DOWN,
            True,
            True,
        )
        desc = f"前 60 tick 上涨 {shot['surge']:.2f}%       追价买入占比 {100 * shot['bought'] / shot['before_volume']:.1f}%"
        plot(
            fig,
            (x, 0.102, 0.425, 0.67),
            raw,
            5,
            t + 1 - 350,
            t + 1 + 250,
            desc,
            t,
            100,
            relative=True,
        )
    return fig


def grid(d):
    # Use the same chart scale in each cell, including the ten S5s.
    values = {
        (s, k): candles(unpack(d, s, k), 250)
        for s in d["meta"]["seeds"]
        for k in range(1, 11)
    }
    low = min(a[:, 2].min() for a in values.values())
    high = max(a[:, 3].max() for a in values.values())
    fig = page(
        "10 局市场的全部 100 条路径",
        "每格包含 60 根 250 tick 成交 K 线。各图纵轴完全相同，虚线为统一开盘价 12 元。",
        "私人分红研究    /    全程对照",
        f"每行是一局，每列是一只股票。价格轴统一为 {np.floor(low):.0f} 到 {np.ceil(high):.0f} 元。S5 的基础分红中心为负，其余九股为正。",
    )
    left = 0.095
    for k in range(1, 11):
        text(
            fig,
            left + (k - 0.64) * 0.089,
            0.85,
            f"S{k}",
            10,
            GOLD if k == 5 else INK,
            True,
        )
    for i, s in enumerate(d["meta"]["seeds"]):
        y = 0.764 - i * 0.0777
        text(fig, 0.08, y + 0.035, str(s), 10, DIM, right=True)
        for k in range(1, 11):
            a = fig.add_axes((left + (k - 1) * 0.089, y, 0.085, 0.073))
            if k == 5:
                a.set_facecolor("#172737")
            o, c, l, h = values[s, k][:, :4].T
            col = np.where(c >= o, UP, DOWN)
            a.set_xlim(-1, 60)
            a.set_ylim(np.floor(low), np.ceil(high))
            a.set_xticks([])
            a.set_yticks([])
            for spine in a.spines.values():
                spine.set_visible(False)
            a.axhline(12, color="#63748a", lw=0.68, linestyle="--")
            x = np.arange(60)
            a.vlines(x, l, h, color=col, lw=0.64)
            a.vlines(x, o, c, color=col, lw=1.28)
    return fig


def timing(folder):
    def table(name):
        with (folder / (name + ".csv")).open(encoding="utf-8-sig") as source:
            return list(csv.DictReader(source))

    lag = table("lag")
    rhythm = [r for r in table("rhythm") if r["offset"] == "0"]
    fig = page(
        "短线方向延续，拉长周期后更常反转",
        "50 tick K 线的相邻同向率超过七成。固定每段长度为 20 tick 时，在相隔 200 至 320 tick 的区间内，90 条路径的收益率都呈负相关。",
        "10 局    /    90 条正中心路径",
        "左图仅计相邻且均非零的收盘价变化。右图分别计算每条路径的对数收益率相关系数，阴影是末段成交均价结果的第 10 至 90 百分位。",
    )
    text(fig, 0.055, 0.804, "不同 K 线周期下的相邻同向率", 14, bold=True)
    text(fig, 0.055, 0.762, "T 5000 – 14999    ·    基准保留各股涨跌次数", 10, DIM)
    a = fig.add_axes((0.055, 0.162, 0.33, 0.55))
    periods = sorted({int(r["period"]) for r in rhythm})

    def sums(k):
        return np.array(
            [sum(float(r[k]) for r in rhythm if int(r["period"]) == p) for p in periods]
        )

    rate = 100 * sums("same") / sums("live")
    random = 100 * sums("expected") / sums("live")
    a.set_axisbelow(True)
    a.grid(axis="y", color=GRID)
    a.set_ylim(0, 88)
    a.set_yticks([0, 20, 40, 60, 80], [f"{i}%" for i in (0, 20, 40, 60, 80)])
    pos = np.arange(len(periods))
    a.set_xticks(pos, periods)
    a.bar(pos, rate, color=np.where(rate > random, UP, DOWN), width=0.55)
    for i, v in enumerate(rate):
        a.text(
            i,
            v + 2 if abs(v - random[i]) >= 6 else random[i] + 2,
            f"{v:.1f}%",
            ha="center",
            color=INK,
            fontsize=11,
        )
    a.plot(pos, random, ls="--", marker="o", c=GOLD, lw=1.5, label="随机排列基准")
    a.legend(frameon=False, loc="upper right")
    a.set_xlabel("每根 K 线包含的 tick 数", labelpad=11)
    text(fig, 0.456, 0.804, "两段收益相隔多久，负相关最强？", 14, bold=True)
    text(
        fig, 0.456, 0.762, "每段均为 20 tick    ·    各条路径的相关系数中位数", 10, DIM
    )
    b = fig.add_axes((0.456, 0.162, 0.513, 0.55))
    b.grid(color=GRID)
    b.axhline(0, color=DIM, lw=1)
    for kind, stage, color, label in [
        ("vwap", 2, GOLD, "中段成交均价"),
        ("vwap", 3, DOWN, "末段成交均价"),
        ("close", 3, VIOLET, "末段收盘价"),
    ]:
        rows = [r for r in lag if r["price"] == kind and int(r["stage"]) == stage]

        def values(k, rows=rows):
            return np.asarray([float(r[k]) for r in rows])

        ticks = values("lag")
        if stage == 3 and kind == "vwap":
            b.fill_between(ticks, values("p10"), values("p90"), color=DOWN, alpha=0.13)
            m = rows[list(ticks).index(280)]
            b.scatter([280], [float(m["median"])], s=55, color=DOWN, zorder=5)
            b.annotate(
                f"相隔 280 tick     {float(m['median']):+.3f}\n{m['negative_paths']} / 90 条路径为负",
                xy=(280, float(m["median"])),
                xytext=(460, -0.33),
                color=INK,
                arrowprops={"arrowstyle": "->", "color": DIM},
                fontsize=11,
            )
        b.plot(ticks, values("median"), color=color, lw=1.9, label=label)
    b.set(xlim=(0, 1000), ylim=(-0.46, 0.82), xticks=np.arange(0, 1001, 100))
    b.legend(loc="upper right", ncol=3, frameon=False)
    b.set_xlabel("两段收益的结束时点之差（tick）", labelpad=11)
    return fig


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--report", type=Path, required=True)
    args = cli.parse_args()
    data = package(args.report)
    for name, artist in [
        ("cycle", example),
        ("pair", pair),
        ("atlas", grid),
        ("timing", timing),
    ]:
        fig = artist(args.report if name == "timing" else data)
        fig.savefig(args.report / (name + ".png"))
        plt.close(fig)
