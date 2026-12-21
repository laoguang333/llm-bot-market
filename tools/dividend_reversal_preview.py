"""Offline K-line figures for the private market. Prices are actual fills."""

from __future__ import annotations

import argparse
from pathlib import Path

from dividend_reversal_report import raw
from dividend_reversals import Run, triggers, vwap
from dividend_turn_metrics import anatomy, outcome, require, swing_phases, verify_prefix
from dividend_window_preview import (
    COLORS,
    INK,
    MUTE,
    TEAL,
    Rectangle,
    plt,
    select_font,
    ticker,
)

BLUE = "#2e63b1"
GOLD = "#bd6708"
LIGHT = "#dfebed"
PURPLE = "#8155a2"


def prepare():
    plt.rcParams.update(
        {
            "font.family": select_font(),
            "axes.unicode_minus": False,
            "font.size": 11,
            "axes.edgecolor": "#d7e1e6",
            "text.color": INK,
            "axes.labelcolor": INK,
            "xtick.color": MUTE,
            "ytick.color": MUTE,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.spines.left": False,
            "axes.spines.bottom": False,
        }
    )


def groups(data, n):
    return [data[i : i + n] for i in range(0, len(data), n)]


def candles(ax, bars, n=4, origin=0):
    for i, chunk in enumerate(groups(bars, n)):
        rows = [b for b in chunk if b["trades"]]
        if not rows:
            continue
        o, c = rows[0]["open"] / 100, rows[-1]["close"] / 100
        h, l = max(b["high"] for b in rows) / 100, min(b["low"] for b in rows) / 100
        x = (i + 0.5) * 5 * n + origin
        color = COLORS[1 + (c > o) - (o > c)]
        ax.plot([x, x], [l, h], color=color, lw=1.1)
        w = 5 * n * 0.66
        if o != c:
            ax.add_patch(
                Rectangle((x - w / 2, min(o, c)), w, abs(o - c), color=color, lw=0.5)
            )
        else:
            ax.plot([x - w / 2, x + w / 2], [c, c], lw=1.65, color=color)
    ax.yaxis.set_major_formatter(ticker.FormatStrFormatter("%.2f"))
    ax.margins(y=0.14)


def style(axes):
    for ax in axes:
        ax.grid(axis="y", color=LIGHT, linewidth=0.7)
        ax.set_axisbelow(True)
        ax.tick_params(length=0, pad=6)
        ax.set_xlim(0, 2000)
        ax.set_xticks(range(0, 2001, 200))
    axes[-1].set_xlabel("个人 tick", loc="right", labelpad=4)


