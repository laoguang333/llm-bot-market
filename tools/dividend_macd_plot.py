"""Draw the documented S1 and S5 examples from the sealed tape."""
from pathlib import Path

import matplotlib as mpl
mpl.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from tools.dividend_macd import candles, macd, read_tape, tick

ROOT = Path(__file__).resolve().parents[1]
BLUE, GOLD, INK, TEAL, RED = "#2459a0", "#ab5e05", "#183344", "#058172", "#c84941"
mpl.rcParams.update({"font.sans-serif": ["Microsoft YaHei", "Noto Sans CJK SC", "DejaVu Sans"],
                     "axes.spines.top": False, "axes.spines.right": False,
                     "axes.spines.bottom": False, "axes.spines.left": False,
                     "font.size": 12, "text.color": INK, "axes.unicode_minus": False,
                     "ytick.color": INK, "xtick.color": INK})


def style(ax, n):
    ax.set_xlim(-1, n)
    ax.tick_params(length=0, labelsize=10)
    ax.set_axisbelow(True)
    ax.grid(axis="y", color="#dfe7ed", linewidth=.75)
    ax.set_xticks([])


def candles_on(ax, v):
    j = np.arange(len(v))
    o, h, l, c = v[:, :4].T / 100
    color = np.where(c >= o, RED, TEAL)
    ax.vlines(j, l, h, colors=color, linewidth=.95)
    ax.bar(j, np.maximum(abs(c - o), .009), bottom=np.minimum(c, o), width=.72,
           color=color, edgecolor=color, linewidth=.45)
    style(ax, len(v))


def tag(ax, j, p, title, dx, dy):
    ax.annotate(title, (j, p), xytext=(dx, dy), textcoords="offset points",
                ha="center", va="center", color=INK, weight="bold", fontsize=11,
                arrowprops=dict(arrowstyle="-", color="#617688", lw=.85))


def plot(data, path):
    fig = plt.figure(figsize=(15.8, 11.5), facecolor="white")
    fig.text(.048, .951, "S1  上涨延伸，化解了原先的背驰候选", weight="bold", size=22)
    fig.text(.951, .954, "五股对手识别赛     /     每根 5 tick     /     价格单位为元",
             ha="right", fontsize=12)
    fig.text(.048, .911, "上图跟踪原来两段的红柱累计面积（12，26，9）。下图按笔记比较相邻两次攻高（24，52，9）。",
             color="#50687e")
    ax = fig.add_axes([.061, .652, .89, .222])
    left, end = 69266, 69739
    candles_on(ax, data[0, left:end])
    ax.fill_between([69349-left, 69475-left], 27.51, 27.66, color="#95c8f1", alpha=.65)
    ax.text(69343-left, 28, "中枢 27.51–27.66", color=BLUE, fontsize=10, ha="center")
    ax.set_ylim(25.1, 36.7)
    ax.set_yticks([26, 28, 30, 32, 34, 36])
    tag(ax, 69464-left, 28.76, "28.76  面积比 47.7%", -39, 36)
    tag(ax, 69502-left, 29.88, "29.88  末段面积反超", 55, -32)
    tag(ax, 69715-left, 35.4, "35.40", -22, 15)
    for j in range(left, end):
        if j % 192 == 0:
            ax.axvline(j-left, color="#9aaebc", lw=.8, zorder=0)
    ax.set_xticks([69289-left, 69408-left, 69600-left, 69716-left],
                  ["第361天", "第362天", "第363天", "第364天"])

    for left_axis, num, top, price_range in [(.061, 0, 69464, (27.25, 29.52)),
                                              (.537, 4, 81796, (54.6, 58.3))]:
        w = .414
        x, t = candles(data[num], 5)
        q = int(np.searchsorted(t, top))
        anchor, stop = q-32, q+18
        span = slice(anchor, stop)
        price = fig.add_axes([left_axis, .335, w, .168])
        twin = fig.add_axes([left_axis, .21, w, .1])
        bars = fig.add_axes([left_axis, .093, w, .092])
        if num == 0:
            title = "S1   两次冲高，红柱没有翻绿"
            caption = "回踩 28.52 元，守在 28.49–28.50 元上方"
            tags = [(-25, 28.57, "28.57", 4, 21), (0, 28.76, "28.76", -15, 23),
                    (7, 28.52, "28.52", 15, -25)]
            floor, ceil = 28.49, 28.50
        else:
            title = "S5   两波红柱减弱，双线峰值也降低"
            caption = "回踩跌入 57.06–57.08 元，随后继续下跌"
            tags = [(-23, 57.28, "57.28", 0, 21), (0, 57.57, "57.57", 18, 19),
                    (-13, 56.30, "56.30", 0, -21)]
            floor, ceil = 57.06, 57.08
        fig.text(left_axis, .562, title, size=15, weight="bold")
        fig.text(left_axis, .528, caption, color=BLUE)
        candles_on(price, x[span])
        price.set_ylim(*price_range)
        price.fill_between([29, 49], floor, ceil, color=BLUE, alpha=.25)
        price.hlines(ceil, 29, 49, colors=BLUE, lw=1.25, ls="--")
        for j, p, label, dx, dy in tags:
            tag(price, j + 32, p, label, dx, dy)
        dif, dea, hist = macd(x[:, 3])
        twin.plot(dif[span], color=BLUE, lw=1.9)
        twin.plot(dea[span], color=GOLD, lw=1.9)
        js = np.arange(50)
        bars.bar(js, hist[span], color=np.where(hist[span] > 0, RED, TEAL), width=.78)
        bars.axhline(0, color="#8193a0", lw=.65)
        for a in (price, twin, bars):
            if a is not price:
                style(a, 50)
            a.axvline(32, color="#647b8b", ls=":", lw=1)
        ids = [0, 32, 49]
        bars.set_xticks(ids, [f"T{tick(t[anchor+j])}" for j in ids])
    fig.text(.052, .024, "虚线标记第二次攻高时的局部区间上沿，竖点线标记该根 K 线。指标单位为分，休市压缩。", color="#50687e", size=11)
    fig.text(.806, .024, "━  DIF", color=BLUE, size=12)
    fig.text(.892, .024, "━  DEA", color=GOLD, size=12)
    fig.savefig(path, dpi=120)
    plt.close(fig)


if __name__ == "__main__":
    plot(read_tape(ROOT/"runs/dividend-lab/intent/official"),
         ROOT/"docs/dividend-lab/intent-macd.png")
