"""Render the three linked price/volume views from dividend_sell_detail."""

import numpy as np
from matplotlib.lines import Line2D
from matplotlib.patches import Patch

from script.dividend.replay.macd_plot import BLUE, INK, RED, TEAL, plt

TRIAL, VOLUME, MEDIAN, GUARD = "#E6A33C", "#66879E", "#213e56", "#8046A2"
MUTED, SHADE, PALE, RULE = "#506678", "#FFF1D8", "#DBEAF3", "#d9e2e9"


def panel(fig, rect):
    ax = fig.add_axes(rect)
    ax.set_axisbelow(True)
    ax.grid(axis="y", color=RULE, linewidth=0.65)
    ax.tick_params(length=0, labelsize=10, pad=6)
    ax.tick_params(axis="y", colors=MUTED)
    return ax


def candlesticks(ax, t, bars, width):
    take = bars[:, 4] > 0
    x = t[take]
    o, h, l, c = bars[take, :4].T / 100
    color = np.select([c > o, c < o], [RED, TEAL], default="#647e90")
    ax.vlines(x, l, h, colors=color, lw=1.1, zorder=4)
    ax.bar(
        x,
        abs(c - o),
        width * 0.68,
        bottom=np.minimum(c, o),
        edgecolor=color,
        color=color,
        lw=0.8,
        zorder=4,
    )
    ax.hlines(
        c[c == o],
        x[c == o] - 0.33 * width,
        x[c == o] + 0.33 * width,
        colors=color[c == o],
        lw=1.6,
        zorder=4,
    )


def note(ax, x, y, text, dx, dy, color=INK):
    ax.annotate(
        text,
        (x, y),
        xytext=(dx, dy),
        textcoords="offset points",
        ha="center",
        va="center",
        color=color,
        weight="bold",
        size=11,
        zorder=9,
        arrowprops={"arrowstyle": "-", "lw": 0.95, "color": color},
        bbox={"fc": "white", "alpha": 0.9, "ec": "none", "pad": 1.6},
    )


def line(color, label, dashed=False):
    return Line2D([], [], label=label, color=color, lw=1.7, ls="--" if dashed else "-")


def key(ax, handles, y=1.02):
    ax.legend(
        handles=handles,
        loc="lower right",
        bbox_to_anchor=(1, y),
        frameon=False,
        borderaxespad=0,
        handlelength=1.7,
        handletextpad=0.5,
        columnspacing=1.55,
        ncol=len(handles),
        fontsize=10,
        labelcolor=INK,
    )


def heading(fig, title, comment, right):
    fig.text(0.061, 0.934, title, size=21, weight="bold")
    fig.text(0.947, 0.936, right, ha="right", color=BLUE, size=11, weight="bold")
    fig.text(0.061, 0.885, comment, size=11.5, color=MUTED)


def save(fig, path):
    fig.savefig(path, dpi=146, facecolor="white")
    plt.close(fig)