def natural(root, out):
    # The first seed and first crossing of this arm; the other outcomes
    # remain available in the event table, including non-reversals.
    folder = root / "feedback" / "fixed-40t65on-85201"
    whole, flow = raw(folder)
    i, s = triggers(whole)[0]
    bars, f = whole[s], flow[s]
    require(
        i == 155
        and s == 2
        and all(r["mean_center"] == bars[0]["mean_center"] for r in bars),
        "illustration no longer matches the underlying case",
    )
    phases = {r["phase"]: r for r in swing_phases(bars, f, i)}
    top, low = phases["into_peak"], phases["low"]
    p, j = top["peak_tick"] // 5, low["trough_tick"] // 5
    fig, axes = plt.subplots(
        4,
        1,
        sharex=True,
        figsize=(15.6, 9.3),
        dpi=118,
        gridspec_kw={"height_ratios": [3.6, 0.82, 1.82, 1.14]},
    )
    fig.subplots_adjust(left=0.075, right=0.965, top=0.815, bottom=0.097, hspace=0.36)
    fig.text(0.048, 0.939, "分红始终不变，股价怎样冲高又回落？", size=21, weight="bold")
    fig.text(
        0.049,
        0.895,
        f"S{s + 1}　/　种子 85201　/　每根 20 tick　/　2,400 名分红账户，520 名趋势、280 名逆向交易者　/　每人每股分红固定，人均 {bars[0]['mean_center']:.2f} 千分之一分",
        color=MUTE,
        size=11.3,
    )
    ax, volume, net, sale = axes
    style(axes)
    ax.set_title("成交价（元）", loc="left", size=12, pad=7)
    candles(ax, bars)
    ax.axhline(12, color="#91a2ac", ls="--", lw=0.9, zorder=0)
    ax.set_ylim(10.62, 12.72)
    ax.set_yticks([10.8, 11.2, 11.6, 12.0, 12.4])
    for tick in (p, j):
        x = 5 * (tick + 1) - 10
        for a in axes:
            a.axvline(x, ls=(0, (3, 3)), lw=1.1, color="#8da3b2", zorder=0)
    ax.annotate(
        f"第 {5 * p + 4} tick   均价 {vwap(bars, p) / 100:.2f}",
        xy=(5 * p - 5, vwap(bars, p) / 100),
        xytext=(5 * p - 155, 12.57),
        color=GOLD,
        size=11.5,
        weight="bold",
        ha="right",
        arrowprops={"arrowstyle": "-", "color": GOLD, "shrinkB": 9},
    )
    ax.annotate(
        f"第 {5 * j + 4} tick   均价 {vwap(bars, j) / 100:.2f}",
        xy=(5 * j - 5, vwap(bars, j) / 100),
        xytext=(5 * j + 105, 10.88),
        color=TEAL,
        size=11.5,
        weight="bold",
        ha="left",
        arrowprops={"arrowstyle": "-", "color": TEAL, "shrinkB": 9},
    )
    x = list(range(10, 2000, 20))
    volume.bar(
        x,
        [sum(a["volume"] for a in b) for b in groups(bars, 4)],
        width=13,
        color="#8eacbd",
    )
    volume.set_title("成交量（股）", loc="left", size=11.5)

    def series(begin, end):
        return [sum(sum(r["net_slots"][begin:end]) for r in b) for b in groups(bars, 4)]

    net.bar([t - 3.9 for t in x], series(4, 5), width=7.4, color=GOLD, label="趋势")
    net.bar([t + 3.9 for t in x], series(0, 4), width=7.4, color=BLUE, label="分红")
    net.plot(x, series(5, 6), lw=1.25, color=PURPLE, label="逆向", zorder=4)
    net.axhline(0, color="#8698a4", lw=0.9)
    net.set_title("各组净买入（股）    正值增仓，负值减仓", loc="left", size=11.5)
    net.legend(
        loc="lower right",
        bbox_to_anchor=(1, 1.002),
        ncol=3,
        frameon=False,
        borderaxespad=0,
    )
    qty = [sum(r["profit_filled"] for r in b) for b in groups(f, 4)]
    income = [sum(r["profit_to_earner"] for r in b) for b in groups(f, 4)]
    sale.bar(x, income, width=14, color=BLUE, label="卖给分红账户")
    sale.bar(
        x,
        [t - a for t, a in zip(qty, income, strict=True)],
        width=14,
        bottom=income,
        color="#adc0cd",
        label="卖给其他账户",
    )
    sale.set_title("趋势止盈实际成交（股）", loc="left", size=11.5)
    sale.legend(
        loc="lower right",
        bbox_to_anchor=(1, 1.002),
        ncol=2,
        frameon=False,
        borderaxespad=0,
    )
    fig.text(
        0.048,
        0.025,
        f"冲顶前 100 tick　趋势净买 {top['trend']:,} 股，分红净卖 {-top['income_net']:,} 股。　　 低点前 100 tick　趋势净卖 {-low['trend']:,} 股，分红净买 {low['income_net']:,} 股。",
        size=11.3,
        color=INK,
    )
    fig.savefig(out / "turn-fixed.png", facecolor="white")
    plt.close(fig)


