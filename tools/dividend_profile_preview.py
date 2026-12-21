"""Two matched 5-tick trade charts, drawn from the same data as profiles.html."""

import argparse
import base64
import gzip
import json
from itertools import accumulate
from pathlib import Path

from dividend_window_preview import (
    COLORS,
    GOLD,
    INK,
    MUTE,
    PURPLE,
    TEAL,
    Rectangle,
    plt,
    select_font,
    ticker,
)


def render(folder, stock):
    s3 = stock == 3
    raw = (folder / "profile-data.js").read_text(encoding="utf-8").strip()
    packed = json.loads(raw.removeprefix("window.PROFILE_PACKS=").removesuffix(";"))
    seed = "83101"
    source = json.loads(gzip.decompress(base64.b64decode(packed[seed])))["base"]
    first, end = (600, 1450) if s3 else (1100, 2000)
    window = slice(first // 5, end // 5)
    ticks = range(first + 2, end, 5)
    plt.rcParams.update(
        {
            "font.family": select_font(),
            "axes.unicode_minus": False,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.spines.left": False,
            "axes.edgecolor": "#d6e2e5",
            "text.color": INK,
            "ytick.color": MUTE,
            "xtick.color": MUTE,
        }
    )
    fig, axes = plt.subplots(
        4,
        2,
        sharex=True,
        sharey="row",
        figsize=(15.2, 8.8),
        dpi=118,
        gridspec_kw={"height_ratios": [3.9, 1, 1.05, 1.35]},
    )
    fig.subplots_adjust(
        top=0.81, bottom=0.10, wspace=0.16, hspace=0.46, left=0.055, right=0.97
    )
    title = (
        "S3　分红分批上调，股价什么时候反应？"
        if s3
        else "S8　分红中心略升，股价却在下跌"
    )
    fig.text(0.055, 0.935, title, fontsize=21, weight="bold")
    fig.text(
        0.055,
        0.893,
        "相同种子 83101    /    4,000 名普通账户    /    每根 K 线取 5 个个人 tick 的实际成交",
        color=MUTE,
        fontsize=11,
    )
    fig.text(
        0.97,
        0.938,
        "私人分红市场    /    策略与分红资格",
        color=TEAL,
        ha="right",
        fontsize=11,
    )
    for x, label, c in [(0.919, "■  涨", COLORS[2]), (0.97, "■  跌", COLORS[0])]:
        fig.text(x, 0.893, label, ha="right", color=c, fontsize=11)
    for j, (mode, label) in enumerate(
        [
            ("control", "原策略 · 全体普通账户有分红"),
            ("mix40", "混合策略 · 40% 只靠交易"),
        ]
    ):
        sample = source[mode]
        bars = sample["candles"][stock - 1][window]
        centers = sample["center"][stock - 1][window]
        flows = sample["flow"][stock - 1][window]
        price, volume, center, net = axes[:, j]
        price.set_title(
            label, loc="left", color=TEAL if j else INK, weight="bold", size=15, pad=11
        )
        price.set_title("成交价 / 元", loc="right", size=10, pad=11, color=MUTE)
        for ax in axes[:, j]:
            ax.tick_params(length=0, labelsize=9, labelleft=True, pad=6)
            ax.grid(axis="y", color="#e0eaeb", lw=0.68)
            ax.set_axisbelow(True)
            if s3:
                for tick in (800, 860, 1100):
                    ax.axvline(tick, color="#849ba8", lw=0.9, ls=(0, (3, 3)))
            else:
                ax.axvspan(1900, 2000, color="#fcf1df", zorder=-2)
        for x, (o, h, l, c, v, _) in zip(ticks, bars, strict=True):
            if c is None:
                continue
            ink = COLORS[1 + (c > o) - (c < o)]
            price.vlines(x, l / 100, h / 100, lw=0.91, color=ink)
            if c == o:
                price.hlines(o / 100, x - 1.7, x + 1.7, color=ink, lw=1.1)
            else:
                price.add_patch(
                    Rectangle(
                        (x - 1.68, min(o, c) / 100),
                        3.36,
                        abs(c - o) / 100,
                        facecolor=ink,
                        edgecolor=ink,
                        lw=0.35,
                    )
                )
            volume.bar(x, v, width=3.6, color=ink, alpha=0.78)
        price.margins(y=0.13)
        price.yaxis.set_major_formatter(ticker.FormatStrFormatter("%.2f"))
        volume.set_title("成交量 / 股", size=10, loc="left", color=MUTE, pad=4)
        volume.yaxis.set_major_locator(ticker.MaxNLocator(3, integer=True))
        if s3:
            for tick, note in [
                (800, "首批上调"),
                (860, "第二批跟进"),
                (1100, "扩散结束"),
            ]:
                price.annotate(
                    note,
                    (tick, 0.97),
                    xycoords=("data", "axes fraction"),
                    ha="right" if tick == 800 else "left",
                    xytext=(-4 if tick == 800 else 4, 0),
                    textcoords="offset points",
                    va="top",
                    fontsize=9,
                    color=MUTE,
                )
        else:
            c0 = sample["candles"][stock - 1][379][3]
            change = 100 * (bars[-1][3] / c0 - 1)
            price.text(
                0.98,
                0.95,
                f"末 100 tick　{change:+.2f}%",
                transform=price.transAxes,
                va="top",
                ha="right",
                color=MUTE,
                fontsize=10,
            )
        center.set_title("领息者人均分红中心", size=10, loc="left", color=PURPLE, pad=4)
        center.plot(ticks, [v[0] for v in centers], color=PURPLE, lw=1.6)
        center.set_ylim(*((10, 100) if s3 else (20, 32)))
        center.set_yticks([20, 50, 80] if s3 else [22, 26, 30])
        if s3:
            curves = [("早期组", 8, TEAL), ("晚期组", 9, GOLD)]
        elif j:
            curves = [("趋势跟随", 4, TEAL), ("逆向回归", 5, GOLD)]
        else:
            curves = [("早期组", 8, TEAL), ("晚期组", 9, GOLD)]
        net.axhline(0, color="#9db0b7", lw=0.8)
        net.set_title("区间累计净买入 / 股", loc="left", size=10, color=MUTE, pad=4)
        for label, k, color in curves:
            net.plot(
                ticks,
                list(accumulate(f[k] for f in flows)),
                label=label,
                color=color,
                lw=1.6,
            )
        net.legend(
            loc="lower right",
            bbox_to_anchor=(1.0, 1.0),
            ncol=2,
            frameon=False,
            fontsize=9,
            borderaxespad=0.0,
        )
        net.set_xlim(first, end)
        net.set_xticks(list(range(first, end, 100)))
        net.yaxis.set_major_locator(ticker.MaxNLocator(3, integer=True))
    note = (
        "两图按相同价格刻度比较。三成领息者先上调，六成逐步跟进。"
        if s3
        else "浅黄色为最后 100 tick。S8 没有直接冲击，原策略账户按合约分组，混合组显示两类纯交易策略。"
    )
    fig.text(
        0.055,
        0.025,
        note + "分红中心单位为每股每 tick 的千分之一分。",
        color=MUTE,
        size=10,
    )
    fig.savefig(folder / f"profile-s{stock}.png", facecolor="white")
    plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    for stock in (3, 8):
        render(args.folder, stock)
