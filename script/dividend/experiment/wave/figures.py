"""Draw actual paths and paired mean gaps. Never smooth or interpolate missing fills."""

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.font_manager import fontManager

from .summary import groups

INK = "#193444"
BUY = "#be4735"
SELL = "#00786a"
BASE = "#756653"


def setup():
    fonts = {f.name for f in fontManager.ttflist}
    for f in ("Microsoft YaHei", "Noto Sans CJK SC", "SimHei", "PingFang SC"):
        if f in fonts:
            plt.rcParams["font.family"] = f
            break
    plt.rcParams.update(
        {
            "axes.unicode_minus": False,
            "font.size": 10,
            "text.color": INK,
            "axes.labelcolor": INK,
            "xtick.color": "#516674",
            "ytick.color": "#516674",
        }
    )


def style(ax):
    ax.spines[:].set_visible(False)
    ax.tick_params(length=0, pad=5)
    ax.grid(axis="y", color="#dce4e5", lw=0.7)
    ax.axhline(0, color="#90a6ac", lw=0.85)
    ax.set_axisbelow(True)


def examples(rows, dest, n=800):
    setup()
    fig, axes = plt.subplots(2, 2, figsize=(12.8, 7.9))
    fig.subplots_adjust(
        left=0.064, right=0.98, top=0.817, bottom=0.124, hspace=0.52, wspace=0.16
    )
    fig.text(
        0.04, 0.938, "同样走得流畅，停手后的结果可以相反", fontsize=21, weight="bold"
    )
    fig.text(
        0.04,
        0.89,
        f"{n:,} 户按进度组  /  起点价 = 0%     灰线为此前收盘，棕色虚线为无操作路径，浅色带内为额外席交易期",
        fontsize=12,
    )
    cases = [
        ("thirdUp", 1, "三买拉升后继续涨", lambda r: r["carry"]),
        ("thirdUp", 1, "三买拉升后丢掉大半涨幅", lambda r: not r["half"]),
        ("longDown", -1, "长跌再砸，早段反弹", lambda r: r["reverse1"]),
        (
            "longDown",
            -1,
            "长跌再砸，后段继续跌",
            lambda r: not r["reverse1"] and r["carry"],
        ),
    ]
    for ax, (kind, d, label, condition) in zip(axes.flat, cases, strict=True):
        pool = [
            r
            for r in rows
            if r["accounts"] == n + 7
            and r["slope"] == 500
            and r["kind"] == kind
            and r["side"] == d
            and r["smooth"]
            and condition(r)
        ]
        if not pool:
            raise ValueError(label)
        r = sorted(pool, key=lambda r: r["late"])[len(pool) // 2]
        style(ax)
        color = BUY if d == 1 else SELL
        ax.axvspan(0, 120, color=color, alpha=0.08, lw=0)
        ax.axvline(120, color=color, alpha=0.4, lw=0.9)
        history = np.fromstring(r["history"], sep=" ")[-37:]
        ax.plot(np.arange(-360, 1, 10), history, color="#7d939d", lw=1.4)
        for k, c, ls in [("base_path", BASE, "--"), ("path", color, "-")]:
            y = np.fromstring(r[k], sep=" ")
            ax.plot(
                np.arange(0, 721, 10), y, color=c, lw=2 if k == "path" else 1.45, ls=ls
            )
        if r["edge"] != "0":
            ax.hlines(
                100 * (int(r["edge"]) / int(r["price"]) - 1),
                -360,
                0,
                lw=1,
                linestyle=":",
                color="#6c4d93",
            )
        ax.set_xticks(
            [-360, -180, 0, 120, 360, 600, 720],
            ["−360", "−180", "开始", "停手", "+240", "+480", "+600"],
        )
        ax.set_xlim(-360, 720)
        ax.yaxis.set_major_formatter("{x:g}%")
        ax.set_title(label, loc="left", fontsize=13, color=color, pad=21, weight="bold")
        ax.text(
            0,
            1.025,
            f"{r['seed']}  S{int(r['stock']) + 1}  T{r['at']}   |   停手 {d * r['stop']:+.2f}%    后段 {d * r['late']:+.2f}%    原局后段 {d * r['base_late']:+.2f}%",
            transform=ax.transAxes,
            fontsize=9.5,
        )
    fig.text(
        0.04,
        0.033,
        "每 10 个开市 tick 一点。停手后标注经过的 tick 数，后段取 +481 至 +600 的中位数。按结果挑选案例，只用于看形态。",
        fontsize=10.5,
        color="#516674",
    )
    fig.savefig(dest / ("examples.png" if n == 800 else "default.png"), dpi=150)
    plt.close(fig)


def persistence(rows, dest):
    setup()
    fig, axes = plt.subplots(1, 2, figsize=(12.6, 4.6))
    fig.subplots_adjust(left=0.068, right=0.98, top=0.735, bottom=0.215, wspace=0.18)
    fig.text(
        0.038, 0.895, "停手后，比原局多走的那一段还剩多少？", fontsize=20, weight="bold"
    )
    fig.text(
        0.038,
        0.81,
        "独立复验  /  800 户，6 个新种子。操作方向为正，单位为起价的百分点。",
        fontsize=11,
    )
    chosen = groups(rows, ["kind", "side"])
    x = [0, 120, 240, 360, 600, 1080, 2160]
    for ax, (d, pairs, col) in zip(
        axes,
        [
            (1, [("thirdUp", "三买拉升"), ("insideUp", "上破回中枢拉升")], BUY),
            (-1, [("longDown", "长跌再砸"), ("shortDown", "短跌再砸")], SELL),
        ],
        strict=True,
    ):
        style(ax)
        for (k, name), c in zip(pairs, [col, BASE], strict=True):
            sub = chosen[k, d]
            y = [
                np.mean([r[f"delta_level{j}" if j else "delta_stop"] for r in sub])
                for j in x
            ]
            ax.plot(
                x, y, marker="o", ms=4, lw=2, color=c, label=f"{name}  n={len(sub)}"
            )
        ax.set_xticks(
            [0, 240, 600, 1080, 2160], ["停手", "+240", "+600", "1 日", "2 日"]
        )
        ax.set_ylim(-1, 5.5)
        ax.legend(frameon=False, ncols=2, loc="upper right", fontsize=9)
    fig.text(
        0.038,
        0.062,
        "每个时点先在同一起点比较操作与空白，再对全部尝试取平均。停手位取最后 10 tick，其余点取此前 120 tick 的中位数。",
        fontsize=10,
        color="#516674",
    )
    fig.savefig(dest / "persistence.png", dpi=150)
    plt.close(fig)
