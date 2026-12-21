"""Optional static companion to the offline K-line page. Requires Matplotlib and a Chinese font."""

import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
from matplotlib import font_manager, ticker
from matplotlib import pyplot as plt
from matplotlib.patches import Rectangle

INK = "#142f3f"
MUTE = "#476170"
TEAL = "#08776d"
PURPLE = "#7052ac"
BLUE = "#3164a7"
GOLD = "#ad6217"
COLORS = ("#00836e", "#7b8e9a", "#d14039")


def select_font():
    names = {f.name for f in font_manager.fontManager.ttflist}
    for font in (
        "Microsoft YaHei",
        "Noto Sans CJK SC",
        "PingFang SC",
        "Source Han Sans SC",
        "SimHei",
    ):
        if font in names:
            return font
    raise RuntimeError("Install a CJK font or add one to select_font()")


def render(folder):
    raw = (folder / "window-data.js").read_text(encoding="utf-8").strip()
    data = json.loads(raw.removeprefix("window.WINDOW_RESULTS=").removesuffix(";"))
    sample = data["73101"]["base"]
    plt.rcParams.update(
        {
            "font.family": select_font(),
            "axes.unicode_minus": False,
            "font.size": 10,
            "axes.edgecolor": "#d7e1e6",
            "text.color": INK,
            "axes.labelcolor": MUTE,
            "ytick.color": MUTE,
            "xtick.color": MUTE,
        }
    )
    fig, axes = plt.subplots(
        4,
        2,
        figsize=(16, 8.85),
        dpi=120,
        sharex=True,
        sharey="row",
        gridspec_kw={"height_ratios": [3.65, 1.05, 1.05, 1.05]},
    )
    fig.subplots_adjust(
        left=0.05, right=0.96, top=0.814, bottom=0.095, wspace=0.18, hspace=0.45
    )
    fig.text(
        0.05, 0.937, "S3   |   同样的分红变化，交易时间不同", weight="bold", size=20
    )
    fig.text(
        0.05,
        0.893,
        "种子 73101    /    每根 K 线为 5 个个人 tick 的真实成交    /    4,000 名普通账户，决策机会总数相同",
        size=11,
        color=MUTE,
    )
    fig.text(
        0.96,
        0.938,
        "私人分红市场     /     活跃窗口实验",
        ha="right",
        size=11,
        color=TEAL,
    )
    fig.text(0.9, 0.893, "■  涨", size=11, color=COLORS[2], ha="right")
    fig.text(0.96, 0.893, "■  跌", size=11, color=COLORS[0], ha="right")
    window = slice(130, 270)
    ticks = [i * 5 + 2 for i in range(window.start, window.stop)]
    events = [(800, "首批上调"), (860, "开始扩散"), (1100, "扩散完成")]
    for j, (mode, title) in enumerate(
        [("fixed", "固定频率"), ("group-follow", "随机成群上线，连续跟进")]
    ):
        price, volume, center, active = axes[:, j]
        bars = sample[mode]["candles"][2][window]
        stats = sample[mode]["activity"][window]
        contract = sample["center"][2][window]
        price.set_title(
            title,
            loc="left",
            pad=13,
            color=INK if j == 0 else TEAL,
            size=15,
            weight="bold",
        )
        price.set_title("成交价 / 元", loc="right", pad=13, color=MUTE, size=10)
        for ax in axes[:, j]:
            ax.set_axisbelow(True)
            ax.grid(axis="y", color="#e5ecee", linewidth=0.65)
            ax.spines[["top", "right", "left"]].set_visible(False)
            ax.tick_params(length=0, labelsize=9, labelleft=True, pad=5)
            ax.margins(x=0)
            for t, _ in events:
                ax.axvline(t, ls=(0, (3, 3)), lw=0.8, color="#93a7b0", zorder=0)
        price.yaxis.set_major_locator(ticker.MultipleLocator(0.4))
        price.yaxis.set_major_formatter(ticker.FormatStrFormatter("%.2f"))
        price.margins(y=0.115)
        for t, label in events:
            align = "right" if t == 800 else "left"
            price.annotate(
                label,
                (t, 0.965),
                xycoords=("data", "axes fraction"),
                textcoords="offset points",
                xytext=(-4 if t == 800 else 4, 0),
                ha=align,
                va="top",
                color=MUTE,
                fontsize=9,
            )
        for x, (o, h, l, c, v, _) in zip(ticks, bars, strict=True):
            if c is None:
                continue
            col = COLORS[1 + (c > o) - (c < o)]
            price.vlines(x, l / 100, h / 100, color=col, lw=0.84)
            if c != o:
                price.add_patch(
                    Rectangle(
                        (x - 1.54, min(o, c) / 100),
                        3.08,
                        abs(o - c) / 100,
                        facecolor=col,
                        edgecolor=col,
                        lw=0.3,
                    )
                )
            else:
                price.hlines(o / 100, x - 1.54, x + 1.54, color=col, lw=1.2)
            volume.bar(x, v, width=3.35, color=col, alpha=0.82)
        volume.set_title("单边成交量 / 股", loc="left", size=10, color=MUTE, pad=4)
        volume.yaxis.set_major_locator(ticker.MaxNLocator(3, integer=True))
        for ax, left, right, a, b, color, second, limit in [
            (
                center,
                "人均分红中心",
                "正中心占比",
                [p[0] for p in contract],
                [p[1] for p in contract],
                PURPLE,
                BLUE,
                100,
            ),
            (
                active,
                "每 tick 活跃人数",
                "每 tick 新进入人数",
                [p[0] / 5 for p in stats],
                [p[1] / 5 for p in stats],
                TEAL,
                GOLD,
                1500 if j == 0 else 60,
            ),
        ]:
            ax.set_title(left, loc="left", size=10, color=color, pad=5)
            ax.set_title(right, loc="right", size=10, color=second, pad=5)
            ax.plot(ticks, a, color=color, lw=1.6)
            ax.tick_params(axis="y", labelcolor=color)
            other = ax.twinx()
            other.set_ylim(0, limit)
            other.plot(ticks, b, color=second, lw=1.2, ls="--")
            other.set_yticks([0, limit // 2, limit])
            other.spines[:].set_visible(False)
            other.tick_params(length=0, labelsize=9, labelcolor=second)
            if ax is center:
                other.yaxis.set_major_formatter(ticker.PercentFormatter(100))
        center.set_ylim(0, 100)
        center.set_yticks([0, 50, 100])
        active.set_ylim(0, 2400)
        active.set_yticks([0, 1200, 2400])
        active.set_xlim(650, 1350)
        active.set_xticks(list(range(700, 1350, 100)))
    fig.text(
        0.05,
        0.024,
        "分红中心按每股每 tick 的千分之一分计。下方两行实线读左轴，虚线读右轴。新进入人数两图刻度不同，固定组每次决策均计作进入。",
        color=MUTE,
        size=9,
    )
    fig.text(0.96, 0.024, "横轴为个人 tick", ha="right", color=MUTE, size=9)
    fig.savefig(folder / "window-comparison.png", facecolor="white")
    plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "folder",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "docs/dividend-lab",
        nargs="?",
    )
    render(parser.parse_args().folder)
