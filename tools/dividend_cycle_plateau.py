"""One retrospective fixed-center selloff, from already settled five-tick bars."""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
from dividend_cycle_check import ROLES
from dividend_cycle_figures import (
    BLUE,
    FADE,
    GOLD,
    INK,
    RED,
    TEAL,
    VIOLET,
    caption,
    finish,
    heading,
    label,
    plt,
    setup,
)
from dividend_cycle_report import SCHEMA
from dividend_five_check import read, require
from dividend_five_report import csv_file
from dividend_lab import digest

NAMES = [*ROLES, "chart", "oracle"]
DISPLAY = [
    "收息",
    "轮动",
    "折价",
    "防守",
    "趋势",
    "逆势",
    "单边价差",
    "订单流",
    "双边做市",
    "技术席位",
    "全知席位",
]


def select(data):
    phase = next(r for r in data["dynamics"] if r["phase"] == "tail")
    events = [
        e
        for e in data["selloffs"]
        if e["stock"] == "S5"
        and e["tick"] - 94 >= phase["start"]
        and e["tick"] + 200 <= phase["end"]
        and e["complete"]
    ]
    require(events, "no complete plateau example")
    return max(events, key=lambda r: (r["worst_pct"], -r["tick"]))


def details(tape, event):
    require(
        tape["width"] == 5 and tape["stocks"] == ["S1", "S2", "S3", "S4", "S5"],
        "expected five stocks",
    )
    window = []
    t = event["tick"]
    for stock, bars in zip(tape["stocks"], tape["bars"], strict=True):
        for at in range(t - 90, t + 201, 5):
            b = bars[at // 5]
            require(
                b["end"] == at and b["volume"] and b["low"] <= b["close"] <= b["high"],
                "missing or misaligned close",
            )
            amounts = [*b["net_roles"], b["net_chart"], b["net_oracle"]]
            require(
                sum(amounts) == 0 and sum(v for v in amounts if v > 0) <= b["volume"],
                "bad inventory",
            )
            window.append(
                {
                    "tick": at,
                    "relative": at - t,
                    "stock": stock,
                    "center": b["mean_center"],
                    "close": b["close"] / 100,
                    "low": b["low"] / 100,
                    "high": b["high"] / 100,
                    "volume": b["volume"],
                    **dict(zip(NAMES, amounts, strict=True)),
                }
            )
    s5 = [r for r in window if r["stock"] == "S5"]
    through = {r["relative"]: r["close"] for r in s5}
    require(len({r["center"] for r in s5}) == 1, "not a fixed center")
    require(
        through[-30] == event["price_start"]
        and through[0] == event["price_trigger"]
        and through[200] == event["price_200"]
        and min(v for k, v in through.items() if k >= 0) == event["price_low"]
        and through[event["low_at"] - t] == event["price_low"],
        "inconsistent event",
    )
    return window


def draw(rows, ev, ident, dst):
    setup()
    fig, (ax, bx, cx) = plt.subplots(
        3,
        1,
        sharex=True,
        figsize=(12.9, 10.6),
        gridspec_kw={"height_ratios": [1.25, 1, 1.65]},
    )
    fig.subplots_adjust(left=0.12, right=0.948, top=0.826, bottom=0.155, hspace=0.35)
    focus = [r for r in rows if r["stock"] == "S5"]
    rel = np.array([r["relative"] for r in focus])
    c = [r["close"] for r in focus]
    heading(
        fig,
        "分红已经固定，一次 S5 急跌前后谁在买卖？",
        f"开局 {ident['seed']}　/　S5 中心恒为 {focus[0]['center']:g}　/　T 为第 {ev['tick']:,} tick　/　选取平台期有完整记录的最深急跌",
    )
    label(ax, "S5 成交价 · 元　　每 5 tick 取最后成交，阴影为真实成交范围")
    ax.fill_between(
        rel,
        [r["low"] for r in focus],
        [r["high"] for r in focus],
        color=TEAL,
        alpha=0.19,
        lw=0,
    )
    ax.plot(rel, c, color=TEAL, lw=2.1)
    marked = set()
    for x, offset, anchor in [
        (-30, (0, 9), "center"),
        (0, (9, 5), "left"),
        (ev["low_at"] - ev["tick"], (10, -8), "left"),
        (200, (-2, 10), "right"),
    ]:
        if x in marked:
            continue
        marked.add(x)
        value = c[rel.tolist().index(x)]
        ax.scatter(x, value, color=TEAL, edgecolor="white", s=36, zorder=5)
        ax.annotate(
            f"{value:.2f}",
            (x, value),
            textcoords="offset points",
            xytext=offset,
            ha=anchor,
            color=INK,
            weight="bold",
            fontsize=10,
        )
    ax.margins(y=0.18)
    label(bx, "其余四股相对 T−30 的价格变化 · %")
    for i, col in enumerate([RED, GOLD, BLUE, VIOLET], 1):
        v = np.array([r["close"] for r in rows if r["stock"] == f"S{i}"])
        bx.plot(rel, (v / v[rel == -30] - 1) * 100, label=f"S{i}", color=col, lw=1.8)
    bx.legend(loc="lower right", ncol=4, bbox_to_anchor=(1.0, 1.0))
    bx.axhline(0, color=FADE, lw=0.65)
    label(cx, "S5 每 5 tick 净买入股数，按实际成交双方归属")
    cx.grid(False)
    qty = np.array([[r[k] for r in focus] for k in NAMES])
    bound = max(1, np.max(abs(qty)))
    from matplotlib import colors

    palette = colors.LinearSegmentedColormap.from_list(
        "sales", [RED, "#fff", "#00756e"]
    )
    heat = cx.imshow(
        qty,
        extent=(rel[0] - 2.5, rel[-1] + 2.5, len(NAMES) - 0.5, -0.5),
        interpolation="nearest",
        aspect="auto",
        cmap=palette,
        vmin=-bound,
        vmax=bound,
    )
    cx.set_yticks(range(len(NAMES)), DISPLAY)
    cx.set_xticks(
        [-90, -60, -30, 0, 30, 60, 90, 120, 150, 180, 200],
        ["−90", "−60", "−30", "T", "+30", "+60", "+90", "+120", "+150", "+180", "+200"],
    )
    for a in (ax, bx, cx):
        for pos in (-30, 0):
            a.axvline(pos, ls="--", lw=0.85, c=FADE, zorder=3)
        a.set_xlim(-92.5, 202.5)
    bar = fig.colorbar(
        heat,
        cax=fig.add_axes([0.33, 0.083, 0.41, 0.014]),
        orientation="horizontal",
        ticks=[-bound, 0, bound],
    )
    bar.set_ticklabels([f"净卖出 {bound:,} 股", "0", f"净买入 {bound:,} 股"])
    caption(
        fig,
        "两条虚线对应急跌窗口起点和触发点。净买卖只按成交计算，看不出哪些订单被撤回或谁先发起成交。其他股票同期变动不能证明因果。",
    )
    finish(fig, dst)


def generate(source, cache, out):
    record = read(cache)
    ident = record["ident"]
    require(
        record["schema"] == SCHEMA
        and ident["policy"] in ("early", "earlyclosed")
        and digest(source / "bars.json") == record["files"]["bars.json"],
        "source mismatch",
    )
    event = select(record["table"])
    rows = details(read(source / "bars.json"), event)
    out.mkdir(exist_ok=True, parents=True)
    csv_file(out / "plateau-case.csv", [{**ident, **r} for r in rows])
    draw(rows, event, ident, out / "plateau-case.png")
    print(ident, "trigger", event["tick"], "worst close", event["price_low"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("source", "record", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    generate(args.source, args.record, args.out)
