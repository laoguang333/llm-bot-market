"""Candle and matched per-tick volume panels for the S1 episode."""

import numpy as np

from script.dividend.analysis.liquidity import require
from script.dividend.replay.macd_plot import BLUE, GOLD, INK, RED, TEAL, plt, style
from script.dividend.analysis.episodes.s1_centers import OPEN0, candles, segment, select
from script.dividend.analysis.episodes.s1_episode import DEST
from script.dividend.replay.s1_episode_plot import GREY

LAYOUT = {
    "rotation": (
        "只恢复轮动组",
        OPEN0,
        OPEN0 + 375,
        (21.69, 23.83),
        [21.90, 22.03, 22.33, 22.80, 23.20, 23.60],
        [5, 35, 85, 110, 155, 205, 265, 320, 375],
        (0.4, -0.23, 0.31, -0.24),
    ),
    "joint": (
        "两组都恢复",
        OPEN0 + 600,
        OPEN0 + 759,
        (27.47, 28.81),
        [27.60, 27.98, 28.16, 28.40, 28.60],
        [601, 627, 650, 662, 693, 720, 740, 759],
        (-0.16, 0.23, -0.24, 0.24),
    ),
    "fall": (
        "下跌中的中枢",
        437589,
        438234,
        (23.13, 26.43),
        [23.58, 24.10, 24.48, 25, 25.50, 26],
        [437594, 437624, 437674, 437739, 438029, 438084, 438129, 438169, 438209],
        (-0.38, 0.52, -0.46, 0.46),
    ),
    "rebound": (
        "反弹中的小中枢",
        438355,
        438504,
        (23.77, 24.74),
        [23.97, 24.07, 24.23, 24.45, 24.60],
        [438356, 438375, 438390, 438402, 438431, 438442, 438460, 438477, 438486, 438504],
        (0.15, -0.13, 0.17, -0.19),
    ),
}


def tag(ax, x, y, text, dx, dy, color):
    ax.annotate(
        text,
        (x, y),
        xytext=(x + dx, y + dy),
        ha="center",
        va="center",
        size=10.8,
        weight="bold",
        color=color,
        bbox={"fc": "white", "ec": "none", "pad": 1.3, "alpha": 0.92},
        arrowprops={"arrowstyle": "-", "color": color, "lw": 0.95},
        zorder=9,
    )


