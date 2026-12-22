"""Actual-fill snapshots of selected paired runs in the Tier 0 lab."""

from __future__ import annotations

import argparse
from pathlib import Path

from dividend_pressure import FORKS
from dividend_pressure_charts import rows as records
from dividend_pressure_metrics import classify, first, locked, prices, time_at
from dividend_pressure_report import raw
from dividend_reversal_preview import (
    BLUE,
    GOLD,
    INK,
    LIGHT,
    MUTE,
    PURPLE,
    TEAL,
    candles,
    plt,
    prepare,
    ticker,
)
from dividend_turn_metrics import require

RED = "#cb4445"
SLATE = "#59758c"
DARK = "#123348"
PAPER = "#f7fafb"
PALE = "#d7e5ed"
AMBER = "#fff1d5"


def canvas(title, note, heights, size=9.1, space=0.43):
    fig, axes = plt.subplots(
        len(heights),
        1,
        figsize=(14.6, size),
        dpi=123,
        gridspec_kw={"height_ratios": heights},
    )
    fig.subplots_adjust(left=0.072, right=0.965, top=0.814, bottom=0.105, hspace=space)
    fig.text(0.045, 0.922, title, fontsize=21, weight="bold", color=DARK)
    fig.text(0.046, 0.873, note, fontsize=11.5, color=MUTE)
    fig.add_artist(
        plt.Line2D(
            [0.045, 0.961], [0.85, 0.85], transform=fig.transFigure, color=LIGHT, lw=1
        )
    )
    for ax in axes:
        ax.grid(axis="y", color=LIGHT, lw=0.75)
        ax.set_axisbelow(True)
        ax.tick_params(length=0, pad=5)
    return fig, axes


def clock(axes, begin, end, step):
    for i, ax in enumerate(axes):
        ticks = range(begin, end + 1, step)
        ax.set_xlim(begin, end)
        ax.set_xticks(list(ticks))
        if i != len(axes) - 1:
            ax.tick_params(labelbottom=False)
        ax.yaxis.set_major_locator(
            ticker.MaxNLocator(nbins=6 if i == 0 else 4, prune=None)
        )


def label(ax, title):
    ax.set_title(title, loc="left", size=11.5, weight="bold", color=DARK, pad=9)


def legend(ax, y=1.01):
    handles, labels = ax.get_legend_handles_labels()
    ax.legend(
        handles,
        labels,
        ncol=4,
        loc="lower right",
        bbox_to_anchor=(1, y),
        borderaxespad=0,
        handlelength=1.6,
        handletextpad=0.5,
        columnspacing=1.55,
        fontsize=10,
        frameon=False,
    )


def save(fig, out, note):
    fig.text(0.05, 0.024, note, fontsize=10.3, color=MUTE)
    fig.savefig(out, facecolor="white")
    plt.close(fig)


def group(rows, field):
    return [sum(r[field] for r in rows[i : i + 4]) for i in range(0, len(rows), 4)]


def point(ax, x, y, text, offset, color=BLUE, align="left"):
    ax.annotate(
        text,
        xy=(x, y),
        xytext=offset,
        textcoords="offset points",
        size=11.5,
        weight="bold",
        ha=align,
        va="center",
        color=color,
        bbox={"facecolor": "white", "edgecolor": "none", "alpha": 0.9, "pad": 2},
        arrowprops={"arrowstyle": "-", "color": color, "lw": 1.1, "shrinkB": 4},
    )


def stock(folder, s):
    return tuple(a[s - 1] for a in raw(folder))


