"""Plot traded prices for pristine level-zero beast equipment, by kind and season."""
import argparse
import json
import math
import os
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from matplotlib.ticker import FuncFormatter, NullLocator

from study_beast_progression import ROOT, rows
from study_beast_units import KINDS


NAMES = dict(zip(KINDS, ("鼠", "豹", "虎", "狮", "象")))
DEFAULT_DIR = ROOT / "runs/beast-base-v13"
MEDIAN, HIGH = "#146578", "#b54524"
LATE_BG, INK, MUTED = "#edf2f4", "#203743", "#50646e"


@dataclass
class Season:
    name: str
    seed: int
    ticks: int
    windows: dict
    tail: dict


def read_season(directory, window, tail):
    config = json.loads((directory / "summary.json").read_bytes())["config"]
    ticks = config["ticks"]
    durability = 8 if (config.get("championship") or {}).get("base_market") else 4
    base_skus = {f"{kind}-L0-D{durability}": kind for kind in KINDS}
    bins = {k: [Counter() for _ in range(math.ceil(ticks / window))] for k in KINDS}
    late = {k: Counter() for k in KINDS}
    for r in rows(directory, "trades.csv"):
        kind = base_skus.get(r["asset"])
        if kind is None:
            continue
        tick, price, qty = int(r["tick"]), int(r["price_cents"]), int(r["qty"])
        if not (0 <= tick < ticks and price > 0 and qty > 0):
            raise ValueError(f"Invalid trade in {directory}: {r}")
        bins[kind][tick // window][price] += qty
        if tick >= ticks - tail:
            late[kind][price] += qty
    return Season(directory.name, config["seed"], ticks, bins, late)


def price_quantiles(prices):
    """Nearest-rank P50 and P90 in yuan, weighted by number of pieces."""
    total = prices.total()
    if not total:
        return math.nan, math.nan
    middle, high = (total + 1) // 2, (9 * total + 9) // 10
    seen = 0
    median = None
    for cents, qty in sorted(prices.items()):
        seen += qty
        if seen >= middle and median is None:
            median = cents / 100
        if seen >= high:
            return median, cents / 100


def timeline(seasons, window, tail, path):
    n = len(seasons)
    fig, axes = plt.subplots(len(KINDS), n, squeeze=False, sharex=True, sharey=True,
                             figsize=(max(8, 1.4 + 4.3*n), 9.4))
    fig.subplots_adjust(left=.105, right=.98, top=.84, bottom=.075, hspace=.18, wspace=.075)
    fig.text(.036, .968, "五种基础装备的成交价走势", size=21, weight="bold", va="top")
    fig.text(.037, .912, f"零级、满耐久  ·  每 {window} tick 按成交件数计算  ·  元 / 件，对数刻度", color=MUTED, size=11)
    legend = [Line2D([], [], color=MEDIAN, lw=2.4, label="中位价"),
              Line2D([], [], color=HIGH, lw=1.8, label="90 分位价"),
              Patch(facecolor=LATE_BG, label=f"末段 {tail} tick")]
    fig.legend(handles=legend, loc="upper right", bbox_to_anchor=(.985, .98),
               ncol=3 if n >= 2 else 1, frameon=False, fontsize=10)
    for col, season in enumerate(seasons):
        edges = [*range(0, season.ticks, window), season.ticks]
        for row, kind in enumerate(KINDS):
            ax = axes[row, col]
            ax.set_yscale("log")
            ax.axvspan(max(0, season.ticks-tail), season.ticks, color=LATE_BG, lw=0)
            mid, high = zip(*(price_quantiles(c) for c in season.windows[kind]))
            for series, color, width in ((high, HIGH, 1.55), (mid, MEDIAN, 1.95)):
                ax.stairs(series, edges, baseline=None, color=color, linewidth=width)
            ax.grid(axis="y", which="major", color="#c8d4d8", lw=.6, alpha=.7)
            ax.tick_params(axis="both", labelsize=8, length=0, pad=3)
            ax.yaxis.set_minor_locator(NullLocator())
            ax.spines[["left", "right", "top"]].set_visible(False)
            ax.spines["bottom"].set_color("#c1cbd0")
            if row == 0:
                title = f"种子 {season.seed}"
                if sum(s.seed == season.seed for s in seasons) > 1:
                    title = season.name
                ax.set_title(title, size=12, pad=9)
            if col == 0:
                ax.set_ylabel(NAMES[kind], rotation=0, labelpad=15, size=16,
                              weight="bold", va="center")
    axis = axes[-1, 0]
    lo, hi = axis.get_ylim()
    step = max(1, math.ceil(math.log10(hi / lo) / 5))
    ticks = [10.0**k for k in range(math.ceil(math.log10(lo)), math.floor(math.log10(hi))+1, step)]
    axis.set_yticks(ticks)
    axis.yaxis.set_major_formatter(FuncFormatter(lambda x, _: f"{x:,.0f}" if x >= 1 else f"{x:g}"))
    last = max(s.ticks for s in seasons)
    axis.set_xticks(sorted({round(i * last / 4) for i in range(5)}))
    axis.set_xlim(0, last)
    fig.text(.535, .016, "赛季 tick", ha="center", size=10, color=MUTED)
    fig.savefig(path, dpi=150)
    plt.close(fig)


def distribution(seasons, tail, path):
    fig = plt.figure(figsize=(12, 5.1))
    fig.text(.04, .94, "末段同款基础装，成交在什么价位？", size=20, weight="bold", va="top")
    limit = min(tail, min(s.ticks for s in seasons))
    period = f"各季最后 {tail} tick" if limit == tail else f"各季最多取最后 {tail} tick"
    fig.text(.041, .815, f"零级、满耐久  ·  {len(seasons)} 个赛季合并  ·  {period}  ·  按成交件数统计", size=11, color=MUTED)
    ax = fig.add_axes([.09, .14, .53, .55])
    ax.set(xlim=(0,100), ylim=(4.5,-.5))
    ax.axis("off")
    colors = [MEDIAN, "#cbd5d8", HIGH]
    labels = ["≤ 0.05 元", "0.06–99.99 元", "≥ 100 元"]
    fig.legend(handles=[Patch(color=c, label=s) for c,s in zip(colors,labels)],
               loc="upper left", bbox_to_anchor=(.082,.785), borderaxespad=0,
               ncol=3, columnspacing=1.3, frameon=False, fontsize=10)
    columns = [.718, .835, .958]
    for x, label in zip(columns, ["中位价（元）", "90 分位价（元）", "成交件数"]):
        fig.text(x,.735,label,ha="right",size=10,color=MUTED)
    for i,kind in enumerate(KINDS):
        prices = Counter()
        for season in seasons:
            prices.update(season.tail[kind])
        qty = prices.total()
        low = sum(n for cents,n in prices.items() if cents <= 5)
        high = sum(n for cents,n in prices.items() if cents >= 10000)
        ax.text(-4,i,NAMES[kind],ha="right",va="center",weight="bold",size=14)
        left = 0.
        for n, color in zip((low, qty-low-high, high), colors):
            width = 100*n/qty if qty else 0.
            ax.barh(i, width, left=left, height=.65, color=color)
            if width >= 9:
                ax.text(left+width/2, i, f"{width:.1f}%", ha="center", va="center",
                        color=INK if color == colors[1] else "white", size=11)
            left += width
        y = fig.transFigure.inverted().transform(ax.transData.transform((0,i)))[1]
        median, upper = price_quantiles(prices)
        values = (f"{median:,.2f}", f"{upper:,.2f}", f"{qty:,}") if qty else ("—","—","0")
        for x,value in zip(columns, values):
            fig.text(x,y,value,ha="right",va="center",size=12)
    fig.text(.041,.055,"每行合计 100%。90 分位价表示约九成成交件数的价格在此及以下。",color=MUTED,size=10)
    fig.savefig(path,dpi=150)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("seasons", nargs="*", type=Path, help="Season output directories with trades.csv and summary.json")
    parser.add_argument("--window", type=int, default=50, help="Non-overlapping trend window in ticks")
    parser.add_argument("--tail", type=int, default=600, help="End-of-season window in ticks")
    parser.add_argument("--out", type=Path, default=DEFAULT_DIR/"base-price-charts")
    args = parser.parse_args()
    if min(args.window, args.tail) < 1:
        parser.error("--window and --tail must be positive")
    if os.name == "nt":
        from build_release import windows_build_budget
        windows_build_budget()
    plt.rcParams.update({"font.family":"sans-serif","font.sans-serif":
                         ["Microsoft YaHei", "Noto Sans CJK SC", "PingFang SC", "SimHei", "DejaVu Sans"],
                         "text.color":INK, "axes.labelcolor":INK, "xtick.color":MUTED, "ytick.color":MUTED})
    dirs = args.seasons or [DEFAULT_DIR/"graded"/f"{seed}-market" for seed in (81101,81102,81103)]
    seasons = [read_season(d, args.window, args.tail) for d in dirs]
    args.out.mkdir(parents=True, exist_ok=True)
    timeline(seasons, args.window, args.tail, args.out/"base-price-timeline.png")
    distribution(seasons, args.tail, args.out/"base-price-distribution.png")
    print(f"Charts saved in {args.out.resolve()}")


if __name__ == "__main__":
    main()