def first(data, path):
    fig = plt.figure(figsize=(13.2, 8.0), facecolor="white")
    heading(
        fig,
        "S1     最后一根急跌放量，新增卖方没有加量",
        "第 76–80 个开市 tick 成交 345 股，前 8 根均量 230.75 股。新增卖方本根卖出 100 股，前 8 根也平均卖出 100 股。",
        "五股模拟   /   每根 5 tick",
    )
    px = panel(fig, [0.064, 0.469, 0.883, 0.327])
    vol = panel(fig, [0.064, 0.145, 0.883, 0.218])
    # Align each candle with the end of its 5-tick interval.
    x = np.arange(5, 161, 5)
    b = data["even"]["bars"][: len(x)]
    for a in (px, vol):
        a.set_xlim(0, 164)
        a.set_xticks([5, 20, 40, 60, 80, 100, 120, 140, 160])
        a.axvspan(72.5, 82.5, color=SHADE, zorder=-2)
        a.axvline(82.5, color="#B98742", ls=":", lw=1.0, zorder=2)
    px.tick_params(labelbottom=False)
    px.text(0, 1.05, "股价（元）", transform=px.transAxes, size=12, weight="bold")
    px.axhspan(27.51, 27.66, color=PALE, zorder=-3)
    px.axhline(28.76, c="#5F788C", ls=(0, (5, 4)), lw=0.85, zorder=1)
    px.text(3, 28.83, "背离高点 28.76", color=MUTED, size=10, va="bottom")
    px.text(3, 27.585, "中枢 27.51–27.66", color=BLUE, size=10, va="center")
    px.plot(x, data["control"]["bars"][: len(x), 3] / 100, c=BLUE, lw=1.65, zorder=2)
    candlesticks(px, x, b, 5)
    px.set_ylim(26.66, 30.48)
    px.set_yticks([27, 27.5, 28, 28.5, 29, 29.5, 30])
    key(
        px,
        [
            Patch(color=RED, label="匀速卖出局 · 阳线"),
            Patch(color=TEAL, label="阴线"),
            line(BLUE, "原局收盘价"),
        ],
    )
    note(px, 80, 27.06, "最低 27.06", 54, -9, TEAL)
    note(px, 70, 27.97, "27.97", -46, -4)
    px.text(86, 28.49, "新增卖方已停手", color="#94601E", size=10, weight="bold")
    note(px, 125, b[24, 3] / 100, "收回中枢上沿", 55, -42, BLUE)
    vol.text(0, 1.065, "成交量（股）", transform=vol.transAxes, size=12, weight="bold")
    key(
        vol,
        [
            Patch(color=VOLUME, label="原有账户之间"),
            Patch(color=TRIAL, label="新增卖方成交"),
            line(MEDIAN, "此前 8 根均量", True),
        ],
        1.03,
    )
    old = b[:, 4] + b[:, 8]
    vol.bar(x, old, width=3.55, color=VOLUME, zorder=2)
    vol.bar(x, -b[:, 8], bottom=old, width=3.55, color=TRIAL, zorder=2)
    vol.plot(
        x[8:], [b[i - 8 : i, 4].mean() for i in range(8, len(x))], c=MEDIAN, lw=1.4, ls="--", zorder=3
    )
    vol.set_ylim(0, 457)
    vol.set_yticks([0, 100, 200, 300, 400])
    for i in [14, 15, 17, 19]:
        vol.text(
            x[i],
            b[i, 4] + 10,
            str(b[i, 4]),
            ha="center",
            size=10.5,
            weight="bold",
            color="#9F5B00" if i == 15 else INK,
        )
    fig.text(
        0.064,
        0.062,
        "停卖后 4 根均量仍有 323 股，三家大户合计净买入 414 股。",
        size=11,
        color=INK,
        weight="bold",
    )
    fig.text(0.947, 0.062, "横轴为 T433974 确认后经过的开市 tick", size=10, ha="right", color=MUTED)
    save(fig, path)