def surge(root, out):
    seed, s = 982229213, 8
    b, f, l = stock(root / "core" / f"fixed-breakout-{seed}", s)
    p = prices(b)
    i, _ = first(p)
    require(
        time_at(i) == 1879 and len({r["mean_center"] for r in b}) == 1,
        "unexpected crest",
    )
    phase = {r["phase"]: r for r in classify(b, f, l)}
    launch, down = phase["surge"], phase["first40"]
    fig, (ax, v, q) = canvas(
        f"分红不变，股价冲顶后 40 tick 回落 {-down['after40_pct']:.1f}%",
        f"S{s}　/　种子 {seed}　/　每根 20 tick，红涨绿跌　/　4,000 名普通账户中有 600 名可追价挂单　/　个人每股分红全程固定",
        [3.25, 1.2, 1.25],
        space=0.47,
    )
    begin, end = 1320, 2000
    xs = list(range(begin + 10, end, 20))
    column = slice(begin // 20, end // 20)
    clock((ax, v, q), begin, end, 80)
    for a in (ax, v, q):
        a.axvspan(1820, 1880, color=AMBER, zorder=-3)
        a.axvspan(1880, 1920, color="#e4f3f0", zorder=-3)
        for t in (1820, 1880, 1920):
            a.axvline(t, color="#9aafbc", ls=(0, (3, 4)), lw=0.8)
    label(ax, "成交价（元）")
    candles(ax, b[begin // 5 :], 4, begin)
    ax.plot(
        xs,
        [r / 100 for r in p[column]],
        color=BLUE,
        lw=1.5,
        marker=".",
        ms=4,
        label="20 tick 成交均价",
    )
    ax.set_ylim(10.9, 15.52)
    ax.set_yticks([11, 12, 13, 14, 15])
    point(
        ax,
        1630,
        p[i - 12] / 100,
        f"缓涨起点  {p[i - 12] / 100:.2f}",
        (-37, 33),
        BLUE,
        "right",
    )
    point(
        ax,
        1810,
        p[i - 3] / 100,
        f"加速前  {p[i - 3] / 100:.2f}",
        (-54, 23),
        GOLD,
        "right",
    )
    point(ax, 1870, p[i] / 100, f"均价峰  {p[i] / 100:.2f}", (-63, 25), GOLD, "right")
    point(
        ax,
        1910,
        p[i + 2] / 100,
        f"40 tick 后  {p[i + 2] / 100:.2f}",
        (-40, -38),
        TEAL,
        "right",
    )
    ax.text(
        0.018,
        0.88,
        f"60 tick 上冲  +{launch['burst_pct']:.1f}%      40 tick 回落  {down['after40_pct']:.1f}%",
        transform=ax.transAxes,
        fontsize=13.5,
        weight="bold",
        color=INK,
    )
    legend(ax)
    label(v, "成交量与追价买入（股）")
    v.bar(xs, group(b, "volume")[column], width=14, color=PALE, label="总成交量")
    paid = group(l, "chase_passive")[column]
    v.bar(xs, paid, width=14, color=BLUE, label="挂买成交")
    v.bar(
        xs,
        group(l, "chase_filled")[column],
        width=14,
        bottom=paid,
        color="#76b7cf",
        label="主动追买",
    )
    v.set_ylim(0, 11500)
    v.set_yticks([0, 5000, 10000])
    v.text(
        0.015,
        0.76,
        f"冲刺期买入 {launch['chase']:,} 股，其中 {launch['chase_passive'] / launch['chase']:.0%} 来自挂买成交",
        transform=v.transAxes,
        color=BLUE,
        weight="bold",
        size=11,
    )
    legend(v)
    label(q, "主动卖出（股）")
    q.bar(
        [x - 4 for x in xs],
        group(f, "profit_filled")[column],
        width=7,
        color=GOLD,
        label="原趋势组止盈",
    )
    q.bar(
        [x + 4 for x in xs],
        group(l, "sprint_filled")[column],
        width=7,
        color=TEAL,
        label="追价组快速退出",
    )
    q.set_ylim(0, 6500)
    q.set_yticks([0, 3000, 6000])
    q.text(
        0.015,
        0.75,
        f"回落最初 40 tick，追价买入 {down['chase']:,} 股，快速退出卖出 {down['sprint_filled']:,} 股",
        transform=q.transAxes,
        color=TEAL,
        weight="bold",
        size=11,
    )
    legend(q)
    highest = max(r["high"] for r in b[begin // 5 :] if r["high"])
    save(
        fig,
        out / "pressure-a.png",
        f"横轴为个人 tick。黄色为冲刺段，青色为峰后 40 tick。均价峰取 20 tick 成交量加权均价，最高单笔成交为 {highest / 100:.2f} 元。本例按形态挑选。",
    )


def profit(root, out):
    from itertools import accumulate

    seed = 630974221

    def series(arm):
        return stock(root / "sensitivity" / f"fixed-{arm}-{seed}", 7)

    b, f, log = series("noprofit")
    normal, _, _ = series("breakout")
    quiet, _, _ = series("noexit")
    p = prices(b)
    i, _ = first(p)
    require(
        time_at(i) == 999 and len({r["mean_center"] for r in b}) == 1,
        "unexpected profit control",
    )
    phases = {r["phase"]: r for r in classify(b, f, log)}
    move, fall = phases["surge"], phases["first40"]
    fig, (ax, v, q) = canvas(
        "S7 的最后一冲，去掉趋势止盈后才出现",
        f"种子 {seed}　/　固定私人分红　/　每根 20 tick　/　红涨绿跌　/　同一开局，交易规则从第一笔起就可能改变成交",
        [3.7, 1.38, 1.35],
        size=9.45,
        space=0.46,
    )
    begin, end = 560, 1360
    xs = list(range(begin + 10, end, 20))
    region = slice(begin // 20, end // 20)
    clock((ax, v, q), begin, end, 80)
    for a in (ax, v, q):
        a.axvspan(940, 1000, color=AMBER, zorder=-3)
        a.axvspan(1000, 1040, color="#e4f3f0", zorder=-3)
    variants = [
        (b, BLUE, "-", "追价，关趋势止盈"),
        (normal, GOLD, "--", "追价，保留 1.5% 止盈"),
        (quiet, PURPLE, ":", "无追价，关趋势止盈"),
    ]
    label(ax, "成交价（元）")
    candles(ax, b[begin // 5 : end // 5], 4, begin)
    label(v, "原趋势组从 tick 560 起的累计净买入（股）")
    for col, color, ls, title in variants:
        ax.plot(
            xs,
            [r / 100 for r in prices(col)[region]],
            color=color,
            ls=ls,
            lw=1.8,
            label=title,
        )
        net = [x["net_slots"][4] for x in col[begin // 5 : end // 5]]
        v.plot(
            xs,
            list(accumulate(sum(net[z : z + 4]) for z in range(0, len(net), 4))),
            color=color,
            ls=ls,
            lw=2.0,
            label=title,
        )
    legend(ax)
    ax.set_ylim(7.45, 17.55)
    ax.set_yticks([8, 10, 12, 14, 16])
    point(ax, 930, p[46] / 100, f"加速前  {p[46] / 100:.2f}", (-52, 28), BLUE, "right")
    point(ax, 990, p[49] / 100, f"峰值  {p[49] / 100:.2f}", (-56, 19), GOLD, "right")
    point(
        ax, 1030, p[51] / 100, f"40 tick 后  {p[51] / 100:.2f}", (52, 45), TEAL, "left"
    )
    low = min(range(50, 68), key=p.__getitem__)
    point(
        ax,
        20 * low + 10,
        p[low] / 100,
        f"跌至  {p[low] / 100:.2f}",
        (-47, 1),
        TEAL,
        "right",
    )
    ax.text(
        0.014,
        0.875,
        f"60 tick 上冲  +{move['burst_pct']:.1f}%      40 tick 回落  {fall['after40_pct']:.1f}%",
        transform=ax.transAxes,
        fontsize=13.5,
        weight="bold",
        color=INK,
    )
    v.axhline(0, lw=1, color=SLATE)
    legend(v)
    label(q, "追价组的实际成交（股）")
    q.bar(
        [t - 4 for t in xs],
        [
            a + b
            for a, b in zip(
                group(log, "chase_filled")[region],
                group(log, "chase_passive")[region],
                strict=True,
            )
        ],
        width=7,
        color=BLUE,
        label="追价买入",
    )
    q.bar(
        [t + 4 for t in xs],
        group(log, "sprint_filled")[region],
        width=7,
        color=TEAL,
        label="快速退出",
    )
    legend(q)
    q.text(
        0.014,
        0.78,
        f"冲刺期追价买入 {move['chase']:,} 股，随后 40 tick 快退卖出 {fall['sprint_filled']:,} 股",
        transform=q.transAxes,
        fontsize=11,
        weight="bold",
        color=DARK,
    )
    save(
        fig,
        out / "pressure-profit.png",
        "横轴为个人 tick。主图 K 线与底图成交取追价且关闭趋势止盈的路径，顶部三条线均为成交均价。黄色为上冲期，青色为峰后 40 tick。本例按形态选出。",
    )


def recovery(root, inspections, out):
    seed, s = 899664957, 9
    charts = {}
    for arm in ("unlock", "premium", "hold"):
        plan = FORKS["forks"] if arm == "hold" else "forks"
        charts[arm] = stock(root / plan / f"fixed-{arm}-{seed}", s)
    b, _, log = charts["unlock"]
    require(all(v[0][:200] == b[:200] for v in charts.values()), "changed cost history")
    shares, basis = locked(log)[49]
    costs = [
        r for r in records(inspections / "forks" / "bins.csv") if int(r["seed"]) == seed
    ]
    totals = [
        r
        for r in records(inspections / "forks" / "pools.csv")
        if int(r["seed"]) == seed
    ]
    check = {r["arm"]: r for r in totals}
    require(int(check["unlock"]["held"]) == shares, "example stock changed")
    begin, end = 800, 1200
    xs = list(range(begin + 10, end, 20))
    region = slice(begin // 20, end // 20)
    fig, (ax, vol, h) = canvas(
        "同一次反弹，解套卖单让股价在原成本附近放慢",
        f"S{s}　/　种子 {seed}　/　{check['unlock']['accounts']} 个账户共 {shares:,} 股处于套牢状态，含费平均成本 {basis / 100:.2f} 元　/　从 tick 1000 开始改变卖出规则",
        [3.0, 1.05, 1.5],
        size=9.8,
        space=0.61,
    )
    clock((ax, vol), begin, end, 40)
    for a in (ax, vol):
        a.axvspan(1000, 1200, color="#f4f8fa", zorder=-3)
        a.axvline(1000, lw=1.1, color=SLATE, ls="--")
    label(ax, "股价（元）")
    candles(ax, b[begin // 5 : end // 5], n=1, origin=begin)
    ax.set_ylim(10.47, 11.71)
    ax.set_yticks([10.6, 10.8, 11, 11.2, 11.4, 11.6])
    ax.axhline(basis / 100, ls=":", lw=1.4, color=GOLD)
    ax.text(
        804,
        basis / 100 + 0.025,
        f"原持仓平均成本  {basis / 100:.2f}",
        color=GOLD,
        size=11,
        weight="bold",
    )
    for arm, name, c, ls in (
        ("hold", "恢复常规", TEAL, "--"),
        ("premium", "多等 2%", PURPLE, "--"),
        ("unlock", "回本卖", BLUE, "-"),
    ):
        p = prices(charts[arm][0])
        ax.plot(xs, [v / 100 for v in p[region]], lw=1.85, label=name, c=c, ls=ls)
        ax.text(
            1201,
            p[59] / 100 + 0.012,
            f"{p[59] / 100:.2f}",
            color=c,
            size=10.5,
            ha="left",
            va="center",
            weight="bold",
        )
    ax.set_xlim(800, 1218)
    legend(ax)
    label(vol, "实际解套卖出（股）")
    vol.bar(
        [x - 4 for x in xs],
        group(log, "release_filled")[region],
        width=7,
        color=BLUE,
        label="回本卖",
    )
    vol.bar(
        [x + 4 for x in xs],
        group(charts["premium"][2], "release_filled")[region],
        width=7,
        color=PURPLE,
        label="多等 2%",
    )
    legend(vol)
    vol.set_xlim(800, 1218)
    vol.set_ylim(0, 1180)
    vol.set_yticks([0, 500, 1000])
    vol.text(
        805, 765, "两组在 1000 之前的成交完全相同", color=MUTE, weight="bold", size=10.8
    )
    label(h, "原有套牢持仓与其中卖出的股数   ·   横轴为每股含费成本（元）")
    slots = list(range(1080, 1200, 5))

    def bucket(arm, k):
        return [
            sum(
                int(r[k])
                for r in costs
                if r["arm"] == arm and j <= int(r["cents"]) < j + 5
            )
            for j in slots
        ]

    held = bucket("unlock", "held")
    sold = bucket("unlock", "sold")
    later = bucket("premium", "sold")
    require(
        sum(held) == shares
        and sum(sold) == int(check["unlock"]["sold"])
        and sum(later) == int(check["premium"]["sold"]),
        "lost histogram data",
    )
    h.bar(slots, held, color=PALE, width=4.35, label="原有持股")
    h.bar([x - 1.0 for x in slots], sold, color=BLUE, width=1.8, label="回本卖")
    h.bar([x + 1.0 for x in slots], later, color=PURPLE, width=1.8, label="多等 2%")
    h.set_xlim(slots[0] - 4, slots[-1] + 4)
    h.set_xticks(slots[::2])
    h.xaxis.set_major_formatter(ticker.FuncFormatter(lambda x, pos: f"{x / 100:.2f}"))
    h.yaxis.set_major_locator(ticker.MaxNLocator(nbins=4))
    legend(h)
    h.text(
        0.64,
        0.72,
        f"这批股份实际解套卖出\n回本卖 {sum(sold):,} 股　多等 2% 卖出 {sum(later):,} 股",
        transform=h.transAxes,
        weight="bold",
        color=DARK,
        linespacing=1.55,
    )
    save(
        fig,
        out / "pressure-cost.png",
        "股价图为回本卖组的 5 tick K 线，折线为三组 20 tick 成交均价。中图按个人 tick 统计所有解套成交，底图按成本每 0.05 元分档，只追踪原有持仓的 200 tick。",
    )


def diffusion(root, out):
    seed = 1961358464

    def series(name):
        return stock(root / "diffusion" / f"diffuse-{name}-{seed}", 3)

    b, f, l = series("breakout")
    regular = series("original")[0]
    take = series("ioc")[0]
    i, _ = first(prices(b))
    require(
        time_at(i) == 799 and b[:146] == regular[:146] == take[:146],
        "diffusion example",
    )
    p = prices(b)
    before, after = [r for r in classify(b, f, l) if r["phase"] in ("surge", "first40")]
    begin, end = 400, 1120
    x = list(range(begin + 10, end, 20))
    region = slice(begin // 20, end // 20)

    def center(j):
        return b[4 * j + 3]["mean_center"]

    fig, (ax, inc, vol) = canvas(
        "分红还在上调，S3 已经从高点跌下来",
        f"种子 {seed}　/　每根 20 tick　/　只上调 S3 的分红，先覆盖 30% 的领息者，另 60% 逐步跟上　/　三组 S3 的 5 tick 量价记录到 tick 729 完全一致",
        [3.1, 1.15, 1.25],
        space=0.48,
    )
    clock((ax, inc, vol), begin, end, 80)
    for a in (ax, inc, vol):
        a.axvspan(740, 800, color=AMBER, zorder=-3)
        a.axvspan(800, 840, color="#def2f1", zorder=-3)
        a.axvline(500, lw=0.95, ls="--", color=SLATE)
    label(ax, "成交价（元）")
    candles(ax, b[begin // 5 : end // 5], 4, begin)
    ax.set_ylim(10.1, 15.8)
    ax.set_yticks([10.5, 11.5, 12.5, 13.5, 14.5, 15.5])
    for name, z, c, ls in (
        ("追价挂单", b, BLUE, "-"),
        ("同价即撤", take, PURPLE, "--"),
        ("原策略", regular, SLATE, ":"),
    ):
        ax.plot(
            x,
            [v / 100 for v in prices(z)[region]],
            color=c,
            ls=ls,
            lw=1.7,
            label=name + "均价",
        )
    legend(ax, 1)
    point(
        ax,
        730,
        p[i - 3] / 100,
        f"加速前  {p[i - 3] / 100:.2f}",
        (-49, 32),
        GOLD,
        "right",
    )
    point(ax, 790, p[i] / 100, f"均价峰  {p[i] / 100:.2f}", (-49, 22), GOLD, "right")
    point(
        ax,
        830,
        p[i + 2] / 100,
        f"40 tick 后  {p[i + 2] / 100:.2f}",
        (-28, -48),
        TEAL,
        "right",
    )
    ax.text(
        0.018,
        0.83,
        f"上冲  +{before['burst_pct']:.1f}%          回落  {after['after40_pct']:.1f}%",
        transform=ax.transAxes,
        fontsize=13.5,
        weight="bold",
        color=INK,
        bbox={"facecolor": "white", "edgecolor": "none", "pad": 3},
    )
    label(inc, "领息者每股每 tick 的平均分红（千分之一分）")
    inc.step(
        list(range(begin + 4, end, 5)),
        [r["mean_center"] for r in b[begin // 5 : end // 5]],
        where="post",
        color=TEAL,
        lw=2,
    )
    inc.set_ylim(23, 66)
    inc.set_yticks([30, 40, 50, 60])
    inc.text(510, 58, "首批上调", weight="bold", color=MUTE)
    inc.text(
        550,
        27,
        f"股价回落时，分红继续上升    {center(i):.2f} → {center(i + 2):.2f}",
        weight="bold",
        color=TEAL,
    )
    label(vol, "实际成交（股）")
    buys = [
        a + b
        for a, b in zip(
            group(l, "chase_filled"), group(l, "chase_passive"), strict=True
        )
    ]
    vol.bar([j - 4 for j in x], buys[region], width=7, color=BLUE, label="追价买入")
    vol.bar(
        [j + 4 for j in x],
        group(l, "sprint_filled")[region],
        width=7,
        color=TEAL,
        label="快速退出",
    )
    vol.set_ylim(0, 1.15 * max(buys[region]))
    legend(vol)
    save(
        fig,
        out / "pressure-diffusion.png",
        "横轴为个人 tick。黄色标出上冲的 60 tick，青色为随后的 40 tick。主图 K 线为追价挂单组，三条线均取各自成交量加权均价。本例按形态挑选。",
    )


def plot_difference(ax, series, name, color):
    x = [int(row[0]) for row in series]
    require(len(x) > 1 and x == sorted(set(x)), "incorrect comparison order")
    values = [
        [float(row[1][k]) for row in series] for k in ("estimate", "p025", "p975")
    ]
    y, low, high = values
    ax.fill_between(x, low, high, facecolor=color, alpha=0.11, linewidth=0)
    ax.plot(x, y, lw=2.25, color=color, marker="o", ms=5, label=name)
    ax.annotate(
        f"{y[-1]:+.2f}",
        (x[-1], y[-1]),
        xytext=(9, 0),
        textcoords="offset points",
        va="center",
        ha="left",
        color=color,
        fontsize=11,
        weight="bold",
    )


def effects(root, out):
    old = records(root / "existing/duration_effects.csv")
    mixed = records(root / "mix/mix_effects.csv")
    fig, (left, right) = plt.subplots(1, 2, figsize=(14.6, 5.45), dpi=130)
    fig.subplots_adjust(left=0.06, right=0.98, top=0.705, bottom=0.203, wspace=0.17)
    fig.text(
        0.045,
        0.886,
        "从同一段行情出发，改变卖出规则",
        fontsize=20,
        weight="bold",
        color=DARK,
    )
    fig.text(
        0.046,
        0.815,
        "每个点表示相对原规则的差异，单位为百分点。阴影为按市场配对重抽的 95% 区间。",
        fontsize=11.5,
        color=MUTE,
    )
    for ax in (left, right):
        ax.grid(axis="y", color=LIGHT, lw=0.75)
        ax.axhline(0, color=SLATE, lw=1.05)
        ax.tick_params(length=0, pad=5)
        ax.set_axisbelow(True)
        ax.margins(y=0.12)
    for arm, title, color in (("unlock", "回本卖", BLUE), ("premium", "多等 2%", GOLD)):
        data = sorted(
            (int(r["horizon"]), r)
            for r in old
            if r["plan"] == "balanced800"
            and r["arm"] == arm
            and r["measure"] == "return"
        )
        require(len({r["seeds"] for _, r in data}) == 1, "different follow-up samples")
        n = data[0][1]["seeds"]
        plot_difference(left, data, title, color)
    left.set_xlim(0, 935)
    left.set_xticks([20, 100, 200, 400, 600, 800])
    left.set_xlabel("切换后经过的 tick", labelpad=7)
    label(left, "仅原套牢股主动卖出后，价格回报的变化")
    for measure, title, color in (
        ("drop40", "最大 40 tick 跌幅", TEAL),
        ("runup200", "冲高幅度", RED),
    ):
        data = sorted(
            (int(r["pct"]), r)
            for r in mixed
            if r["plan"] == "pooled" and r["measure"] == measure
        )
        require(len({r["seeds"] for _, r in data}) == 1, "different exit samples")
        m = data[0][1]["seeds"]
        plot_difference(right, data, title, color)
    right.set_xlim(-3, 119)
    right.set_xticks([0, 10, 25, 50, 75, 100])
    right.set_xlabel("追价人群中快速退出的目标比例（%）", labelpad=7)
    label(right, "追价者改为快退后，冲高和回落的变化")
    for ax in (left, right):
        ax.legend(
            ncol=2,
            loc="lower right",
            bbox_to_anchor=(1.0, 1.01),
            borderaxespad=0,
            handlelength=1.6,
            handletextpad=0.5,
            columnspacing=1.15,
            fontsize=10,
            frameon=False,
        )
    save(
        fig,
        out / "pressure-effects.png",
        f"左图跟踪满 800 tick 的同一批 {n} 个市场，对照为回本后恢复常规。右图跟踪已经加速的 {m} 个市场，观察 200 tick，对照为全员慢退出。",
    )


def cycle(root, out):
    """One late reversal with the cost pool measured before and after it."""
    b, _, log = stock(root / "participation" / "fixed-protect-630974221", 2)
    p = [x / 100 for x in prices(b)]
    waiting = [n for n, _ in locked(log)]
    require(
        len({r["mean_center"] for r in b}) == 1
        and not any(r["release_filled"] for r in log),
        "unexpected liquidation policy",
    )
    start, end = 5200, 6000
    xs = list(range(start + 10, end, 20))
    region = slice(start // 20, end // 20)

    def x(i):
        return 20 * i + 10

    fig, (ax, v, w) = canvas(
        "一次冲顶前后，等待解套的股数先降后升",
        "S2　/　种子 630974221　/　每根 20 tick，红涨绿跌　/　固定私人分红　/　亏损惜售，回本恢复常规交易　/　保留趋势止盈与追价快退",
        [3.45, 1.42, 1.45],
        size=9.35,
        space=0.48,
    )
    clock((ax, v, w), start, end, 80)
    for panel in (ax, v, w):
        panel.axvspan(5660, 5720, color=AMBER, zorder=-2)
        panel.axvspan(5720, 5760, color="#e4f3f0", zorder=-2)
    candles(ax, b[start // 5 : end // 5], 4, start)
    label(ax, "实际成交价（元）")
    ax.plot(xs, p[region], color=BLUE, lw=1.5, marker="o", ms=2, label="成交均价")
    legend(ax)
    point(ax, x(282), p[282], f"冲刺前  {p[282]:.2f}", (-90, 26), BLUE, "right")
    point(ax, x(285), p[285], f"均价峰  {p[285]:.2f}", (-69, 25), GOLD, "right")
    point(ax, x(287), p[287], f"40 tick 后  {p[287]:.2f}", (37, 34), TEAL)
    up = 100 * (p[285] / p[282] - 1)
    down = 100 * (p[287] / p[285] - 1)
    ax.text(
        0.015,
        0.88,
        f"60 tick 上冲 {up:+.1f}%     随后 40 tick 回落 {down:+.1f}%",
        transform=ax.transAxes,
        fontsize=13,
        weight="bold",
        color=DARK,
    )
    label(v, "实际成交量（股）")
    vol = group(b, "volume")
    chase = [
        a + c
        for a, c in zip(
            group(log, "chase_passive"), group(log, "chase_filled"), strict=True
        )
    ]
    v.bar(xs, vol[region], width=16, color=PALE, label="全部成交")
    v.bar([t - 3.4 for t in xs], chase[region], width=6.8, color=BLUE, label="追价买入")
    v.bar(
        [t + 3.4 for t in xs],
        group(log, "sprint_filled")[region],
        width=6.8,
        color=TEAL,
        label="快退卖出",
    )
    legend(v)
    v.text(
        0.015,
        0.80,
        f"冲刺时追价买入 {sum(chase[283:286]):,} 股，峰后 40 tick 只有 {sum(chase[286:288]):,} 股",
        transform=v.transAxes,
        fontsize=11,
        weight="bold",
        color=BLUE,
    )
    label(w, "已确认被套、还没等到回本买价的股数")
    w.fill_between(xs, waiting[region], 0, color=PURPLE, alpha=0.12)
    w.plot(xs, waiting[region], lw=2, marker="o", color=PURPLE, ms=3)
    w.set_ylim(-1000, max(waiting[region]) * 1.22)
    for i, offset in [(275, (-35, 14)), (285, (-30, 30)), (298, (-40, 3))]:
        point(w, x(i), waiting[i], f"{waiting[i]:,} 股", offset, PURPLE, "right")
    save(
        fig,
        out / "pressure-cycle.png",
        "横轴为个人 tick。待解套数在首次遇到合格买价、到期或风控中断时减少。回到成本不要求卖出。追价买方和快退卖方可能在同一笔成交中相遇。",
    )


def high_examples(root, out):
    """Show both the middle fixed-world 40-tick effect and a larger response."""
    fig, panels = plt.subplots(1, 2, figsize=(14.6, 6.6), dpi=126)
    fig.subplots_adjust(left=0.062, right=0.975, top=0.75, bottom=0.27, wspace=0.15)
    fig.text(
        0.042,
        0.914,
        "高位加速之后，快退让跌势提前了多少？",
        fontsize=20,
        weight="bold",
        color=DARK,
    )
    fig.text(
        0.043,
        0.854,
        "固定私人分红　/　同一市场在虚线处改变退出规则　/　K 线为全员快退组实际成交，每根 20 tick，红涨绿跌",
        fontsize=11.4,
        color=MUTE,
    )
    cases = ((185820067, 1, 1040), (233428127, 9, 1700))
    for col, (seed, number, start) in enumerate(cases):
        ax = panels[col]

        a, b = (
            stock(root / "high" / f"fixed-high{share}-{seed}", number)
            for share in (100, 0)
        )
        require(
            all(l[: start // 5] == r[: start // 5] for l, r in zip(a, b, strict=True)),
            "different price histories",
        )
        i = start // 20
        p, q = prices(a[0]), prices(b[0])
        fast = [v / 100 for v in p[i - 18 : i + 10]]
        slow = [v / 100 for v in q[i - 18 : i + 10]]
        xs = list(range(-350, 200, 20))
        ax.set_xlim(-360, 200)
        ax.grid(axis="y", color=LIGHT, lw=0.75)
        ax.set_axisbelow(True)
        ax.tick_params(length=0, pad=6)
        ax.axvspan(0, 40, color=AMBER, zorder=-2)
        ax.axvline(0, color=SLATE, ls="--", lw=1)
        ax.set_xticks([-360, -280, -200, -120, -40, 0, 40, 120, 200])
        candles(ax, a[0][(start - 360) // 5 : (start + 200) // 5], 4, -360)
        ax.plot(xs, fast, lw=1.8, color=BLUE, label="快退均价")
        ax.plot(xs[17:], slow[17:], lw=2, color=GOLD, label="慢退均价", ls="--")
        ax.scatter([30, 30], [fast[19], slow[19]], s=25, c=[BLUE, GOLD], zorder=5)
        label(ax, f"S{number}　种子 {seed}　/　tick {start} 切换")
        legend(ax)
        point(ax, -10, fast[17], f"{fast[17]:.2f} 元", (-60, 12), DARK, "right")
        point(ax, 30, slow[19], f"{slow[19]:.2f}", (47, 21), GOLD)
        point(
            ax,
            30,
            fast[19],
            f"{fast[19]:.2f}",
            (-56, -28 if col else -12),
            BLUE,
            "right",
        )
        left = ax.get_position().x0
        gap40 = 100 * (fast[19] - slow[19]) / fast[17]
        gap200 = 100 * (fast[-1] - slow[-1]) / fast[17]
        sold = sum(d["sprint_filled"] for d in a[2][start // 5 : start // 5 + 8])
        fig.text(
            left,
            0.157,
            f"前 40 tick 快退卖出 {sold:,} 股，收益率差 {gap40:+.2f} 个百分点",
            color=BLUE,
            fontsize=11.2,
            weight="bold",
        )
        fig.text(
            left,
            0.098,
            f"200 tick 后，快退 {fast[-1]:.2f} 元，慢退 {slow[-1]:.2f} 元，差 {gap200:+.2f} 个百分点",
            color=INK,
            fontsize=10.7,
        )
    save(
        fig,
        out / "pressure-high.png",
        "横轴为相对切换的 tick，纵轴为元。阴影是最初 40 tick。快退减慢退的收益率差均从切换前的均价计算。左图取固定分红组的中位差，右图展示一次较大差异。",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--effects",
        action="store_true",
        help="also plot the verified follow-up contrasts",
    )
    for option in ("runs", "inspections", "out"):
        parser.add_argument("--" + option, required=True, type=Path)
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True, parents=True)
    prepare()
    surge(args.runs, args.out)
    profit(args.runs, args.out)
    recovery(args.runs, args.inspections, args.out)
    diffusion(args.runs, args.out)
    if args.effects:
        effects(args.runs, args.out)
        high_examples(args.runs, args.out)
        cycle(args.runs, args.out)


if __name__ == "__main__":
    main()
