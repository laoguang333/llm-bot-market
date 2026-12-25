"""Recreate price comparisons using the independently audited order-book paths."""

from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from pathlib import Path

import matplotlib as mpl
import numpy as np

mpl.use("Agg")
import matplotlib.pyplot as plt
from dividend_cycle_figures import BLUE, FADE, GOLD, INK, TEAL, VIOLET, finish, setup
from dividend_market_results import write_csv
from dividend_market_tapes import VIEW, require
from matplotlib.ticker import MaxNLocator

X = np.arange(-89, 201)
BASE = 59  # end of the 30 periods immediately before the intervention
END = 89
LAG = (0, 50, 200)
FOLLOW = ("trigger", "next50", "next200")
LABELS = {
    "taken": "止盈股数最多",
    "mass": "集中止盈伴随急跌",
    "sharp": "跌得最快",
    "lift": "抬升期止盈最多",
    "s4": "抬升期止盈最多",
    "drop": "跌得最快",
}


def read(folder: Path, name):
    with (folder / f"{name}.csv").open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


@dataclass
class Branch:
    case: str
    stock: str
    end: int
    price: dict
    info: dict
    fills: np.ndarray
    depth: np.ndarray

    @property
    def before(self):
        return self.price["replay"][BASE]

    def comparison(self, arm, key):
        base = self.price["replay"]
        alt = self.price[arm]
        change = self.info[arm]["first_change"]
        result = {
            "market": key,
            "case": self.case,
            "stock": self.stock,
            "end": self.end,
            "arm": arm,
            "first_change": change,
            "start_yuan": self.before / 100,
            "active": self.info["replay"]["active"],
            "taken": self.info["replay"]["taken"],
            "trailing": self.info["replay"]["trailing"],
            "changed_decisions": self.info[arm]["changed"],
        }
        for tag, offset in zip(FOLLOW, LAG, strict=True):
            orig = base[END + offset]
            alt_p = alt[END + offset]
            result.update(
                {
                    f"{tag}_original_yuan": orig / 100,
                    f"{tag}_alternative_yuan": alt_p / 100,
                    f"{tag}_gap_pp": float(100 * (alt_p - orig) / self.before),
                }
            )
        return result


def branches(folder, case):
    rows = [r for r in read(folder, "cases") if r["case"] == case]
    info = {r["arm"]: r for r in rows}
    require(
        len(rows) == len(info) and "replay" in info,
        "missing original or duplicate path",
    )
    stock = info["replay"]["stock"]
    t = int(info["replay"]["tick"])
    pts = [x for x in read(folder, "ticks") if x["case"] == case]
    p = {}
    fills = depth = None
    require({x["arm"] for x in pts} == set(info), "unexpected order-book branch")
    for arm, r in info.items():
        a = [x for x in pts if x["arm"] == arm]
        require(
            r["stock"] == stock
            and int(r["tick"]) == t
            and all(x["stock"] == stock and int(x["end_tick"]) == t for x in a),
            "unexpected time or stock",
        )
        require([int(x["tick"]) - t for x in a] == X.tolist(), "missing quote")
        prices = np.array([int(x["last"]) for x in a])
        require(
            all(
                prices[j] == round(100 * float(r[k]))
                for k, j in zip(
                    ("start", *FOLLOW), (BASE, END, END + 50, END + 200), strict=True
                )
            ),
            "case price differs from tape",
        )
        p[arm] = prices
        sold = np.array([int(x["taken"]) for x in a])
        require(
            int(sold[BASE + 1 : END + 1].sum()) == int(r["taken"]), "lost tagged sales"
        )
        if arm == "replay":
            fills = sold
            depth = np.array([int(x["bid_5c"]) for x in a])
    for arm, r in info.items():
        if arm == "replay":
            continue
        cut = int(r["first_change"]) - t + END if r["first_change"] else len(X)
        require(
            (
                cut == len(X)
                or (END < cut <= END + 50 if arm == "rebound" else BASE < cut <= END)
            )
            and np.array_equal(p[arm][:cut], p["replay"][:cut]),
            "branch diverged earlier than its first change",
        )
    if case != "drop":
        require(
            set(p) == {"replay", "remove"}
            and int(info["remove"]["taken"]) == 0
            and int(info["replay"]["taken"]) > 0,
            "invalid profit comparison",
        )
    return Branch(case, stock, t, p, info, fills, depth)


