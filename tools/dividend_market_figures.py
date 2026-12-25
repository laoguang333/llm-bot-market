"""Five-book research charts. Render directly from audited values, preserving OHLC extrema."""

from __future__ import annotations

import argparse
from itertools import pairwise
from pathlib import Path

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
    finish,
    setup,
    short_num,
)
from dividend_market_dynamics import landmarks
from dividend_market_panels import DOWN, UP, Tape, candles, price_grid
from dividend_market_results import intervals, transitions
from dividend_market_study import study
from dividend_market_tapes import NAMES, VIEW, A, C, D, H, L, O, V, require, take
from matplotlib.ticker import FuncFormatter, MaxNLocator

POLICIES = {
    "waves": "资格轮换，分段增长",
    "swing": "分段增长与跟踪止盈",
    "draw": "分段止盈局，随机补位",
    "selection": "分段止盈局，择优补位",
    "inflow": "分段增长、跟踪止盈、择优带资",
    "withdraw90": "分段增长、跟踪止盈、提取九成分红",
    "refund100": "分段增长、跟踪止盈、全额返费",
    "both90": "分段增长、跟踪止盈、提取九成并全额返费",
    "rolling": "按股轮换资格",
    "fixed": "名单固定",
    "trailing": "轮换资格与持仓跟踪止盈",
    "baseline": "原规则",
    "closed": "全额提取并返费",
}


def tape(a, s):
    return Tape(
        5 * np.arange(a.shape[-1]) + 4,
        *(a[s, k] for k in (O, H, L, C, V, A)),
        a[s, D] / 100000,
    )


def title(fig, head, sub):
    fig.text(0.04, 0.94, head, fontsize=20.5, weight="bold", color=INK)
    fig.text(0.04, 0.899, sub, fontsize=11, color=FADE)


def percent(x):
    return f"{x:+.2%}"


def tone(ret):
    return UP if ret > 0 else DOWN if ret < 0 else INK


