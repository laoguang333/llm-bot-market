"""Plot only the measured price, aggressive sales and live bids of the S1 experiment."""

import numpy as np

from script.dividend.analysis.liquidity import require
from script.dividend.replay.macd_plot import BLUE, GOLD, INK, TEAL, candles_on, plt


def draw(row, regular, output):
    bars = np.asarray(row["bars"][:32])
    active = np.asarray([x["active_sell"] for x in regular])
    near = np.asarray([x["mean_near_bid"] for x in regular])
    absorbed = np.asarray([x["hit_without_lower_bid"] for x in regular])
    require((bars[15, 2], bars[15, 3], bars[19, 3]) == (2706, 2710, 2741), "price labels")
    require((active[15], active[19], absorbed[19]) == (215, 281, 281), "volume labels")
    require(np.allclose([near[12:16].mean(), near[16:20].mean()], [13.9, 110.3]), "depth labels")
    require(np.array_equal(active, bars[:, 10] - bars[:, 8]), "aggressive sells")
    fig = plt.figure(figsize=(13.7, 8.9), facecolor="white")
    muted = "#50687c"
    fig.text(0.057, 0.94, "S1   低点过后，主动卖得更多，价格却回升了", fontsize=21, weight="bold")
    fig.text(
        0.057,
        0.895,
        "五股模拟   /   外部卖方在 +80 卖完 1,600 股，此后不回购   /   每根 K 线为 5 个开市 tick",
        fontsize=11,
        color=muted,
    )
    fig.text(0.057, 0.841, "成交价（元）", fontsize=12, weight="bold")
    fig.text(0.439, 0.841, "低点前 20 tick", color=GOLD, fontsize=11, ha="center", weight="bold")
    fig.text(0.55, 0.841, "低点后 20 tick", color=TEAL, fontsize=11, ha="center", weight="bold")
    x = np.arange(32)
    price = fig.add_axes([0.081, 0.578, 0.866, 0.239])
    candles_on(price, bars)
    price.set_ylim(26.83, 28.97)
    price.set_yticks([27, 27.5, 28, 28.5])
    price.axhline(28.76, ls=(0, (4, 3)), color="#8194a0", lw=1)
    price.text(30.9, 28.8, "前高 28.76", ha="right", size=10, color=muted)
    price.axhspan(27.51, 27.66, color="#c6dcf1", alpha=0.53, zorder=-2)
    price.text(0.15, 27.535, "原中枢 27.51–27.66", fontsize=10, color=BLUE)
    price.annotate(
        "27.06",
        xy=(15, 27.06),
        xytext=(11.2, 26.96),
        ha="center",
        color=GOLD,
        weight="bold",
        arrowprops={"arrowstyle": "-", "color": GOLD},
    )
    price.annotate(
        "+96～100   27.41 元接住 281 股",
        xy=(19, 27.41),
        xytext=(21.2, 27.08),
        color=TEAL,
        weight="bold",
        arrowprops={"arrowstyle": "-", "color": TEAL},
    )
    price.text(31.35, 28.39, "28.26", ha="right", size=10, color=INK, weight="bold")

    fig.text(0.057, 0.524, "主动卖出成交量（股）", fontsize=12, weight="bold")
    fig.text(0.46, 0.524, "696 股", ha="center", color=GOLD, fontsize=12, weight="bold")
    fig.text(0.568, 0.524, "826 股", ha="center", color=TEAL, fontsize=12, weight="bold")
    fig.text(0.947, 0.524, "深蓝为卖出后买一未降的成交量", ha="right", color=BLUE, fontsize=10)
    sells = fig.add_axes([0.081, 0.342, 0.866, 0.159])
    sells.set_ylim(0, 322)
    sells.set_yticks([0, 100, 200, 300])
    sells.bar(x, active, color="#b1c1d1", width=0.68)
    sells.bar(x, absorbed, color=BLUE, width=0.68)
    for k in (15, 19):
        sells.text(k, active[k] + 9, str(active[k]), ha="center", size=10, weight="bold", color=INK)

    fig.text(0.057, 0.289, "买一及以下 5 分钱内的平均挂买量（股）", fontsize=12, weight="bold")
    fig.text(0.46, 0.289, "13.9 股", ha="center", color=GOLD, fontsize=12, weight="bold")
    fig.text(0.568, 0.289, "110.3 股", ha="center", color=TEAL, fontsize=12, weight="bold")
    fig.text(0.947, 0.289, "每个 tick 结束时取样", ha="right", color=muted, fontsize=10)
    depth = fig.add_axes([0.081, 0.105, 0.866, 0.163])
    depth.bar(
        x,
        near,
        width=0.68,
        color=[GOLD if 12 <= j < 16 else TEAL if 16 <= j < 20 else "#96b3c2" for j in x],
    )
    depth.set_ylim(0, 215)
    depth.set_yticks([0, 50, 100, 150, 200])
    for ax in [price, sells, depth]:
        ax.set_xlim(-0.5, 31.5)
        ax.set_xticks([])
        ax.tick_params(length=0, labelsize=10, pad=7, colors=muted)
        ax.set_axisbelow(True)
        ax.grid(axis="y", color="#e1e7ec", linewidth=0.7)
        ax.axvspan(11.5, 15.5, color="#fff0d9", zorder=-5)
        ax.axvspan(15.5, 19.5, color="#e3f4ee", zorder=-5)
        ax.axvline(15.5, color="#86969e", ls=(0, (3, 3)), lw=1)
    depth.set_xticks(range(3, 32, 4), range(20, 161, 20))
    fig.text(
        0.057,
        0.023,
        "横轴为 T433974 后经过的开市 tick。主动卖量含外部卖方，逐笔只计一次。买一取每个卖方本次操作前后的最高买价，买盘变空也算下降。",
        fontsize=10,
        color=muted,
    )
    fig.savefig(output, dpi=132, facecolor="white")
    plt.close(fig)