def header(f, name, subtitle, keys):
    y = f.get_figheight()
    f.text(0.04, 1 - 0.52 / y, name, weight="bold", fontsize=19.5)
    f.text(0.04, 1 - 0.86 / y, subtitle, color=FADE, fontsize=10.8)
    for j, (text, color, ls) in enumerate(keys):
        x = 0.675 + j * 0.16
        f.add_artist(
            mpl.lines.Line2D(
                [x, x + 0.03],
                [1 - 0.427 / y] * 2,
                color=color,
                lw=2,
                ls=ls,
                transform=f.transFigure,
            )
        )
        f.text(
            x + 0.037, 1 - 0.465 / y, text, color=color, fontsize=11.3, weight="bold"
        )


def axes(f, left, width, bottom, height, bounds, ticks):
    ax = f.add_axes((left, bottom, width, height))
    ax.set_xlim(bounds)
    ax.set_xticks(ticks)
    ax.yaxis.set_major_locator(MaxNLocator(4, min_n_ticks=3))
    ax.tick_params(axis="both", labelsize=9)
    ax.grid(axis="y")
    ax.axvspan(-30, 0, color="#fcf2d8", zorder=-6)
    ax.axvline(0, color=GOLD, alpha=0.52, lw=0.8)
    return ax


def line(ax, a, arm, c, ls, lo, hi):
    index = (lo <= X) & (X <= hi)
    x = X[index]
    val = a.price[arm][index] / 100
    ax.plot(x, val, c=c, ls=ls, lw=1.55, zorder=3)
    marks = x == 0
    ax.scatter(
        x[marks], val[marks], s=22, edgecolor="white", linewidth=0.5, color=c, zorder=4
    )


def profit_chart(cases, out, name, scope):
    setup()
    height = 2.09 + 2.88 * len(cases)
    f = plt.figure(figsize=(14.25, height))
    header(f, name, scope, [("原样重放", TEAL, "-"), ("去掉止盈单", VIOLET, "--")])
    for i, (source, a) in enumerate(cases):
        top = 1 - (1.73 + 2.88 * i) / height
        y = top - 1.74 / height
        h = 1.64 / height
        col = 0.071
        unit = int(a.info["replay"]["taken"])
        pct = unit / int(a.info["replay"]["active"])
        f.text(
            col,
            top + 0.36 / height,
            f"{a.stock}   {source}  ·  {LABELS[a.case]}",
            color=INK,
            weight="bold",
            fontsize=12.6,
        )
        f.text(
            0.409,
            top + 0.36 / height,
            f"第 {a.end - 30:,} 至 {a.end:,} 期　·　止盈 {unit:,} 股，占主动卖出 {pct:.2%}",
            fontsize=10.4,
            color=FADE,
        )
        ax = axes(f, col, 0.345, y, h, (-42, 4), [-40, -30, -20, -10, 0])
        bx = axes(f, 0.475, 0.29, y, h, (-30, 200), [-30, 0, 50, 100, 150, 200])
        for arm, c, ls in [("replay", TEAL, "-"), ("remove", VIOLET, "--")]:
            line(ax, a, arm, c, ls, -42, 4)
            line(bx, a, arm, c, ls, -30, 200)
        ax.set_title(
            "窗口放大　·　每期最后成交（元）", fontsize=9.5, loc="left", color=FADE
        )
        bx.set_title("延长观察至窗口后 200 期", fontsize=9.5, loc="left", color=FADE)
        # Pin the times of executed sales under the price curve, not at order submission.
        sale = a.fills[BASE + 1 : END + 1]
        idx = np.flatnonzero(sale)
        ax.vlines(
            idx - 29,
            0,
            0.16 * sale[idx] / sale.max(),
            color=GOLD,
            alpha=0.75,
            lw=3,
            transform=ax.get_xaxis_transform(),
            zorder=1,
        )
        low, high = ax.get_ylim()
        ax.set_ylim(low - (high - low) * 0.18, high)
        for j, title in enumerate(["时点", "原样", "去掉"]):
            f.text(
                0.822 + 0.061 * j,
                top - 0.047 / height,
                title,
                fontsize=9.6,
                color=FADE,
                ha="right",
            )
        for j, (label, pt) in enumerate(
            [("期初", BASE), ("期末", END), ("+50", END + 50), ("+200", END + 200)]
        ):
            for k, (v, c) in enumerate(
                [
                    (label, FADE),
                    (f"{a.price['replay'][pt] / 100:.2f}", TEAL),
                    (f"{a.price['remove'][pt] / 100:.2f}", VIOLET),
                ]
            ):
                f.text(
                    0.822 + 0.061 * k,
                    top - (0.43 + j * 0.397) / height,
                    v,
                    ha="right",
                    fontsize=10.5,
                    color=c,
                    weight="bold" if j == 1 else "normal",
                )
    f.text(
        0.04,
        0.54 / height,
        "横轴以窗口结束为 0。浅黄区间是 30 期干预期，左图金色短柱按本行最高值缩放，表示原样重放时各期的实际止盈股数。",
        color=FADE,
        fontsize=9.6,
    )
    f.text(
        0.04,
        0.24 / height,
        "只在指定股票和时段过滤有明确止盈标记的卖单。双方保留撤单，所有人都可继续交易。价格差包括其他交易者的反应。",
        color=FADE,
        fontsize=9.6,
    )
    finish(f, out)


