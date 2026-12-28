"""Plot original five-tick candles at equal horizontal spacing. No path resampling."""

import csv

import numpy as np

from script.dividend.analysis.liquidity import require
from script.dividend.replay.macd_plot import BLUE, GOLD, INK, RED, TEAL, plt, style
from script.dividend.analysis.episodes.s1_episode import DEST

GREY = "#536979"
SPINE = "#a5b5c3"


def label(ax, at, y, text, dx, dy, colour=INK):
    ax.annotate(
        text,
        (at, y),
        xytext=(dx, dy),
        textcoords="offset points",
        ha="center",
        va="center",
        color=colour,
        weight="bold",
        fontsize=10.5,
        zorder=8,
        bbox={"fc": "white", "ec": "none", "alpha": 0.94, "pad": 1.3},
        arrowprops={"arrowstyle": "-", "lw": 0.85, "color": colour, "shrinkA": 1, "shrinkB": 2},
    )


def panel(fig, rows, base, first):
    def col(k):
        return np.array([int(row[k]) for row in rows])

    points = {r["pivot"]: i for i, r in enumerate(rows) if r["pivot"]}
    a, b, c, d, t = (points[k] for k in "abcdt")
    o, h, l, cl = [col(k) / 100 for k in ("open", "high", "low", "close")]
    v, flow = col("volume"), col("rotation")
    xx = col("offset") / 5
    require(len(xx) == 80 and np.all(np.diff(xx) == 1) and xx[t] == 0, "unexpected chart clock")
    lo, hi = max(l[b], l[d]), min(h[a], h[c])
    floor = l[a : t + 1].min()
    p, vax, net = [
        fig.add_axes([0.071, base + y, 0.887, height])
        for y, height in ((0.149, 0.19), (0.081, 0.059), (0, 0.068))
    ]
    for ax in (p, vax, net):
        style(ax, len(xx))
        ax.set_xlim(-39.8, 40.8)
        for i in np.flatnonzero(np.diff(col("tick")) > 5):
            ax.axvline(xx[i] + 0.5, ls=":", color=SPINE, lw=1.0)
        ax.axvspan(0.5, 40.8, color="#f4f7fa", ec="none", zorder=-3)
        ax.axvline(0.5, color=GOLD, ls="--", lw=1.35, zorder=3)
    p.fill_between([xx[a] - 0.5, 0.5], lo, hi, color="#ffe7ac", alpha=0.68, zorder=0)
    p.hlines([h[c], floor], 0.5, 40.7, color=SPINE, linestyle="--", lw=1.1)
    co = np.where(cl >= o, RED, TEAL)
    p.vlines(xx, l, h, color=co, lw=1.05)
    p.bar(
        xx,
        np.maximum(abs(cl - o), 0.007),
        bottom=np.minimum(o, cl),
        color=co,
        width=0.7,
        edgecolor=co,
        lw=0.45,
    )
    p.set_ylim(*((21.53, 23.90) if first else (29.16, 30.88)))
    p.set_yticks([21.8, 22.2, 22.6, 23.0, 23.4, 23.8] if first else [29.4, 29.7, 30.0, 30.3, 30.6])
    p.set_ylabel("元", fontsize=10.5, rotation=0, labelpad=15, color=GREY)
    title = "S1    轮动组恢复买入后，走出中枢" if first else "S2    五股原局中最相似的下破案例"
    fig.text(0.071, base + 0.357, title, fontsize=14, weight="bold", color=INK)
    fig.text(
        0.958,
        base + 0.358,
        "三笔均量    "
        + "  →  ".join(f"{v[i + 1 : j + 1].mean() / 5:.1f}" for i, j in ((a, b), (b, c), (c, d)))
        + "   股 / tick",
        ha="right",
        fontsize=11.2,
        color=GREY,
    )
    for i, price, dx, dy in (
        (a, h[a], 8, 26),
        (b, l[b], -5, -21),
        (c, h[c], 0, 24),
        (d, l[d], -12, -21),
    ):
        label(p, xx[i], price, f"{price:.2f}", dx, dy)
    if first:
        label(p, 7, l[t + 7], "再探 22.03", 21, -22, GOLD)
        label(p, 19, cl[t + 19], "买一抬到 22.40", 44, -29, BLUE)
        label(p, 40, cl[-1], f"收 {cl[-1]:.2f}", -7, 24)
    else:
        i = a + l[a:b].argmin()
        label(p, xx[i], l[i], "实低 29.74", 3, -26, GREY)
        label(p, 19, h[t + 19], "反弹未过 30.52", 6, 25, BLUE)
        label(p, 40, cl[-1], f"收 {cl[-1]:.2f}", -14, -24)
    p.text(
        0.515,
        0.925,
        f"T{rows[t]['tick']}   首次确认",
        transform=p.transAxes,
        color=GOLD,
        fontsize=10.3,
        ha="left",
        va="center",
        bbox={"fc": "white", "ec": "none", "alpha": 0.9, "pad": 1.5},
    )
    vax.bar(xx, v, color=co, width=0.73, alpha=0.9)
    vax.set_ylim(0, 510)
    vax.set_yticks([0, 200, 400])
    vax.set_ylabel("成交股数", fontsize=10.5, labelpad=9, color=GREY)
    net.bar(xx, flow, color=np.where(flow >= 0, BLUE, GOLD), width=0.74)
    net.axhline(0, color=SPINE, lw=0.7)
    net.set_ylim(*((-120, 425) if first else (-350, 320)))
    net.set_yticks([0, 200] if first else [-200, 0, 200])
    net.set_ylabel("轮动净买", fontsize=10.5, labelpad=9, color=GREY)
    net.set_xticks(np.arange(-35, 41, 5), [str(k) if k <= 0 else f"+{k}" for k in range(-175, 201, 25)])
    for s, amt, pos in (
        ("三笔至确认", flow[a + 1 : t + 1].sum(), 0.014),
        ("随后 200 tick", flow[t + 1 :].sum(), 0.517),
    ):
        net.text(
            pos,
            0.87,
            f"{s}   {amt:+,} 股",
            color=BLUE if amt >= 0 else GOLD,
            weight="bold",
            transform=net.transAxes,
            ha="left",
            va="center",
            fontsize=10.6,
            bbox={"fc": "white", "ec": "none", "alpha": 0.92, "pad": 1.3},
        )


