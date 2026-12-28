"""Show two post-breach observations at the same cutoff without rescaling time."""

import numpy as np

from script.dividend.analysis.episodes.bottom_context import load
from script.dividend.replay.macd_plot import BLUE, GOLD, RED, TEAL, candles_on, plt, style, tag
from script.dividend.analysis.episodes.s1_episode import DEST

GREY = "#526978"


def bars(data):
    return np.array(
        [[r[k] for k in ("open", "high", "low", "close", "volume")] for r in data]
    )


def draw():
    fig = plt.figure(figsize=(15, 10), facecolor="white")
    fig.text(0.05, 0.946, "破底后都有背离，也都收回了前低", weight="bold", size=22)
    fig.text(
        0.05,
        0.902,
        "上排看小底部形成前的大周期。下排按破位后第 40 tick 对齐，金色虚线右侧是随后 200 tick。",
        color=GREY,
        size=13,
    )
    cases = load("breach")
    for j, (stock, at) in enumerate((("S3", 429344), ("S2", 415784))):
        r = next(v for v in cases if v["at"] == at and v["stock"] == stock)
        macro = bars([d for d in load("macro") if d["stock"] == stock])
        data = [d for d in load("context-bars") if d["stock"] == stock]
        x = bars(data)
        left = 0.061 + j * 0.49
        width = 0.414

        def axes(y, h, left=left, width=width):
            return fig.add_axes([left, y, width, h])

        fig.text(
            left,
            0.844,
            stock
            + (
                "    越过前高后保持在上方"
                if j == 0
                else "    盘中冲过前高，收盘没站上去"
            ),
            size=15,
            weight="bold",
        )
        fig.text(
            left,
            0.803,
            f"120 tick   ·   近六根涨跌 {r['pre_move120']:+.2%}     DIF {'在零轴上' if not j else '在零轴下'}",
            size=11.5,
            color=GREY,
        )
        m = axes(0.65, 0.132)
        candles_on(m, macro)
        m.axvspan(17.5, 23.5, color="#fff0ca", ec="none", zorder=-2)
        m.set_ylabel("元", rotation=0, labelpad=14)
        fig.text(
            left,
            0.603,
            f"5 tick   ·   观察点 T{at}    前低 {r['floor'] / 100:.2f}    前高 {r['high'] / 100:.2f}",
            size=11.5,
            weight="bold",
        )
        p, vol, ind = axes(0.361, 0.222), axes(0.267, 0.077), axes(0.115, 0.126)
        candles_on(p, x)
        for ax in (p, vol, ind):
            style(ax, len(x))
            ax.axvspan(59.5, 100, color="#eff5fa", ec="none", zorder=-3)
            ax.axvline(59.5, color=GOLD, lw=1.3, ls="--")
            for k in range(1, len(data)):
                if data[k]["tick"] - data[k - 1]["tick"] > 5:
                    ax.axvline(k - 0.5, color="#849aaa", ls=":", lw=0.9)
        p.set_ylabel("元", rotation=0, labelpad=14)
        p.set_ylim(*((22.18, 23.82) if not j else (24.61, 26.85)))
        start = next((i for i, d in enumerate(data) if d["tick"] >= r["start"]), 0)
        for key in ("high", "floor"):
            p.hlines(r[key] / 100, start, 99, color="#6b869a", ls="--", lw=0.95)
        for key in ("old", "low_at"):
            k = next(k for k, d in enumerate(data) if d["tick"] == r[key])
            tag(p, k, x[k, 2] / 100, f"{x[k, 2] / 100:.2f}", -6, -22)
        if not j:
            tag(p, 67, x[67, 1] / 100, "连续收高于 23.09", 21, 28)
        else:
            tag(p, 77, x[77, 1] / 100, "最高 26.41", -6, 19)
        vol.bar(
            np.arange(len(x)),
            x[:, 4],
            width=0.75,
            color=np.where(x[:, 3] >= x[:, 0], RED, TEAL),
        )
        vol.set_ylabel("成交量\n（股）", size=10, rotation=0, labelpad=13)
        hist = np.array([d["hist"] for d in data])
        ind.bar(
            np.arange(len(x)), hist, color=np.where(hist > 0, RED, TEAL), width=0.75
        )
        ind.plot([d["dif"] for d in data], color=BLUE, lw=1.5)
        ind.plot([d["dea"] for d in data], color=GOLD, lw=1.3)
        ind.axhline(0, color=GREY, lw=0.75)
        ind.set_ylabel("MACD\n（分）", size=10, rotation=0, labelpad=13)
        ind.set_xticks(
            [9, 29, 49, 59, 69, 89, 99],
            ["−250", "−150", "−50", "0", "+50", "+150", "+200"],
        )
        fig.text(
            left,
            0.054,
            f"绿柱面积  {r['area1']:.1f} → {r['area2']:.1f}     期末收盘中位数  {r['median'] / 100:.3f} 元",
            weight="bold",
            size=12,
        )
    fig.text(
        0.061,
        0.013,
        "MACD（24，52，9）    蓝线 DIF    棕线 DEA    灰色竖点线为跨休市    ·    两例为事后选图，统计包含全部符合条件的样本。",
        size=10,
        color=GREY,
    )
    fig.savefig(DEST / "bottom-context.png", dpi=145)
    plt.close(fig)


if __name__ == "__main__":
    draw()