def fall_chart(groups, out):
    """Ask changes and bids get separate panels so their paths remain distinguishable."""
    setup()
    f = plt.figure(figsize=(14.25, 8.55))
    header(
        f,
        "最快的下跌，改变哪一类订单会减缓？",
        "同一列共用一个开局和一个 S5 下跌窗口。各次只改变图例中指定的委托，价格为每期末的最后成交（元）。",
        [("原样重放", TEAL, "-")],
    )
    for i, (source, a) in enumerate(groups):
        col = 0.069 + i * 0.465
        f.text(
            col,
            0.826,
            f"{source}　·　{a.end - 30:,} 至 {a.end:,} 期　·　{float(a.info['replay']['trigger_pct']):+.2f}%",
            fontsize=12.5,
            weight="bold",
        )
        names = [
            ("参与改价的短龄买单", [("keep", "保留买单"), ("skip", "只撤不重报")]),
            ("卖单的定价", [("post", "主动卖价提到卖一"), ("join", "挂单不压低卖一")]),
            ("急跌后的承接", [("rebound", "暂停收息、折价户新买单")]),
        ]
        for j, (heading, arms) in enumerate(names):
            y = 0.61 - 0.241 * j
            bounds = (-30, 200) if j == 2 else (-50, 20)
            ticks = (
                [-30, 0, 50, 100, 150, 200]
                if j == 2
                else [-50, -40, -30, -20, -10, 0, 10, 20]
            )
            ax = axes(f, col, 0.396, y, 0.15, bounds, ticks)
            if j == 2:
                ax.axvspan(0, 50, color="#e7eff9", zorder=-6)
            f.text(col, y + 0.169, heading, fontsize=10.3, weight="bold")
            for k, (arm, label) in enumerate(arms):
                c = [VIOLET, BLUE][k]
                line(ax, a, arm, c, ["--", ":"][k], *bounds)
                f.text(
                    col + 0.174 + k * 0.109,
                    y + 0.169,
                    label,
                    fontsize=9.3,
                    color=c,
                    weight="bold",
                )
            line(ax, a, "replay", TEAL, "-", *bounds)
    f.text(
        0.04,
        0.057,
        "横轴以急跌窗口结束为 0。浅黄标出急跌的 30 期。前两行只在这段内干预，末行只在随后 50 期（蓝底）暂停两类交易者的新买单。",
        fontsize=9.7,
        color=FADE,
    )
    f.text(
        0.04,
        0.022,
        "保留与只撤两组都抑制相应的新单。卖单改价保留原有效期，必须立即成交的委托未成交就撤销。各分支此后继续独立成交。",
        fontsize=9.7,
        color=FADE,
    )
    finish(f, out)


def render(root):
    old = root / "book"
    main = root / "book-rolling"
    trail = root / "book-trailing"
    peaks = [
        (name, branches(folder, "taken"))
        for name, folder in [("历史局", old), ("轮换主局", main)]
    ]
    falls = [
        (name, branches(folder, "drop"))
        for name, folder in [("历史局 601001", old), ("轮换主局 601501", main)]
    ]
    follow = [
        (name, branches(trail, case))
        for case, name in [
            ("mass", "抬升前"),
            ("sharp", "抬升前"),
            ("lift", "增长中"),
            ("s4", "同期参照"),
        ]
    ]
    profit_chart(
        peaks,
        root / "profit-replays.png",
        "出现大量止盈时，过滤卖单后的价格路径",
        "S5　·　历史局开局 601001，主局开局 601501　·　两局各取全程止盈股数最多的 30 期",
    )
    fall_chart(falls, root / "book-replays.png")
    profit_chart(
        follow,
        root / "trailing-replays.png",
        "跟踪止盈实验，去掉止盈单后还会跌吗？",
        "开局 601501　·　S5 在第 6 至 54 万期抬升　·　S4 保持自己的分红过程",
    )
    rows = []
    for folder, cases in [
        (old, [peaks[0], falls[0]]),
        (main, [peaks[1], falls[1]]),
        (trail, follow),
    ]:
        for _, a in cases:
            rows.extend(
                a.comparison(arm, folder.name) for arm in a.info if arm != "replay"
            )
    require(len(rows) == 17, "unexpected number of interventions")
    write_csv(root / "book_effects.csv", rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tables", type=Path, default=VIEW / "market")
    render(parser.parse_args().tables)
