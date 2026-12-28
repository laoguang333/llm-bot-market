"""One local 5-tick overview and a magnified 1-tick view of the same S1 tape."""

import numpy as np

from script.dividend.replay.macd_plot import BLUE, GOLD, INK, RED, TEAL, candles_on, plt, style

GREY = "#4e6979"
PURPLE = "#804495"


def callout(ax, x, y, label, dx, dy, color=INK):
    ax.annotate(
        label,
        (x, y),
        xytext=(x + dx, y + dy),
        va="center",
        ha="center",
        fontsize=11,
        color=color,
        weight="bold",
        bbox={"fc": "white", "ec": "none", "pad": 1.4, "alpha": 0.91},
        arrowprops={"arrowstyle": "-", "lw": 0.85, "color": color},
    )


def plot(folder, data, raw, old, small, anchors):
    start, end = 438315, 438549
    detail = data[(data["tick"] >= start) & (data["tick"] <= end)]
    n = len(detail)
    x = np.arange(n)
    ticks = data["tick"][4::5]
    p1, p2, p3, p4, p5, p6, p7, p8 = [(t - start, v / 100) for t, v in anchors]
    fig = plt.figure(figsize=(15.5, 11.2), facecolor="white")
    fig.text(0.056, 0.944, "S1   两次回到 23.97 元，成交方向相反", weight="bold", size=23)
    fig.text(
        0.954,
        0.947,
        "五股原局     /     第 365～366 天     /     价格单位为元",
        ha="right",
        size=11,
        color=GREY,
    )
    fig.text(0.057, 0.891, "5 tick   下跌中枢与反弹全景", size=14, weight="bold")
    fig.text(0.955, 0.892, "灰色区域在下图展开，蓝色虚线延伸原中枢边界", ha="right", size=11, color=GREY)
    top = fig.add_axes([0.057, 0.67, 0.90, 0.20])
    mid = fig.add_axes([0.057, 0.295, 0.90, 0.284])
    flow = fig.add_axes([0.057, 0.096, 0.9, 0.134])
    candles_on(top, raw[:178])

    def loc(t):
        return int(ticks.searchsorted(t))

    top.axvspan(loc(start) - 0.5, loc(end) + 0.5, color="#d3dee6", lw=0, alpha=0.5, zorder=0)
    top.set_ylim(23.05, 26.90)
    top.fill_between(
        [loc(437739), loc(438129)],
        old[0] / 100,
        old[1] / 100,
        fc="#aed2f8",
        ec=BLUE,
        alpha=0.7,
        lw=1,
        zorder=0,
    )
    for price in old:
        top.hlines(price / 100, loc(438129), loc(438549), colors=BLUE, ls=":", lw=1)
    callout(top, loc(437624), 26.07, "局部前高 26.07", 6, 0.49)
    callout(top, loc(438209), 23.58, "23.58", 0, -0.31, TEAL)
    callout(top, loc(438364), 24.54, "反弹 24.54", -3, 0.81)
    callout(top, loc(438699), 26.23, "收复 26.07", -14, 0.34, RED)
    top.text(
        loc(438044), 25.26, "原中枢   24.10～24.48", size=12, color=BLUE, weight="bold", ha="center"
    )
    top.plot(
        [loc(t) for t in [437739, 438029, 438084, 438129]],
        [23.78, 24.52, 24.10, 24.48],
        lw=1.1,
        color=BLUE,
        marker="o",
        ms=3,
    )
    top.set_yticks([23.5, 24.5, 25.5, 26.5])
    fig.text(0.057, 0.607, "1 tick   反弹末段的三笔重叠与两次回踩", size=14, weight="bold")
    fig.text(0.954, 0.61, "蓝色为原中枢价带，橙色为反弹中的小中枢", size=11, color=GREY, ha="right")
    style(mid, n)
    style(flow, n)
    mid.set_ylim(23.76, 25.06)
    mid.axhspan(old[0] / 100, old[1] / 100, fc="#edf5ff", ec="none", zorder=0)
    for price in old:
        mid.axhline(price / 100, color=BLUE, lw=0.9, ls="--", alpha=0.72)
    for ax in (mid, flow):
        ax.axvspan(p1[0], p4[0], color="#ffead0", lw=0, alpha=0.36, zorder=0)
        for pos in (p1, p4, p5, p6, p7, p8):
            ax.axvline(pos[0], color="#c4d1da", ls=":", lw=0.9, zorder=0)
    mid.fill_between(
        [p1[0], p4[0]], small[0] / 100, small[1] / 100, color="#ffdba5", ec=GOLD, lw=1, zorder=1
    )
    mid.hlines(small[1] / 100, p4[0], p6[0] + 7, colors=GOLD, lw=1, ls=":")
    good = detail["volume"] > 0
    o, h, l, c = [detail[k][good] / 100 for k in ("open", "high", "low", "close")]
    color = np.where(c >= o, RED, TEAL)
    mid.vlines(x[good], l, h, colors=color, lw=1)
    mid.bar(x[good], np.maximum(abs(c - o), 0.003), bottom=np.minimum(c, o), width=0.74, color=color)
    mid.plot(*zip(p1, p2, p3, p4, strict=True), color=GOLD, lw=1.25, marker="o", ms=3)
    callout(mid, 438450 - start, 24.28, "短暂越过 24.23", 2, 0.28, GREY)
    mid.set_yticks([23.97, 24.10, 24.23, 24.48, 24.68, 24.84, 25.00])
    mid.text(6, 24.84, "原中枢  24.10～24.48", color=BLUE, fontsize=12, weight="bold")
    mid.text(
        (p1[0] + p4[0]) / 2,
        24.83,
        "小中枢  24.07～24.23",
        color=GOLD,
        size=12,
        weight="bold",
        ha="center",
    )
    callout(mid, 438347 - start, 23.97, "23.97   轮动户主动卖出 6 股", -3, -0.126, TEAL)
    callout(mid, *p2, "23.97   北辰主动买入 10 股", 0, -0.126, RED)
    callout(mid, *p1, "24.45", 5, 0.17, GOLD)
    callout(mid, *p3, "24.23", 1, 0.18, GOLD)
    callout(mid, *p4, "24.07", 5, -0.14, GOLD)
    callout(mid, *p5, "24.48", -3, 0.16, BLUE)
    callout(mid, *p6, "24.26   守住小中枢", 7, -0.29, GOLD)
    callout(mid, *p7, "24.84", -7, 0.145)
    callout(mid, *p8, "24.68   守住原中枢", -10, -0.30, BLUE)
    fig.text(0.057, 0.25, "三笔起点之后累计净买入（股）", size=13, weight="bold")
    fig.text(0.321, 0.25, "三家大户", weight="bold", color=BLUE, size=12)
    fig.text(0.41, 0.25, "轮动组", weight="bold", color=PURPLE, size=12)
    fig.text(0.955, 0.25, "横轴为原局 tick，1 tick 图保留无成交的时隙", color=GREY, size=11, ha="right")
    start_x = p1[0]
    flows = [
        (sum(detail[key] for key in ("fund_tide", "fund_north", "fund_south")), BLUE),
        (detail["rotation"], PURPLE),
    ]
    flow.hlines(0, start_x, n, color=GREY, lw=0.7)
    for values, line in flows:
        y = np.r_[0, np.cumsum(values[start_x + 1 :])]
        flow.plot(x[start_x:], y, lw=2, color=line)
        v = y[p4[0] - start_x]
        flow.text(
            p4[0] - 1.4, v + np.sign(v) * 480, f"{v:+,}", ha="right", color=line, size=11, weight="bold"
        )
    flow.set_yticks([-2000, 0, 2000])
    flow.set_ylim(-2550, 3100)
    during = detail[start_x + 1 : p4[0] + 1]
    flow.text(6, 1130, "小中枢形成期间的直接成交", size=11, color=GREY)
    flow.text(
        6,
        100,
        f"轮动组卖给大户  {during['rotation_to_funds'].sum():,} 股",
        weight="bold",
        size=11.7,
        color=BLUE,
        bbox={"fc": "white", "ec": "none", "pad": 1},
    )
    flow.text(
        6, -1010, f"大户卖给轮动组  {during['funds_to_rotation'].sum():,} 股", size=11.7, color=PURPLE
    )
    marks = [438347, 438390, 438402, 438431, 438442, 438477, 438486, 438527, 438541]
    flow.set_xticks(np.array(marks) - start, marks)
    flow.tick_params(axis="x", labelsize=9.5, pad=6)
    fig.text(
        0.057,
        0.029,
        "中枢按各自周期的三笔重叠近似划分。两次 23.97 的方向取该价位实际成交的主动方。累计净买入以 T438390 结束时为零。",
        color=GREY,
        size=10.6,
    )
    fig.savefig(folder / "rebound.png", dpi=130)
    plt.close(fig)