def panel(fig, y0, z, tape, data):
    title, left, right, limits, levels, labels, offsets = LAYOUT[z.name]
    raw = segment(candles(tape, z.width), left, right)
    active = raw["volume"] > 0
    x = np.arange(len(raw))
    times = raw["tick"]
    off = 0 if z.path == "base" else OPEN0

    def pos(t):
        i = int(np.searchsorted(times, t))
        require(i < len(times) and times[i] == t, "misaligned candle")
        return i

    points = np.array([pos(t) for t in z.ends])
    prices = np.array(z.prices) / 100
    lo, hi = np.array(z.band) / 100
    color = BLUE if z.name in ("fall", "joint") else GOLD
    shade = "#dceaff" if color == BLUE else "#ffebc7"
    caption = f"{title}    ·    {z.width} tick K 线    ·    三笔重叠 {lo:.2f}～{hi:.2f} 元"
    fig.text(0.063, y0 + 0.334, caption, fontsize=14, weight="bold", color=INK)

    def get(phase):
        return data[z.name, phase]

    if z.path == "base":
        parts = [float(get(f"leg{i}")["per_tick"]) for i in (1, 2, 3)]
        stat = "三笔均量    " + "  →  ".join(f"{v:.1f}" for v in parts) + "   股 / tick"
    else:
        vol, post = (int(get(k)["volume"]) for k in ("overlap", "next"))
        stat = f"前后各 {get('overlap')['elapsed']} tick     {vol:,} → {post:,} 股   （{post / vol - 1:+.1%}）"
    fig.text(0.955, y0 + 0.335, stat, ha="right", color=color, fontsize=12.4, weight="bold")
    price = fig.add_axes([0.064, y0 + 0.111, 0.89, 0.203])
    volume = fig.add_axes([0.064, y0, 0.89, 0.095])
    for ax in (price, volume):
        style(ax, len(x))
        ax.set_xlim(-0.68, len(x) - 0.32)
        for j in points:
            ax.axvline(j + 0.5, color="#bacbd4", lw=0.9, ls=":", zorder=0)
        ax.axvline(points[-1] + 0.5, color=color, lw=0.95, ls="--", zorder=0)
        if z.name == "fall":
            ax.axvline(pos(437759) + 0.5, color=GREY, ls="--", lw=0.9, zorder=1)
    price.set_ylim(*limits)
    price.set_yticks(levels, [f"{p:.2f}" for p in levels])
    price.fill_between([points[0] + 0.5, points[-1] + 0.5], lo, hi, color=shade, zorder=0.2)
    for p in (lo, hi):
        price.hlines(p, points[0] + 0.5, points[-1] + 0.5, colors=color, lw=1, alpha=0.78)
        price.hlines(p, points[-1] + 0.5, len(x), colors=color, lw=0.8, ls=":", alpha=0.9)
    o, h, l, c = [raw[k][active] / 100 for k in ("open", "high", "low", "close")]
    cs = np.where(c >= o, RED, TEAL)
    price.vlines(x[active], l, h, colors=cs, lw=1)
    price.bar(x[active], np.maximum(np.abs(o - c), 0.004), bottom=np.minimum(o, c), color=cs, width=0.71)
    price.plot(
        points,
        prices,
        lw=1.45,
        marker="o",
        ms=4,
        markeredgecolor="white",
        markeredgewidth=0.5,
        color=color,
        zorder=6,
    )
    for i, (a, p, delta) in enumerate(zip(points, prices, offsets, strict=True)):
        tag(price, a, p, f"{p:.2f}", 0, delta, color)
    if z.name == "rotation":
        hit = int(get("retests")["end"]) - off
        tag(
            price,
            pos(off + ((hit + 4) // 5) * 5),
            hi,
            f"第 {hit} tick 最后触及 {hi:.2f}",
            -3,
            -0.43,
            GREY,
        )
        price.text(
            0.034,
            0.84,
            f"""轮动组净买    {int(get("overlap")["rotation"]):,} → {int(get("next")["rotation"]):,} 股""",
            transform=price.transAxes,
            color=GREY,
            fontsize=11.7,
            weight="bold",
        )
    elif z.name == "fall":
        tag(price, pos(438209), 23.58, "23.58", 0, -0.27, GREY)
        price.text(pos(437759) + 1, 26.05, "次日开盘", size=10, color=GREY)
    elif z.name == "rebound":
        tag(price, pos(438486), 24.26, "回踩 24.26", -2, -0.26, GREY)
    elif z.name == "joint":
        price.text(
            0.034,
            0.84,
            f"""大户净买    {int(get("overlap")["funds"]):,} → {int(get("next")["funds"]):,} 股""",
            transform=price.transAxes,
            color=GREY,
            fontsize=11.7,
            weight="bold",
        )
        price.text(
            0.804,
            0.20,
            f"""轮动组从净买 {int(get("overlap")["rotation"]):,} 股\n转为净卖 {-int(get("next")["rotation"]):,} 股""",
            transform=price.transAxes,
            color=GREY,
            fontsize=11.25,
            linespacing=1.45,
            ha="center",
        )

    avg = raw["volume"] / z.width
    selling = raw["active_sell"] / z.width
    volume.axvspan(points[0] + 0.5, points[-1] + 0.5, color=shade, alpha=0.56, lw=0)
    volume.bar(x, selling, width=0.79, color="#479c95", lw=0)
    volume.bar(x, avg - selling, bottom=selling, width=0.79, color="#e18770", lw=0)
    volume.set_ylim(0, avg.max() * 1.13)
    volume.set_yticks(
        [0, 30, 60] if avg.max() < 100 else ([0, 50, 100] if avg.max() < 136 else [0, 80, 160])
    )
    volume.set_xticks([pos(t + off) for t in labels], [str(t) for t in labels])
    # Regime means use (start, end], including zero-volume open ticks.
    if z.path == "base":
        phases = ["leg1", "leg2", "leg3", "breakdown" if z.name == "fall" else "next"]
    else:
        phases = ["overlap", "next"]
    for s in phases:
        g = get(s)
        start, end = int(g["start_exclusive"]), int(g["end"])
        value = float(g["per_tick"])
        a, b = pos(start) + 0.5, pos(end) + 0.5
        volume.hlines(value, a, b, color=INK, linewidth=2, zorder=6)


def render(tapes, summary):
    zones = {z.name: z for z in select(tapes)}
    rows = {(r["zone"], r["phase"]): r for r in summary}
    for filename, heading, subtitle, names in [
        (
            "center-volume.png",
            "S1    同样离开重叠区，一段放量，一段缩量",
            "次日分支   /   横轴从开盘第 1 个交易 tick 起算，两幅图时段与周期不同。虚线标记第三笔终点，向右比较相同长度。",
            ("rotation", "joint"),
        ),
        (
            "center-original.png",
            "S1    下跌和反弹中的两次换手",
            "五股原局   /   横轴为市场 tick，跳过休市。折线连接三笔端点，色块标出重叠价带。",
            ("fall", "rebound"),
        ),
    ]:
        fig = plt.figure(figsize=(15.8, 11.8), facecolor="white")
        fig.text(0.062, 0.944, heading, fontsize=22, weight="bold")
        fig.text(
            0.955, 0.946, "私人分红市场     /     V4     /     S1", fontsize=11.5, ha="right", color=GREY
        )
        fig.text(0.063, 0.904, subtitle, fontsize=11.8, color=GREY)
        for name, base in zip(names, (0.510, 0.091), strict=True):
            panel(fig, base, zones[name], tapes[zones[name].path], rows)
        fig.text(0.063, 0.027, "成交量按股 / 交易 tick 显示", fontsize=11, color=GREY)
        fig.text(0.260, 0.027, "■ 主动卖出", fontsize=11, color=TEAL)
        fig.text(0.364, 0.027, "■ 主动买入", fontsize=11, color=RED)
        fig.text(0.465, 0.027, "━ 分段均量", fontsize=11, color=INK)
        fig.text(
            0.955, 0.027, "三笔重叠为事后近似，K 线按真实成交价绘制", ha="right", fontsize=11, color=GREY
        )
        fig.savefig(DEST / filename, dpi=132, facecolor="white")
        plt.close(fig)
