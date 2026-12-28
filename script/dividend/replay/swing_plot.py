"""Price, volume, MACD and matched net flows for the selected S1 swing."""

import numpy as np

from script.dividend.replay.macd_plot import BLUE, GOLD, INK, RED, TEAL, candles_on, plt, style
from script.dividend.analysis.macd_tape import DAY, tick

GRAY = "#577180"
GRID = "#c6d4dd"
PURPLE = "#73489c"


def plot(out, s, x, t, signals, rot, flags):
    a, b, c, d, e, f, g, h = s.rows
    k = s.reclaim
    left, right = a - 9, k + 17
    n = right - left
    j = np.arange(n)
    clip = slice(left, right)
    lo, hi = np.array(s.core) / 100
    top, one, up, mid, last, bottom, bounce, pull = np.array(s.prices) / 100
    closes = x[b + 1 : e + 1, 3]
    inside = np.count_nonzero((closes >= s.core[0]) & (closes <= s.core[1]))
    absorption = x[h + 1 : h + 17, 5:].sum()
    fig = plt.figure(figsize=(15.8, 11.2), facecolor="white")
    fig.text(0.054, 0.948, "S1  跌破小中枢之后，还经历了一次深回踩", fontsize=23, weight="bold")
    fig.text(
        0.055,
        0.910,
        "五股原局   /   第 365～366 天   /   每根 K 线 5 个开市 tick   /   红涨绿跌，价格单位为元",
        fontsize=12,
        color=GRAY,
    )
    fig.text(
        0.955,
        0.945,
        f"本段跌幅  {(1 - bottom / top):.2%}",
        ha="right",
        color=TEAL,
        fontsize=16,
        weight="bold",
    )
    fig.text(
        0.955,
        0.91,
        f"低点后第 180 根收于 {x[f + 180, 3] / 100:.2f} 元",
        ha="right",
        color=GRAY,
        fontsize=12,
    )
    price = fig.add_axes([0.058, 0.525, 0.90, 0.352])
    volume = fig.add_axes([0.058, 0.398, 0.90, 0.096])
    ind = fig.add_axes([0.058, 0.255, 0.90, 0.101])
    flows = fig.add_axes([0.058, 0.094, 0.90, 0.117])
    v = x[clip]
    candles_on(price, v)
    turn = next(u for u in range(a + 1, k) if tick(t[u]) // DAY != tick(t[u - 1]) // DAY)
    for ax in (price, volume, ind, flows):
        style(ax, n)
        ax.axvline(turn - left - 0.5, color="#a7b7c1", linestyle="--", lw=1, zorder=0)
        for z in [e, f, g, h, h + 16, k]:
            ax.axvline(z - left, color=GRID, linestyle=":", lw=0.9, zorder=0)
        ax.axvspan(h - left, h + 16 - left, color="#f8e4c7", alpha=0.46, lw=0, zorder=0)
    price.set_ylim(23.12, 27.02)
    price.set_yticks(np.arange(23.5, 27, 0.5))
    price.text(turn - left + 1.5, 26.72, "第 366 天开市", size=10, color=GRAY)
    price.fill_between(
        [b - left, e - left], lo, hi, color="#b3d7f6", alpha=0.70, edgecolor=BLUE, linewidth=1, zorder=0
    )
    for y in (lo, hi):
        price.hlines(y, e - left, h + 22 - left, color=BLUE, linestyle=":", lw=1, alpha=0.75)
    price.hlines(top, a - left, k - left, color=GRAY, lw=1, linestyle=(0, (5, 4)))
    price.hlines(bottom, f - left, h - left, color=TEAL, lw=0.95, linestyle="--")
    price.plot(
        np.array([b, c, d, e]) - left,
        [one, up, mid, last],
        color=BLUE,
        marker="o",
        lw=1.3,
        markersize=3,
        alpha=0.9,
    )

    def label(r, y, txt, dx, dy, col=INK):
        price.annotate(
            txt,
            (r - left, y),
            xytext=(r - left + dx, y + dy),
            arrowprops={"arrowstyle": "-", "lw": 0.85, "color": col},
            color=col,
            ha="center",
            va="center",
            size=11,
            weight="bold",
            bbox={"fc": "white", "ec": "none", "alpha": 0.92, "pad": 1.4},
        )

    label(a, top, f"局部前高  {top:.2f}", 3, 0.46)
    label(b, one, f"首低  {one:.2f}", -6, -0.39)
    label(c, up, f"{up:.2f}", -1, 0.28, BLUE)
    label(d, mid, f"{mid:.2f}", 0, -0.40, BLUE)
    label(e, last, f"{last:.2f}", 1, 0.31, BLUE)
    label(f, bottom, f"新低  {bottom:.2f}", 0, -0.29, TEAL)
    label(g, bounce, f"首次反弹  {bounce:.2f}", -6, 0.52)
    label(h, pull, f"回踩  {pull:.2f}", 6, -0.50)
    label(k, x[k, 3] / 100, f"连续 4 根收在  {top:.2f} 上方", -17, 0.49, RED)
    price.text(
        (b + e) / 2 - left,
        25.30,
        f"小中枢  {lo:.2f}～{hi:.2f}",
        ha="center",
        size=13,
        color=BLUE,
        weight="bold",
    )
    price.text(
        (b + e) / 2 - left,
        25.00,
        f"{len(closes)} 根中有 {inside} 根收在区内",
        ha="center",
        size=10,
        color=GRAY,
    )
    price.text(h + 8 - left, 25.36, "大户承接", ha="center", size=11, color=GOLD, weight="bold")
    price.text(h + 8 - left, 25.09, f"净买 {absorption:,} 股", ha="center", size=10, color=GOLD)

    def title(ax, text):
        ax.text(0, 1.07, text, transform=ax.transAxes, fontsize=11.5, weight="bold", va="bottom")

    title(volume, "成交量（股）")
    volume.bar(j, v[:, 4], color=np.where(v[:, 3] >= v[:, 0], RED, TEAL), width=0.78, alpha=0.8)
    volume.set_yticks([0, 200, 400])
    title(ind, "MACD（24，52，9）")
    dif, dea, hist = [y[clip] for y in signals]
    ind.axhline(0, color=GRAY, lw=0.75, alpha=0.6)
    ind.bar(j, hist, color=np.where(hist > 0, RED, TEAL), width=0.75)
    ind.plot(j, dif, color=BLUE, label="DIF", lw=1.4)
    ind.plot(j, dea, color=GOLD, label="DEA", lw=1.4)
    ind.set_yticks([-50, 0, 50])
    ind.text(
        0.175, 1.07, "DIF", transform=ind.transAxes, va="bottom", size=11, color=BLUE, weight="bold"
    )
    ind.text(0.22, 1.07, "DEA", transform=ind.transAxes, va="bottom", size=11, color=GOLD, weight="bold")
    ind.text(
        0.30,
        1.07,
        f"两次下探对应的绿柱面积   {flags['area1']:.2f}  →  {flags['area2']:.2f}",
        transform=ind.transAxes,
        va="bottom",
        size=11,
        color=TEAL,
    )
    title(flows, "从局部前高起累计净买入（股）")
    flows.axhline(0, color=GRAY, lw=0.75, alpha=0.6)
    for name, q, color, pos in (
        ("三家大户", x[a + 1 : k + 1, 5:].sum(axis=1), BLUE, 0.26),
        ("轮动组", rot, PURPLE, 0.36),
    ):
        vals = np.r_[0, np.cumsum(q)]
        flows.plot(np.arange(a - left, k + 1 - left), vals, color=color, lw=2)
        flows.text(
            pos, 1.07, name, color=color, transform=flows.transAxes, va="bottom", weight="bold", size=11
        )
        flows.text(
            k - left + 1.5, vals[-1], f"{vals[-1]:+,}", color=color, va="center", size=11, weight="bold"
        )
    flows.set_yticks([-1000, 1000, 3000, 5000])
    flows.set_ylim(-1600, 5650)
    ticks = [a, b, d, e, f, g, h + 16, k]
    flows.set_xticks(np.array(ticks) - left, [str(tick(t[u])) for u in ticks])
    flows.tick_params(axis="x", length=0, pad=6, labelsize=10)
    fig.text(
        0.055,
        0.029,
        "横轴为原局 tick，跳过休市。蓝框取反弹、回落、再反弹三笔的重叠区。浅橙色为 23.97 元回踩后的 80 个开市 tick。",
        size=10.8,
        color=GRAY,
    )
    fig.savefig(out / "s1.png", dpi=132)
    plt.close(fig)