def matched(root, out):
    off = raw(root / "feedback" / "fixed-60t65off-85201")
    on = raw(root / "forks" / "fixed-60t65fork-85201")
    m = Run(85201, "fixed", "60t65fork", 60, 65, start=300)
    i, s = verify_prefix(m, off, on)
    require(s == 1, "unexpected stock in matched example")
    start, end = m.start, m.start + 400
    fig, axes = plt.subplots(
        3,
        1,
        sharex=True,
        figsize=(15.6, 9.2),
        dpi=118,
        gridspec_kw={"height_ratios": [2.5, 2.5, 1.23]},
    )
    fig.subplots_adjust(left=0.075, right=0.965, top=0.817, bottom=0.107, hspace=0.36)
    fig.text(0.048, 0.939, "同一段急涨，止盈改变了什么？", size=21, weight="bold")
    fig.text(
        0.049,
        0.895,
        "S2　/　种子 85201　/　固定私人分红　/　纯交易者 60%，趋势与逆向人数比 65∶35　/　每根 20 tick，虚线内为分叉后 400 tick",
        color=MUTE,
        size=11.3,
    )
    style(axes)
    for ax in axes:
        ax.set_xlim(0, 800)
        ax.set_xticks(range(0, 801, 100))
        ax.axvspan(start, end, facecolor="#f4f8fd", zorder=-1)
        for x in (start, end):
            ax.axvline(x, color="#778fa4", ls=(0, (3, 3)), lw=1, zorder=1)
    for n, (path, title) in enumerate(
        ((off, "继续关闭止盈"), (on, "第 300 tick 起允许趋势账户止盈"))
    ):
        bars, flows = path[0][s], path[1][s]
        r = outcome(bars, flows, i, s)
        ax = axes[n]
        ax.set_title(f"{title}　·　成交价（元）", loc="left", size=12, pad=9)
        ax.set_title(
            f"触发后最高再涨 {r['more_up_pct']:.2f}%　　 期末相对触发价 {r['return400']:+.2f}%",
            loc="right",
            size=11.4,
            pad=9,
            color=INK,
        )
        candles(ax, bars[:160])
        ax.set_ylim(10.85, 13.85)
        ax.set_yticks([11.0, 11.5, 12.0, 12.5, 13.0, 13.5])
        price = r["at_cents"] / 100
        ax.axhline(price, color="#acb9c0", ls="--", lw=0.9, zorder=0)
        ax.text(27, price + 0.12, f"急涨确认均价 {price:.2f}", color=MUTE, fontsize=11)
        peak = r["peak_cents"] / 100
        ax.text(
            r["peak_tick"] - 9,
            peak + 0.2,
            f"高点 {peak:.2f}",
            ha="center",
            color=GOLD,
            size=11.4,
            weight="bold",
        )
        ax.text(
            713,
            r["vwap400"] / 100 + 0.08,
            f"{r['vwap400'] / 100:.2f}",
            color=TEAL,
            size=11.4,
            weight="bold",
        )
    f = on[1][s]
    ax = axes[2]
    x = list(range(10, 800, 20))
    qty = [sum(e["profit_filled"] for e in b) for b in groups(f[:160], 4)]
    inc = [sum(e["profit_to_earner"] for e in b) for b in groups(f[:160], 4)]
    ax.set_title("启用后实际止盈卖出（股）", loc="left", size=11.8, pad=9)
    ax.bar(x, inc, width=14, color=BLUE, label="卖给分红账户")
    ax.bar(
        x,
        [t - a for t, a in zip(qty, inc, strict=True)],
        bottom=inc,
        width=14,
        color="#b1c6d1",
        label="卖给其他账户",
    )
    ax.set_yticks([0, 400, 800, 1200])
    ax.legend(loc="upper right", ncol=2, frameon=False, fontsize=10.7)
    fig.text(
        0.048,
        0.024,
        f"第 300 至 699 tick 实际止盈 {r['profit_filled']:,} 股，分红账户买下 {r['profit_to_earner']:,} 股。两边都出现回落，提前止盈压低了这一段的高点。",
        size=11.3,
        color=INK,
    )
    fig.savefig(out / "turn-fork.png", facecolor="white")
    plt.close(fig)


def quoting(root, out):
    fig, axes = plt.subplots(2, 2, figsize=(16, 8.6), dpi=115, sharex=True, sharey=True)
    fig.subplots_adjust(
        left=0.067, right=0.978, top=0.795, bottom=0.135, hspace=0.31, wspace=0.064
    )
    fig.text(0.05, 0.93, "影线缩短，来自换周期还是换报价？", size=21, weight="bold")
    fig.text(
        0.051,
        0.879,
        "S3　/　种子 85201　/　移除外部事件　/　同一批账户，40% 纯交易者，趋势与逆向各半　/　两列使用同一价格刻度，逐笔成交聚合",
        color=MUTE,
        size=11.5,
    )
    for col, (arm, name) in enumerate(
        (("previous", "上一轮"), ("main", "分步报价、双边做市与止盈"))
    ):
        sample = raw(root / "execution" / f"quiet-{arm}-85201")[0][2][100:180]
        for row, n in enumerate((1, 4)):
            ax = axes[row, col]
            ax.grid(axis="y", color=LIGHT, linewidth=0.7)
            ax.set_axisbelow(True)
            ax.tick_params(length=0, pad=6)
            candles(ax, sample, n, 500)
            fw = n * 5
            data = anatomy([sample], n)
            ax.set_title(f"{name}　·　{fw} tick", loc="left", size=12, pad=11)
            ax.set_title(
                f"每根总影线 {data[f'wick{fw}']:.2f} 分",
                loc="right",
                size=11.4,
                color=MUTE,
                pad=11,
            )
            ax.set_xlim(500, 900)
            ax.set_xticks(range(500, 901, 50))
            ax.set_ylim(11.98, 12.48)
            ax.set_yticks([12, 12.1, 12.2, 12.3, 12.4])
            if not col:
                ax.set_ylabel("成交价（元）")
            if row:
                ax.set_xlabel("个人 tick", loc="right", labelpad=6)
    fig.text(
        0.05,
        0.034,
        "每根总影线 = 最高价 − 最低价 − |收盘价 − 开盘价|。同列上下两图来自同一批成交，左右两列成交路径随报价机制改变。",
        color=INK,
        size=11.4,
    )
    fig.savefig(out / "turn-quotes.png", facecolor="white")
    plt.close(fig)