def compare_sellers(cache, key, dest, *, during_lift=False):
    m, a = take(cache, key)
    _, r = study(cache, key)
    if during_lift:
        lo, hi = m["calendar"] // 50, m["calendar"] * 9 // 50
        events = [
            (
                s,
                f"{NAMES[s]} 止盈股数最多",
                intervals(a[s, C], r, s, lo, hi)["peak_tick"],
            )
            for s in (4, 3)
        ]
    else:
        info = intervals(a[4, C], r, 4)
        events = [
            (4, "S5 跌得最快", info["min30_tick"]),
            (4, "S5 止盈股数最多", info["peak_tick"]),
        ]
    setup()
    fig, axes = plt.subplots(
        3, 2, figsize=(14.2, 9.55), gridspec_kw={"height_ratios": [1.5, 0.77, 1.24]}
    )
    fig.subplots_adjust(
        left=0.069, right=0.971, top=0.784, bottom=0.113, wspace=0.155, hspace=0.38
    )
    title(
        fig,
        "S5 分红抬升期间，S5 和 S4 各自最集中的止盈卖盘"
        if during_lift
        else "最急下跌与最多止盈，放回同一局五股成交里看",
        f"开局 {m['seed']}　·　{POLICIES[m['policy']]}　·　{m['ticks']:,} 期　·　金色区间标出两次收盘之间的 30 期　·　每根 K 线 5 期",
    )
    for col, (subject, label, start) in enumerate(events):
        v = tape(a, subject)
        ax, bx, cx = axes[:, col]
        xx = ax.get_position().x0
        t = start // 5
        sl = slice(t + 1, t + 7)
        total = int(r["active"][subject, sl].sum())
        tagged = int(r["taken"][subject, sl].sum())
        people = int(r["sellers_30"][subject, t + 6])
        gap, span = (39, 120) if during_lift else (104, 340)
        lo = min(max(0, start - gap), m["ticks"] - span)
        hi = lo + span
        candles(ax, v, lo, hi, 5)
        p, q = v.close[t] / 100, v.close[t + 6] / 100
        fig.text(xx, 0.843, label, fontsize=13.7, color=INK, weight="bold")
        fig.text(
            xx + 0.182,
            0.843,
            f"{start:,} — {start + 30:,} 期",
            fontsize=11.3,
            color=FADE,
        )
        fig.text(
            xx,
            0.809,
            f"{p:.2f} → {q:.2f} 元     {percent(q / p - 1)}",
            fontsize=11.4,
            color=tone(q - p),
            weight="bold",
        )
        after = v.close[t + 46] / 100 if t + 46 < len(v.close) else None
        if after is not None:
            fig.text(
                xx + 0.225,
                0.809,
                f"再过 200 期收 {after:.2f} 元",
                fontsize=10,
                color=FADE,
            )
        section = slice(lo // 5, hi // 5)
        x = v.end[section] - 2
        bx.bar(x, r["active"][subject, section], width=4.55, color="#c0d5dc", zorder=2)
        bx.bar(x, r["taken"][subject, section], width=4.55, color=GOLD, zorder=3)
        if during_lift:
            bx.bar(
                x, r["trailing"][subject, section], width=4.55, color=VIOLET, zorder=4
            )
        for row in [ax, bx]:
            row.set_xlim(lo - 1, hi - 1)
            row.set_xticks(
                np.arange(lo + 9, hi, 25) if during_lift else np.arange(lo + 19, hi, 75)
            )
            row.xaxis.set_major_formatter(FuncFormatter(lambda x, _: f"{int(x):,}"))
            row.yaxis.set_major_locator(MaxNLocator(4))
            row.tick_params(labelsize=9)
            row.grid(axis="y", alpha=0.85)
            row.axvspan(start, start + 30, color="#f7dfaa", alpha=0.63, zorder=-4)
        ax.tick_params(labelbottom=False)
        bx.set_ylim(bottom=0)
        bx.set_title(
            f"主动卖出 {total:,} 股　·　止盈 {tagged:,} 股　·　{people} 户　·　占 {tagged / total:.2%}"
            if total
            else "无主动卖出",
            fontsize=10.2,
            color=INK,
            loc="left",
            pad=8,
        )
        cx.set_axis_off()
        cx.set(xlim=(0, 1), ylim=(0, 1))
        columns = [0.014, 0.188, 0.442, 0.622, 0.805, 0.978]
        for k, (x, name) in enumerate(
            zip(
                columns,
                ["股票", "两端收盘 / 元", "涨跌", "成交股数", "止盈股数", "占主卖"],
            )
        ):
            cx.text(
                x,
                0.938,
                name,
                color=FADE,
                ha="left" if k == 0 else "center" if k == 1 else "right",
                va="center",
                fontsize=9.5,
            )
        cx.axhline(0.855, lw=0.9, color=LINE)
        for s, stock in enumerate(NAMES):
            p0, p1 = a[s, C, t] / 100, a[s, C, t + 6] / 100
            y = 0.763 - s * 0.161
            ret = p1 / p0 - 1
            tp = r["taken"][s, sl].sum()
            qty = r["active"][s, sl].sum()
            volume = a[s, V, sl].sum()
            if s == subject:
                cx.axhspan(y - 0.074, y + 0.077, color="#e8f5f1", zorder=0)
            vals = [
                stock,
                f"{p0:.2f} → {p1:.2f}",
                percent(ret),
                f"{volume:,}",
                f"{tp:,}",
                f"{tp / qty:.2%}" if qty else "—",
            ]
            for k, (x, value) in enumerate(zip(columns, vals)):
                cx.text(
                    x,
                    y,
                    value,
                    ha="left" if k == 0 else "center" if k == 1 else "right",
                    va="center",
                    fontsize=10,
                    color=tone(ret) if k == 2 else INK,
                    weight="bold" if k == 0 or s == subject else "normal",
                )
            cx.axhline(y - 0.078, color=LINE, lw=0.55)
    fig.text(
        0.04,
        0.056,
        "各柱合计为主动卖出，金色为趋势增仓止盈，紫色为持仓跟踪止盈，灰蓝色为其余主动卖出。两图纵轴独立，每张表都对齐五只股票。"
        if during_lift
        else "灰蓝柱表示 S5 主动卖出的全部股数，深金柱只表示其中由明确止盈指令成交的股数。两图纵轴独立。下表对齐每只股票的同一时段。",
        color=FADE,
        fontsize=9.9,
    )
    fig.text(
        0.04,
        0.028,
        "止盈须核对专用委托、实际成交和成本。获利卖出还可能出于换股、风控或报价成交，不能都算作止盈。",
        color=FADE,
        fontsize=9.9,
    )
    finish(fig, dest)


def five(cache, key, dest):
    m, a = take(cache, key)
    require(m["multiple"] == 10, "tenfold plot only")
    c = a[4, C]
    t = int(np.argmin(c[6:] / c[:-6])) * 5 + 4
    price_grid(
        [tape(a, s) for s in range(5)], m["seed"], t, dest, policy=POLICIES[m["policy"]]
    )


def compare_market(cache, dest, seed=601501):
    """Pair the same five securities, with identical clocks and eligibility dates."""
    p, a = take(cache, f"rolling-10x-{seed}")
    q, b = take(cache, f"rolling-1x-{seed}")
    n = p["ticks"]
    require(n == q["ticks"] == 600000, "expect complete, aligned markets")
    require(np.array_equal(a[:4, D], b[:4, D]), "unmatched centers")
    require(np.array_equal(a[:, :, :12000], b[:, :, :12000]), "unmatched opening")
    width = 1000

    def vwap(x):
        def bins(column):
            return x[:, column].reshape(5, -1, width // 5).sum(axis=-1)

        return bins(A) / bins(V) / 100

    def tail(x):
        start = n * 19 // 100
        return x[:, A, start:].sum(axis=-1) / x[:, V, start:].sum(axis=-1) / 100

    pair = [vwap(r) for r in (a, b)]
    rel = [x / x[:4].mean(axis=0) for x in pair]
    ends = [tail(x) for x in (a, b)]
    premium = ends[0] / ends[1]
    relative = premium * ends[1][:4].mean() / ends[0][:4].mean()
    dd = a[:, C] / np.maximum.accumulate(a[:, C], axis=1) - 1
    low = 100 * dd.reshape(5, -1, width // 5).min(axis=-1)
    ticks = np.arange(width, n + 1, width)
    setup()
    fig, axes = plt.subplots(
        5, 3, figsize=(15.5, 10.4), gridspec_kw={"width_ratios": [1.06, 1, 1]}
    )
    fig.subplots_adjust(
        left=0.107, right=0.98, top=0.81, bottom=0.122, wspace=0.167, hspace=0.49
    )
    title(
        fig,
        "分红增长与五股价格　/　同一开局的两种走法",
        f"开局 {seed}　·　60 万期　·　五股资格按相同日历轮换　·　两局只改变 S5 的长期分红增量",
    )
    for i, (head, desc) in enumerate(
        [
            ("每股成交均价　元", "每 1,000 期一段，末段数值看最后 3 万期"),
            ("相对 S1 至 S4 均价　倍", "每股价格除以四股价格的算术平均"),
            ("十倍组的收盘回撤　%", "每 1,000 期中距历史前高最深的 5 期收盘"),
        ]
    ):
        x = axes[0, i].get_position().x0
        fig.text(x, 0.855, head, fontsize=13, weight="bold")
        fig.text(x, 0.832, desc, fontsize=9.5, color=FADE)
    fig.text(0.68, 0.941, "━　S5 十倍组", fontsize=11.4, color=TEAL, weight="bold")
    fig.text(0.81, 0.941, "━　S5 一倍组", fontsize=11.4, color=BLUE, weight="bold")
    for s, name in enumerate(NAMES):
        y = axes[s, 0].get_position().y0
        fig.text(
            0.028,
            y + 0.058,
            name,
            fontsize=17,
            weight="bold",
            color=TEAL if s == 4 else INK,
        )
        fig.text(0.028, y + 0.027, f"{premium[s]:.2f} 倍", fontsize=10, color=FADE)
        for j, ax in enumerate(axes[s]):
            ax.set_xlim(0, n)
            ax.set_xticks(np.arange(0, n + 1, 120000))
            ax.xaxis.set_major_formatter(FuncFormatter(short_num))
            ax.tick_params(labelbottom=s == 4, labelsize=9)
            ax.grid(axis="y")
            ax.yaxis.set_major_locator(MaxNLocator(3, prune="both"))
            if j < 2:
                ax.axvspan(0.95 * n, n, color="#e8f4ea", zorder=-4)
                series = [pair, rel][j]
                for vals, col in zip(series, [TEAL, BLUE], strict=True):
                    ax.plot(ticks, vals[s], color=col, lw=1.05)
                ax.margins(y=0.15)
                if j == 0:
                    caption = f"末段 {ends[0][s]:.2f} 元  /  {ends[1][s]:.2f} 元"
                else:
                    ax.axhline(1, color=FADE, lw=0.75, ls="--", alpha=0.7)
                    caption = f"末段比价相差 {(relative[s] - 1) * 100:+.1f}%"
            else:
                ax.set_ylim(-51, 0)
                ax.set_yticks([-40, -20, 0])
                ax.fill_between(ticks, low[s], 0, color="#8ebfbc", alpha=0.42)
                ax.plot(ticks, low[s], lw=0.85, color=TEAL)
                at = int(dd[s].argmin())
                caption = f"最深 {dd[s, at]:.2%}　·　第 {at * 5 + 4:,} 期"
            ax.text(
                0,
                1.04,
                caption,
                fontsize=9.5,
                transform=ax.transAxes,
                va="bottom",
                color=INK,
            )
    fig.text(
        0.028,
        0.053,
        "行名下的倍数为十倍组末段均价除以同股一倍组末段均价。中列先在各局换算成比价，再比较两局。淡绿色标出末段。",
        color=INK,
        fontsize=10,
    )
    fig.text(
        0.028,
        0.023,
        "右列五股共用回撤刻度。回撤按每 5 期最后成交计算，从此前最高收盘起算。左、中两列用成交量加权均价，短时急跌请看局部 K 线。",
        color=FADE,
        fontsize=9.6,
    )
    finish(fig, dest)


def wave_panel(cache, dest, seed=601501):
    """The long growth component and five actual price paths at the same calendar."""
    wm, w = take(cache, f"waves-10x-{seed}")
    lm, linear = take(cache, f"rolling-10x-{seed}")
    require(wm["ticks"] == lm["ticks"] == 600000, "missing paired calendar")
    knot = landmarks(wm, w)
    base = landmarks(lm, linear)
    setup()
    fig = plt.figure(figsize=(15.7, 10.5))
    grid = fig.add_gridspec(
        6,
        2,
        left=0.088,
        right=0.977,
        top=0.822,
        bottom=0.095,
        wspace=0.105,
        hspace=0.435,
        width_ratios=(1.05, 1),
    )
    title(
        fig,
        "分红两次回落，五只股票在同一个市场怎样走",
        f"开局 {seed}　·　60 万期　·　按股轮换资格　·　两局仅更换 S5 长期分红的路径　·　淡绿色标出两段回落",
    )
    pal = [BLUE, BLUE, VIOLET, VIOLET, TEAL]

    def shade(ax):
        for x in (180000, 360000):
            ax.axvspan(x, x + 60000, color="#d4eee6", zorder=-5)
        ax.set_xlim(0, 600000)
        ax.set_xticks(np.arange(0, 600001, 60000))
        ax.xaxis.set_major_formatter(FuncFormatter(short_num))
        ax.grid(axis="y")
        ax.tick_params(labelsize=8.5)
        ax.yaxis.set_major_locator(MaxNLocator(3))

    for side in range(2):
        x = grid[0, side].get_position(fig).x0
        fig.text(
            x,
            0.85,
            ["分段增长局 · 分红与五股 K 线", "8 段涨跌幅 · 两种增长路径的对照"][side],
            fontsize=12.5,
            weight="bold",
        )
    top = fig.add_subplot(grid[0, 0])
    shade(top)
    times = np.arange(4, 600000, 5)
    top.plot(times, w[4, D] / 100000, color=TEAL, alpha=0.75, lw=0.55)
    for marks, col, ls in [(knot, INK, "-"), (base, GOLD, "--")]:
        top.plot(
            [0, *marks["times"], 600000],
            [25, *marks["knots"], 250],
            color=col,
            ls=ls,
            lw=1.6,
        )
    top.set_ylim(-25, 306)
    top.set_yticks([0, 125, 250])
    top.tick_params(labelbottom=False)
    fig.text(
        0.024,
        top.get_position().y0 + 0.042,
        "S5",
        color=TEAL,
        weight="bold",
        fontsize=14,
    )
    fig.text(0.024, top.get_position().y0 + 0.017, "分红中心", color=FADE, fontsize=9)
    note = fig.add_subplot(grid[0, 1])
    note.set_axis_off()
    note.set(xlim=(0, 8), ylim=(0, 1))
    note.text(
        0, 0.89, "上行为分段增长，下行为匀速增长。红涨绿跌。", fontsize=10.8, color=INK
    )
    note.text(
        0,
        0.61,
        "列标题为时间和 S5 分段增长局的长期中心。两组均叠加相同的短波动。",
        fontsize=9.6,
        color=FADE,
    )
    for j in range(8):
        a, b = knot["knots"][j : j + 2]
        note.text(
            j + 0.5,
            0.28,
            f"{(j + 1) * 6}–{(j + 2) * 6}万",
            ha="center",
            fontsize=9.3,
            weight="bold",
        )
        note.text(
            j + 0.5,
            0.033,
            f"{a:g}→{b:g}",
            ha="center",
            fontsize=8.4,
            color=TEAL if b < a else FADE,
        )
    for s, name in enumerate(NAMES):
        ax = fig.add_subplot(grid[s + 1, 0])
        shade(ax)
        candles(ax, tape(w, s), 0, 600000, 1500)
        ax.tick_params(labelbottom=s == 4)
        ax.yaxis.set_major_locator(MaxNLocator(3))
        fig.text(
            0.024,
            ax.get_position().y0 + 0.042,
            name,
            color=pal[s],
            weight="bold",
            fontsize=14,
        )
        fig.text(
            0.024, ax.get_position().y0 + 0.017, "价格 · 元", color=FADE, fontsize=9
        )
        tab = fig.add_subplot(grid[s + 1, 1])
        tab.set_axis_off()
        tab.set(xlim=(0, 8), ylim=(0, 2))
        for r, mark in enumerate([knot, base]):
            vals = np.array(mark["vwap"])[:, s]
            for j, ret in enumerate(vals[1:] / vals[:-1] - 1):
                y = 1 - r
                tab.add_patch(
                    mpl.patches.Rectangle(
                        (j + 0.014, y + 0.035),
                        0.972,
                        0.93,
                        color=tone(ret),
                        lw=0,
                        alpha=0.045 + min(abs(ret) * 0.42, 0.255),
                    )
                )
                tab.text(
                    j + 0.5,
                    y + 0.5,
                    f"{ret:+.1%}",
                    ha="center",
                    va="center",
                    fontsize=10.5,
                    weight="bold" if r == 0 else "normal",
                    color=tone(ret),
                )
        for j in [2, 5]:
            tab.add_patch(
                mpl.patches.Rectangle(
                    (j + 0.006, 0.015),
                    0.988,
                    1.97,
                    fc="none",
                    ec=TEAL,
                    lw=1,
                    alpha=0.77,
                )
            )
    fig.text(
        0.04,
        0.046,
        "左上细绿线为实际分红中心，深色实线与金色虚线为两种长期水平。每股单独标价，每根 K 线 1,500 期。分红单位为千分之一分。",
        fontsize=9.9,
        color=FADE,
    )
    fig.text(
        0.04,
        0.02,
        "右表比较各段两端节点之前 1,000 期的实际成交均价，绿色边框圈出分段增长局的两次长期回落。交易者看不到未来分红路径。",
        fontsize=9.9,
        color=FADE,
    )
    finish(fig, dest)


def retention_panel(cache, dest, seed=601501):
    """2 x 2 funding experiment. Keep all five stocks and control paths visible."""
    setups = [
        ("swing", "不提取　·　不返费"),
        ("refund100", "不提取　·　全返费"),
        ("withdraw90", "提九成　·　不返费"),
        ("both90", "提九成　·　全返费"),
    ]
    setup()
    fig, grid = plt.subplots(5, 4, figsize=(16.1, 10.25))
    fig.subplots_adjust(
        left=0.07, right=0.98, top=0.782, bottom=0.109, hspace=0.46, wspace=0.19
    )
    title(
        fig,
        "分红拿走九成，哪些股票的价格还在涨？",
        f"开局 {seed}　·　按股轮换与跟踪止盈　·　仅改变分红提取与手续费返还　·　每点为 500 期成交均价（元）",
    )
    for i, (col, tag) in enumerate([(TEAL, "S5 分段十倍"), (BLUE, "S5 一倍")]):
        x = 0.699 + i * 0.146
        fig.add_artist(
            mpl.lines.Line2D(
                [x, x + 0.029],
                [0.945] * 2,
                color=col,
                lw=2.1,
                transform=fig.transFigure,
            )
        )
        fig.text(x + 0.035, 0.94, tag, color=col, fontsize=11.3, weight="bold")
    for j, (policy, label) in enumerate(setups):
        x = grid[0, j].get_position().x0
        fig.text(x, 0.85, label, color=INK, fontsize=12.1, weight="bold")
        for side, mult in enumerate([10, 1]):
            key = f"{policy if mult == 10 or j else 'trailing'}-{mult}x-{seed}"
            m, a = take(cache, key)
            require(m["ticks"] == 600000, "missing funding calendar")
            if side == 0:
                fig.text(
                    x,
                    0.819,
                    f"十倍组期末现金　{m['cash'] / m['initial_cash']:.2f} 倍",
                    color=FADE,
                    fontsize=9.7,
                )

            def bars(f, source=a):
                return source[:, f].reshape(5, -1, 100).sum(axis=-1)

            volume = bars(V)
            require(np.all(volume > 0), "no trade to price a block")
            vwap = bars(A) / volume / 100
            right = bars(A)[:, -60:].sum(axis=-1) / volume[:, -60:].sum(axis=-1) / 100
            times = np.arange(500, 600001, 500)
            for s in range(5):
                ax = grid[s, j]
                color = [TEAL, BLUE][side]
                ax.plot(
                    times,
                    vwap[s],
                    color=color,
                    lw=0.9 if side else 1.07,
                    zorder=3 - side,
                )
                ax.text(
                    0.02 + side * 0.5,
                    1.038,
                    ("十倍 " if not side else "一倍 ") + f"{right[s]:.2f}",
                    color=color,
                    transform=ax.transAxes,
                    fontsize=9.3,
                )
                if not side:
                    if j == 0:
                        pos = ax.get_position()
                        fig.text(
                            0.012,
                            pos.y0 + pos.height / 2,
                            NAMES[s],
                            ha="left",
                            va="center",
                            fontsize=13.5,
                            weight="bold",
                            color=TEAL if s == 4 else INK,
                        )
                    for start in (180000, 360000):
                        ax.axvspan(start, start + 60000, color="#fcf1da", zorder=-3)
                    ax.set_xlim(0, 600000)
                    ax.set_xticks([0, 150000, 300000, 450000, 600000])
                    ax.xaxis.set_major_formatter(FuncFormatter(short_num))
                    ax.tick_params(labelsize=8.7, labelbottom=s == 4)
                    ax.grid(axis="y")
                    ax.yaxis.set_major_locator(
                        MaxNLocator(3, min_n_ticks=2, prune="upper")
                    )
    for row in grid:
        for left, right in [row[:2], row[2:]]:
            top = max(left.get_ylim()[1], right.get_ylim()[1])
            low = max(0, min(left.get_ylim()[0], right.get_ylim()[0]))
            for ax in [left, right]:
                ax.set_ylim(low, top)
    fig.text(
        0.04,
        0.051,
        "每只股票在相同提取规则的相邻两列共用纵轴，左右两组刻度不同。列头为场内现金相对开局的倍数。每图两数分别是末 3 万期的成交均价。",
        color=FADE,
        fontsize=9.8,
    )
    fig.text(
        0.04,
        0.021,
        "浅黄标出十倍组长期中心的两次回落。所有组都只改变 S5 的增长倍数。提取按个人累计净分红高点计，已取出的金额不再参与买卖。",
        color=FADE,
        fontsize=9.8,
    )
    finish(fig, dest)


def personal_panel(cache, dest, seed=601501):
    """One account's actual calendar plus market-wide response at matched times."""
    key = f"rolling-10x-{seed}"
    m, _ = take(cache, key)
    _, r = study(cache, key, windows=True)
    _, fix = study(cache, f"fixed-10x-{seed}", windows=True)
    desks = r["desks"]
    who = int(np.flatnonzero((desks[:, 0] >= 0) & (desks[:, 0] & 16 != 0))[0])
    times = r["windows"]
    require(np.array_equal(times[:, :4], fix["windows"][:, :4]), "unmatched events")
    own = times[times[:, 2] == who]
    actions = []
    for v in [times, fix["windows"]]:
        rows = {
            (x["stock"], x["side"]): x
            for x in transitions(m, v)
            if x["horizon"] == "t200"
        }
        actions.append(rows)
    setup()
    fig = plt.figure(figsize=(14, 8.6))
    title(
        fig,
        "同一个账户，五只股票的分红资格各有起止",
        f"开局 {seed}　·　S5 十倍　·　上图为开局时有 S5 资格的首个候选账户（编号 {who}）　·　下图统计所有合格交接",
    )
    ax = fig.add_axes((0.08, 0.55, 0.72, 0.265))
    ax.set(xlim=(0, m["ticks"]), ylim=(0, 5))
    ax.set_xticks(np.arange(0, 600001, 60000))
    ax.xaxis.set_major_formatter(FuncFormatter(short_num))
    ax.set_yticks(np.arange(5) + 0.5, NAMES[::-1], fontsize=11, weight="bold")
    ax.grid(axis="x", color="white", lw=0.8)
    ax.set_axisbelow(False)
    fig.text(
        0.08,
        0.842,
        "绿色有资格，灰色无资格。时间带表示可以参与收付的时期，实际领钱还要持有该股。",
        fontsize=10.8,
        color=INK,
    )
    fig.text(0.816, 0.845, "切换次数", color=FADE, fontsize=9.8)
    fig.text(0.895, 0.845, "可收付时间", color=FADE, fontsize=9.8)
    for s in range(5):
        selected = own[own[:, 1] == s]
        edges = np.r_[0, selected[:, 0], m["ticks"]]
        active = bool(desks[who, 0] & (1 << s))
        y = 4 - s
        ax.broken_barh([(0, m["ticks"])], (y + 0.13, 0.74), facecolors="#e5ebeb")
        parts = []
        for u, v in pairwise(edges):
            if active:
                parts.append((int(u), int(v - u)))
            active = not active
        require(
            sum(d - int(t == 0) for t, d in parts) == desks[who, s + 1],
            "personal exposure",
        )
        ax.broken_barh(parts, (y + 0.13, 0.74), facecolors=TEAL)
        yy = 0.55 + 0.265 * (y + 0.5) / 5
        fig.text(
            0.835,
            yy,
            str(len(selected)),
            va="center",
            ha="center",
            fontsize=11.2,
            weight="bold",
        )
        fig.text(
            0.923,
            yy,
            f"{desks[who, s + 1] / (m['ticks'] - 1):.1%}",
            va="center",
            ha="center",
            fontsize=11.2,
        )
    fig.text(
        0.04,
        0.44,
        "资格交接后 200 期 · 单次事件平均净买入股数",
        weight="bold",
        fontsize=14,
    )
    bounds = max(1, max(abs(x["net"]) for a in actions for x in a.values()))
    for i, side in enumerate(["loss", "grant"]):
        ax = fig.add_axes((0.08 + i * 0.485, 0.122, 0.386, 0.236))
        xx = np.arange(5)
        for group, items in enumerate(actions):
            q = [items[(s, side)]["net"] for s in NAMES]
            pos = xx + (0.18 if group else -0.18)
            col = "#98a6ae" if group else VIOLET if i == 0 else BLUE
            ax.bar(pos, q, width=0.325, color=col, zorder=3)
            for x, val in zip(pos, q, strict=True):
                ax.text(
                    x,
                    val + np.sign(val or 1) * bounds * 0.07,
                    f"{val:+.1f}" if abs(val) >= 0.05 else "≈0",
                    va="center",
                    ha="center",
                    color=INK if not group else FADE,
                    fontsize=9.1,
                )
        ax.set_xticks(xx, NAMES)
        values = [float(a[s, side]["net"]) for a in actions for s in NAMES]
        ax.set_ylim(
            min(0, min(values)) - 0.20 * bounds, max(0, max(values)) + 0.20 * bounds
        )
        ax.axhline(0, color=INK, lw=0.65)
        ax.grid(axis="y")
        ax.set_title(
            ["失去资格的账户", "新获资格的账户"][i], fontsize=11, loc="left", pad=10
        )
    fig.text(
        0.04,
        0.05,
        "彩色柱为实际轮换，灰色柱为固定名单局的相同账户、股票和时点。正数为净买，负数为净卖。排除窗口不完整或同一股再次换权的事件。",
        color=FADE,
        fontsize=9.7,
    )
    fig.text(
        0.04,
        0.021,
        "两局都按自己的订单簿实际成交。比较包含价格、资金和其他参与者的反应。单户样例按账户编号选择，与交易结果无关。",
        color=FADE,
        fontsize=9.7,
    )
    finish(fig, dest)


def power_panel(tables, dest, seed=601501):
    """Follow the same two eligibility pools. Makers are a subset of the public."""
    import csv

    setup()
    with (tables / "power.csv").open(encoding="utf-8-sig", newline="") as f:
        data = [r for r in csv.DictReader(f) if r["key"] == f"rolling-10x-{seed}"]
    series = {}
    for group in ("candidate", "public", "maker"):
        rows = [row for row in data if row["group"] == group]
        require(
            len(rows) == 20
            and [int(x["tick"]) for x in rows] == list(range(29999, 600000, 30000)),
            "unexpected balance dates",
        )
        series[group] = rows
    fig, axes = plt.subplots(1, 2, figsize=(13, 7.8))
    fig.subplots_adjust(left=0.075, right=0.92, bottom=0.445, top=0.79, wspace=0.30)
    title(
        fig,
        "谁还有钱承接卖盘",
        f"开局 {seed}　·　按股轮换资格　·　仅 S5 分红升至十倍　·　每 3 万期取一次普通账户的可用现金",
    )
    names = ["分红候选户", "纯交易户", "其中做市户"]
    colors = [TEAL, BLUE, VIOLET]
    x = np.arange(0, 61, 3)
    for ax in axes:
        ax.set_xticks(x[::2], [str(i) if i != 60 else "60万期" for i in x[::2]])
        ax.set_xlim(0, 60)
        ax.grid(axis="y")
        ax.tick_params(axis="x", pad=9)
    ax = axes[0]
    ax.set_title("各占普通户可用现金的多少", loc="left", pad=14, fontsize=12)
    ax.set_yticks(np.arange(0, 101, 25), [f"{i}%" for i in range(0, 101, 25)])
    ax.set_ylim(0, 100)
    for i, rows in enumerate(list(series.values())[:2]):
        values = np.array([0.5] + [float(q["share_of_free"]) for q in rows]) * 100
        ax.plot(x, values, "o-", ms=3, color=colors[i])
        ax.fill_between(x, 0, values, color=colors[i], alpha=0.045)
        ax.text(
            62,
            values[-1],
            f"{values[-1]:.1f}%",
            color=colors[i],
            fontsize=11,
            weight="bold",
            va="center",
        )
        ax.text(
            37,
            82 if i == 0 else 14,
            names[i],
            color=colors[i],
            fontsize=10.5,
            weight="bold",
        )
    ax = axes[1]
    ax.set_title(
        "人均可用现金能买几套五股　·　对数刻度", loc="left", pad=14, fontsize=12
    )
    ax.set_yscale("log")
    ax.set_ylim(1.45, 500)
    ax.set_yticks(
        [2, 5, 10, 20, 50, 100, 200, 400],
        ["2", "5", "10", "20", "50", "100", "200", "400"],
    )
    ax.minorticks_off()
    for i, rows in enumerate(series.values()):
        values = [100.0] + [float(q["free_baskets"]) for q in rows]
        ax.plot(x, values, "o-", ms=3, color=colors[i])
        ax.text(
            62,
            values[-1],
            f"{values[-1]:.2f}",
            color=colors[i],
            fontsize=11,
            weight="bold",
            va="center",
        )
        ax.text(
            39,
            [157, 28, 4.6][i],
            names[i],
            color=colors[i],
            fontsize=10.5,
            weight="bold",
        )
    cols = [
        "期末采样",
        "户数",
        "可用现金（元）",
        "S1",
        "S2",
        "S3",
        "S4",
        "S5",
        "只买 S5（股）",
    ]
    locs = [0.047, 0.218, 0.385, 0.465, 0.54, 0.615, 0.69, 0.765, 0.94]
    for i in range(-1, 3):
        y = 0.32 - (i + 1) * 0.052
        if i < 0:
            labels = cols
        else:
            r = list(series.values())[i][-1]
            labels = [
                names[i],
                f"{int(r['accounts']):,}",
                f"{float(r['mean_free_yuan']):,.2f}",
                *[f"{float(r['mean_' + s]):.2f}" for s in NAMES],
                f"{float(r['free_in_S5']):,.2f}",
            ]
        for k, (xx, item) in enumerate(zip(locs, labels, strict=True)):
            fig.text(
                xx,
                y,
                item,
                ha="left" if k == 0 else "right",
                fontsize=10.5,
                weight="bold" if k == 0 or i < 0 else "normal",
                color=FADE if i < 0 else colors[i] if k == 0 else INK,
            )
        fig.add_artist(
            mpl.lines.Line2D(
                [0.047, 0.94],
                [y - 0.015, y - 0.015],
                transform=fig.transFigure,
                color=LINE,
                lw=0.7,
            )
        )
    fig.text(
        0.047,
        0.088,
        "表内现金和五股持股均按每户平均。做市户已计入纯交易户。候选户可以临时失去全部资格。开局每户有 6,000 元现金和每股各 100 股。",
        fontsize=9.5,
        color=FADE,
    )
    fig.text(
        0.047,
        0.048,
        "一套即五只各买一股。用可用现金按当时收盘价折算，不计费用和冲击。按个人时钟采样时可能仍有在途成交回报。",
        fontsize=9.5,
        color=FADE,
    )
    finish(fig, dest)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cache", type=Path, required=True)
    p.add_argument("--out", type=Path, default=VIEW / "market")
    p.add_argument("--only", nargs="+")
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    keys = args.only or [
        "baseline-10x-601001",
        "baseline-10x-601501",
        "rolling-10x-601501",
        "trailing-10x-601501",
        "waves-10x-601501",
        "inflow-10x-601501",
    ]
    if not args.only:
        compare_market(args.cache, args.out / "paired-601501.png")
        wave_panel(args.cache, args.out / "waves-601501.png")
        personal_panel(args.cache, args.out / "personal-601501.png")
        retention_panel(args.cache, args.out / "retention-601501.png")
        power_panel(args.out, args.out / "power-601501.png")
        compare_sellers(
            args.cache,
            "trailing-10x-601501",
            args.out / "lift-sales-601501.png",
            during_lift=True,
        )
    for key in keys:
        m, _ = take(args.cache, key)
        suffix = (m["policy"] + "-" if m["policy"] != "baseline" else "") + str(
            m["seed"]
        )
        five(args.cache, key, args.out / f"five-{suffix}.png")
        compare_sellers(args.cache, key, args.out / f"sales-{suffix}.png")
        print(key, flush=True)


if __name__ == "__main__":
    main()