def late(data, path):
    fig = plt.figure(figsize=(14.2, 7.5), facecolor="white")
    heading(
        fig,
        "S1     后半程的两次急跌与最后一次回落",
        "每一栏独立读价。淡黄区的每根均量与它之前连续 8 根比较，虚线标出这 8 根的均量。",
        "原局与匀速卖出局   /   每根 5 tick",
    )
    # The marker at 36.03 is an intrabar high. Use all complete bars *after*
    # it, not a partial candle that also contains the advance to the high.
    cases = [
        ("even", 1260, 1390, 1325, 1345, "匀速卖出局 · 急跌", 1345, 32.90, "低点 32.90"),
        ("control", 1400, 1530, 1465, 1480, "原局 · 右侧急跌", 1480, 32.61, "低点 32.61"),
        ("even", 1470, 1600, 1565, 1600, "匀速卖出局 · 见顶后", 1565, 36.03, "高点 36.03"),
    ]
    for j, (name, left, right, start, end, label, t, price, text) in enumerate(cases):
        xx = 0.05 + j * 0.318
        px = panel(fig, [xx, 0.465, 0.268, 0.277])
        vol = panel(fig, [xx, 0.162, 0.268, 0.20])
        all_bars = data[name]["bars"]
        x = np.arange(left + 5, right + 5, 5)
        bars = all_bars[left // 5 : right // 5]
        avg = all_bars[start // 5 - 8 : start // 5, 4].mean()
        sell = all_bars[start // 5 : end // 5, 4].mean()
        fig.text(xx, 0.813, label, weight="bold", size=12.5)
        fig.text(
            xx + 0.268,
            0.813,
            f"{sell / avg:.2f} 倍",
            weight="bold",
            size=14,
            ha="right",
            color="#A35606" if sell > avg else TEAL,
        )
        fig.text(
            xx,
            0.767,
            f"+{start + 1} 到 +{end}     均量 {sell:.1f} 股   /   前 8 根 {avg:.1f} 股",
            size=9.4,
            color=MUTED,
        )
        for ax in (px, vol):
            ax.set_xlim(left + 1, right + 4)
            ax.axvspan(start + 2.5, end + 2.5, color=SHADE, zorder=-1)
            ax.set_xticks(np.arange(left + 10, right + 1, 30))
        px.tick_params(labelbottom=False)
        candlesticks(px, x, bars, 5)
        lo = bars[:, 2].min() / 100
        hi = bars[:, 1].max() / 100
        px.set_ylim(lo - (hi - lo) * 0.27, hi + (hi - lo) * 0.29)
        note(px, t, price, text, -47 if j == 2 else 29, 16 if j == 2 else -16, BLUE if j == 2 else TEAL)
        vol.bar(x, bars[:, 4], width=3.45, color=VOLUME)
        vol.set_ylim(0, bars[:, 4].max() * 1.28)
        vol.axhline(avg, c=MEDIAN, ls="--", lw=1.1)
        q = np.argmax(bars[:, 4])
        vol.text(
            x[q],
            bars[q, 4] + vol.get_ylim()[1] * 0.05,
            str(bars[q, 4]),
            ha="center",
            weight="bold",
            size=10,
        )
        fig.text(xx, 0.397, "成交量（股）", weight="bold", size=10.5)
    fig.text(
        0.05,
        0.063,
        "上排为股价（元），横轴为确认后经过的开市 tick。匀速卖出局在第 80 个 tick 停手，此后不回购。",
        size=10.5,
        color=MUTED,
    )
    save(fig, path)


def decisions(data, path):
    fig = plt.figure(figsize=(13.1, 8.4), facecolor="white")
    heading(
        fig,
        "S1     两次暂停，实际少卖 35 股",
        "两局前 73 个 tick 逐笔一致。第 74 个 tick 买一价为 27.70 元，低于动态卖方的 27.72 元底价。",
        "同一开局   /   每根 1 tick",
    )
    x = np.arange(67, 85)
    for j, (name, title) in enumerate([("even", "匀速卖出"), ("guarded", "动态卖出")]):
        left = 0.058 + j * 0.479
        d = data[name]
        ticks = d["ticks"][66:84]
        bids = np.asarray(d["bids"])[66:80]
        px = panel(fig, [left, 0.516, 0.412, 0.24])
        volume = panel(fig, [left, 0.317, 0.412, 0.123])
        seller = panel(fig, [left, 0.129, 0.412, 0.108])
        total = int(-d["ticks"][:, 8].sum())
        fig.text(left, 0.794, title, size=15, weight="bold", color=INK if not j else GUARD)
        fig.text(
            left + 0.412, 0.795, f"80 tick 累计卖出 {total:,} 股", size=11.5, ha="right", color=MUTED
        )
        for ax in (px, volume, seller):
            ax.set_xlim(66.3, 84.8)
            ax.set_xticks(x)
            ax.axvline(80.5, ls="--", lw=0.85, zorder=1, c="#7a91a3")
            for t in (74, 79):
                ax.axvspan(t - 0.5, t + 0.5, color=SHADE, zorder=-2)
            if ax != seller:
                ax.tick_params(labelbottom=False)
        px.set_ylim(26.91, 28.23)
        px.set_yticks([27, 27.3, 27.6, 27.9, 28.2])
        px.axhspan(27.51, 27.66, color=PALE, zorder=-3)
        candlesticks(px, x, ticks, 1)
        if j:
            px.axhline(27.72, c=GUARD, lw=1.0, ls="--", zorder=1)
            px.text(66.7, 27.75, "限价 27.72", color=GUARD, size=10)
            note(px, 74, 27.51, "最低 27.51", -26, -34, TEAL)
            note(px, 80, 27.72, "收 27.72", 26, 35, GUARD)
        else:
            note(px, 80, 27.06, "6 股成交在 27.06", -55, -10, TEAL)
            note(px, 76, 27.12, "27.12", -40, 25, INK)
        volume.text(0, 1.12, "总成交量（股）", transform=volume.transAxes, size=10.8, weight="bold")
        key(
            volume,
            [Patch(color=VOLUME, label="原有账户之间"), Patch(color=TRIAL, label="新增卖方")],
            1.02,
        )
        between = ticks[:, 4] + ticks[:, 8]
        volume.bar(x, between, width=0.69, color=VOLUME, zorder=2)
        volume.bar(x, -ticks[:, 8], width=0.69, bottom=between, color=TRIAL, zorder=2)
        volume.set_ylim(0, 126)
        volume.set_yticks([0, 50, 100])
        seller.text(0, 1.16, "新增卖方（股）", transform=seller.transAxes, size=10.8, weight="bold")
        key(seller, [Patch(color="#C9D4DD", label="委托"), Patch(color=GUARD, label="成交")], 1.04)
        seller.bar(bids[:, 0] - 0.18, bids[:, 7], width=0.36, color="#C9D4DD", zorder=2)
        seller.bar(x[:14] + 0.18, -ticks[:14, 8], width=0.36, color=GUARD, zorder=2)
        seller.set_yticks([0, 20, 40])
        seller.set_ylim(0, 47)
        if j:
            for t in [74, 79]:
                seller.text(t, 5, "停", ha="center", color="#975300", size=10, weight="bold")
    fig.text(
        0.058,
        0.038,
        "淡黄列标出 +74 与 +79。虚线右侧是卖出期结束后的成交，蓝色横带是原中枢。",
        size=10.6,
        color=MUTED,
    )
    fig.text(0.949, 0.038, "横轴为确认后经过的开市 tick", size=10.6, ha="right", color=MUTED)
    save(fig, path)