def draw():
    with (DEST / "bottom-bars.csv").open(encoding="utf8") as f:
        bars = list(csv.DictReader(f))
    fig = plt.figure(figsize=(15, 12.6), facecolor="white")
    fig.text(0.04, 0.959, "同样是二次回落，买方后来怎样了？", color=INK, weight="bold", fontsize=21)
    fig.text(
        0.96,
        0.961,
        "每根 5 tick    /    红涨绿跌    /    横轴为距首次确认的交易 tick",
        color=GREY,
        fontsize=11.3,
        ha="right",
    )
    fig.text(
        0.04,
        0.925,
        "金色区是三笔重叠价带。竖线右侧是当时未知的走势，灰色虚线为反弹高点和实际最低价。下方蓝柱为轮动户净买，棕柱为净卖。",
        color=GREY,
        fontsize=11.7,
    )
    for k, y in (("S1", 0.508), ("S2", 0.068)):
        panel(fig, [r for r in bars if r["stock"] == k], y, k == "S1")
    fig.text(
        0.071,
        0.014,
        "S1 是大户仍暂停新买单的分支。S2 是原局留出期的相似失败样本。两图保留逐根 K 线，价格纵轴分别标度。",
        fontsize=10.1,
        color=GREY,
    )
    fig.savefig(DEST / "bottoms.png", dpi=145)
    plt.close(fig)