def diffusion(root, out):
    fig, axes = plt.subplots(
        4,
        1,
        sharex=True,
        figsize=(15.6, 10.6),
        dpi=116,
        gridspec_kw={"height_ratios": [0.82, 1.72, 1.72, 1.72]},
    )
    fig.subplots_adjust(left=0.071, right=0.971, top=0.837, bottom=0.088, hspace=0.44)
    fig.text(
        0.046, 0.946, "分红上调后一直不变，价格还会跌回去吗？", size=21, weight="bold"
    )
    fig.text(
        0.047,
        0.907,
        "S3　/　种子 85201　/　每根 20 tick　/　趋势与逆向 65∶35　/　没有全知席位　/　K 线为分批上调，紫色虚线为同组无上调时的成交均价",
        color=MUTE,
        size=11.3,
    )
    style(axes)
    for ax in axes:
        ax.axvspan(500, 800, color="#fdf4e3", zorder=-1)
        for x in (500, 800):
            ax.axvline(x, ls=(0, (3, 4)), color="#abb4bd", lw=0.9)
    header = axes[0]
    header.set_title(
        "领息者的人均每股分红增量（千分之一分）", loc="left", size=11.8, pad=8
    )
    header.set_ylim(-1, 23)
    header.set_yticks([0, 6, 18])
    stamps = list(range(10, 2000, 20))
    for index, (arm, title) in enumerate(
        (
            ("40t65on", "纯交易 40%　开止盈"),
            ("60t65off", "纯交易 60%　关止盈"),
            ("60t65on", "纯交易 60%　开止盈"),
        )
    ):
        bars, flat = [
            raw(root / "pricing" / f"{v}-{arm}-85201")[0][2] for v in ("step", "flat")
        ]
        require(bars[:100] == flat[:100], "different prehistory")
        delta = [
            r["mean_center"] - f["mean_center"] for r, f in zip(bars, flat, strict=True)
        ]
        require(all(abs(x - 18) < 1e-6 for x in delta[159:]), "negative shock")
        if not index:
            header.step(range(4, 2000, 5), delta, where="post", color=GOLD, lw=2)
            header.text(491, 10.4, "30% 先上调", color=GOLD, ha="right")
            header.text(837, 7.5, "另 60% 补齐增量，10% 不变", color=GOLD)
        ax = axes[index + 1]
        candles(ax, bars)
        ax.plot(
            stamps,
            [vwap(flat, j) / 100 for j in range(3, len(flat), 4)],
            ls=(0, (4, 2)),
            lw=1.5,
            color=PURPLE,
        )
        ax.set_title(title + "　·　成交价（元）", loc="left", size=11.8, pad=9)
        ax.set_title(
            f"最后一根均价 {vwap(bars, 399) / 100:.2f} 元　　无上调 {vwap(flat, 399) / 100:.2f} 元",
            loc="right",
            pad=9,
            size=11.2,
            color=MUTE,
        )
        ax.set_ylim(8.1, 14.4)
        ax.set_yticks([9, 10, 11, 12, 13, 14])
        if index == 1:
            low = min(range(159, 400, 4), key=lambda j: vwap(bars, j))
            ax.text(
                5 * low + 164,
                vwap(bars, low) / 100 + 0.08,
                f"{vwap(bars, low) / 100:.2f} 元",
                color=TEAL,
                size=11.4,
                weight="bold",
            )
    fig.text(
        0.047,
        0.025,
        "每一行单独和同行虚线配对。不同交易者比例会改变领息人数和分红总额，跨行不能直接归因。这张图展示一个种子。",
        color=INK,
        size=11.3,
    )
    fig.savefig(out / "turn-pricing.png", facecolor="white")
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(exist_ok=False, parents=True)
    prepare()
    natural(args.runs, args.out)
    matched(args.runs, args.out)
    quoting(args.runs, args.out)
    diffusion(args.runs, args.out)


if __name__ == "__main__":
    main()