def forks():
    """Only the second intervention changes. Preserve the identical left side."""
    with (DEST / "rotation-paths.csv").open(encoding="utf8") as f:
        rows = list(csv.DictReader(f))
    with (DEST / "rotation-pause.csv").open(encoding="utf8") as f:
        stats = {r["path"]: r for r in csv.DictReader(f)}
    paths = (
        ("restored", "照常报价，可以吃卖单"),
        ("passive", "只挂买单，允许提高买一"),
        ("join_bid", "只能按买一或更低价排队"),
    )

    def data(name):
        return np.array(
            [
                [int(row[k]) for k in ("end", "open", "high", "low", "close", "volume")]
                for row in rows
                if row["path"] == name and int(row["end"]) <= 375
            ]
        )

    tapes = [data(name) for name, _ in paths]
    require(
        all(len(z) == 75 and np.array_equal(tapes[0][:41], z[:41]) and z[:, 5].min() > 0 for z in tapes),
        "unequal starting tapes or missing trades",
    )
    hi = max(x[:, 2].max() for x in tapes) / 100
    lo = min(x[:, 3].min() for x in tapes) / 100
    volmax = max(x[:, 5].max() for x in tapes)
    fig = plt.figure(figsize=(14.7, 11.7), facecolor="white")
    fig.text(0.045, 0.955, "同一段中枢，轮动户怎样报价才走得出去？", size=21, weight="bold", color=INK)
    fig.text(0.955, 0.956, "S1    /    第 367 天    /    每根 5 tick", size=11.5, color=GREY, ha="right")
    fig.text(
        0.045,
        0.924,
        "前 205 tick 逐笔相同。竖线后只改变轮动户的新买单，原有挂单、卖单和其他交易者照常。三图共用价格和成交量刻度。",
        size=11.8,
        color=GREY,
    )
    for i, ((key, title), z) in enumerate(zip(paths, tapes, strict=True)):
        base = 0.657 - 0.291 * i
        x = z[:, 0]
        o, h, l, c = z[:, 1:5].T / 100
        v = z[:, 5]
        co = np.where(c >= o, RED, TEAL)
        meta = stats[key]
        fig.text(0.075, base + 0.217, title, size=14, color=INK, weight="bold")
        totals = [int(meta[k]) for k in ("rotation_active", "rotation_passive", "rotation_lift")]
        fig.text(
            0.94,
            base + 0.218,
            f"后 170 tick    轮动主动买 {totals[0]:,} 股    /    挂单接 {totals[1]:,} 股    /    抬高买一 {totals[2]} tick",
            color=GREY,
            size=11.2,
            ha="right",
        )
        p = fig.add_axes([0.075, base + 0.059, 0.866, 0.137])
        vol = fig.add_axes([0.075, base, 0.866, 0.05])
        for ax in (p, vol):
            style(ax, len(z))
            ax.set_xlim(1, 393)
            ax.axvspan(207.5, 393, facecolor="#f3f7fb", zorder=-2)
            ax.axvline(207.5, ls="--", color=GOLD, lw=1.2)
        p.fill_between([32.5, 207.5], 22.03, 22.33, color="#fde2a9", alpha=0.8, zorder=-1)
        p.hlines(22.47, 110, 377.5, lw=0.95, color="#88a0b5", ls="--")
        p.vlines(x, l, h, color=co, linewidth=1.0)
        p.bar(
            x,
            np.maximum(abs(c - o), 0.009),
            bottom=np.minimum(c, o),
            color=co,
            width=3.5,
            edgecolor=co,
            lw=0.45,
        )
        p.set_ylim(lo - 0.32, hi + 0.25)
        p.set_ylabel("价格 / 元", fontsize=10.2, color=GREY)
        p.text(379, c[-1], f"{c[-1]:.2f}", va="center", color=BLUE, weight="bold", size=11)
        label(p, 110, 22.47, "前高 22.47", 0, 18, INK)
        label(p, 205, 22.03, "22.03", -23, -20, GOLD)
        vol.bar(x, v, color=co, width=3.55, alpha=0.9)
        vol.set_ylim(0, volmax * 1.08)
        vol.set_ylabel("成交股数", fontsize=10.2, color=GREY)
        vol.set_xticks([5, 35, 60, 85, 110, 140, 165, 185, 205, 230, 250, 265, 290, 310, 335, 355, 375])
    fig.text(
        0.075,
        0.017,
        "横轴为当日交易 tick。金色为 22.03～22.33 的重叠价带，灰色虚线是反弹前高。右端标出第 375 tick 收盘价。",
        size=10.4,
        color=GREY,
    )
    fig.savefig(DEST / "rotation-quote.png", dpi=140)
    plt.close(fig)


if __name__ == "__main__":
    draw()
    forks()
