"""Compare the two rounds in a matched contest report using completed candles.

Run with python -B -m script.dividend.contest_charts runs/aris-a11v.
shape.csv contains pooled five-stock statistics per game and width. Rows with
seed=mean are unweighted means over seeds. Ratios are fractions. Undefined
statistics stay blank. comparison.png shows only the first listed seed.
"""

import argparse
import csv
import json
from itertools import combinations
from pathlib import Path

import duckdb
import numpy as np
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.font_manager import fontManager
from matplotlib.ticker import MaxNLocator

from script.dividend.market.history import Source

WIDTHS = (60, 360)


def mean(values):
    values = [x for x in values if x is not None]
    return float(np.mean(values)) if values else None


def shape(bars, daily):
    """bars[stock, open-time slot, OHLCV] has NaNs for slots without trades.

    Run length counts nonzero close-to-close returns. Reversal is conditional
    on both adjacent returns being nonzero. Wick shares average the fraction
    of each nonzero high-low range. Daily moves compare consecutive trading
    days, excluding day one. Flat counts unchanged closes among known returns.
    """
    o, h, l, c, v = np.moveaxis(bars, -1, 0)
    change = np.diff(c) / c[:, :-1]
    # Flat and missing returns break directional runs. Never join two stocks.
    direction = np.sign(np.nan_to_num(change))
    runs = []
    for row in direction:
        if not len(row):
            continue
        cuts = np.flatnonzero(np.diff(row)) + 1
        starts = np.r_[0, cuts]
        runs.extend(np.diff(np.r_[starts, len(row)])[row[starts] != 0])
    turns = direction[:, :-1] * direction[:, 1:]
    turns = turns[turns != 0]
    spread = h - l
    ranged = spread > 0
    upper = (h - np.maximum(o, c))[ranged] / spread[ranged]
    lower = (np.minimum(o, c) - l)[ranged] / spread[ranged]
    # Pearson correlations use pairwise-complete, simultaneous close returns.
    correlations = []
    for a, b in combinations(change, 2):
        valid = np.isfinite(a) & np.isfinite(b)
        a, b = a[valid], b[valid]
        if len(a) >= 2 and np.ptp(a) and np.ptp(b):
            correlations.append(np.corrcoef(a, b)[0, 1])
    delta = np.abs(np.diff(daily))
    prev = daily[:, :-1]
    valid = np.isfinite(delta)
    daily_abs = delta[valid] / prev[valid]
    known = change[np.isfinite(change)]
    return dict(
        run_mean=mean(runs),
        run_max=max(runs, default=None),
        reversal=mean(turns < 0),
        upper_wick=mean(upper),
        lower_wick=mean(lower),
        corr=mean(correlations),
        abs_corr=mean(np.abs(correlations)),
        daily_max_abs=max(daily_abs, default=None),
        daily_ge10=mean(daily_abs >= 0.10),
        empty=np.isnan(c).mean(),
        flat=mean(known == 0),
        volume=int(np.nansum(v)),
    )


def read_bars(con, src, days, stocks):
    """Align both periods on the run calendar and reconcile every traded day."""
    clock = src.clock
    grids = {
        w: np.full((len(stocks), days * ((clock.opened + w - 1) // w), 5), np.nan)
        for w in WIDTHS
    }
    daily = np.array([s["close_path"] for s in stocks], dtype=float)
    for i, stock in enumerate(stocks):
        symbol = stock["stock"]
        series = src.periods(con, symbol, widths=WIDTHS)
        for w, data in series.items():
            rows = np.asarray(data)
            t = rows[:, 0]
            day, phase = divmod(t, clock.period)
            target = grids[w][i].reshape(days, -1, 5)
            target[day, phase // w] = rows[:, 1:6]
            # A missing final window still leaves the earlier last trade valid.
            actual = np.full(days, np.nan)
            if len(day):
                last = np.r_[np.diff(day) != 0, True]
                actual[day[last]] = rows[last, 4]
            if not np.array_equal(actual, daily[i], equal_nan=True) or (
                np.nansum(target[:, :, 4]) != stock["volume"]
            ):
                raise ValueError(f"{src.root} {symbol} {w} tick 日收盘或成交量不符")
    return grids, daily


def collect(root, report):
    seeds, r, ticks = report["seeds"], report["round"], report["ticks"]
    baseline = report.get("baseline", r - 1)
    if not 0 <= baseline < r:
        raise ValueError("对照轮次超出范围")
    if not seeds or len(set(seeds)) != len(seeds) or r < 1:
        raise ValueError("需要不同种子及前后两轮对照")
    records, first = [], []
    clock = None
    with duckdb.connect(config={"threads": 2}) as con:
        for seed in seeds:
            for stage in (baseline, r):
                key = f"{seed}-r{stage}"
                src = Source.read(root / key)
                d = src.summary
                stocks = report["games"][key]["stocks"]
                if (
                    (d["seed"], d["contest_round"], d["ticks"]) != (seed, stage, ticks)
                    or d["contest_metrics"]["stocks"] != stocks
                    or src.symbols != [f"S{i}" for i in range(1, 6)]
                    or src.symbols != [s["stock"] for s in stocks]
                ):
                    raise ValueError(f"{key} 与报告不符")
                clock = clock or src.clock
                if src.clock != clock or not clock.period or ticks % clock.period:
                    raise ValueError(f"{key} 需统一日历和完整交易日")
                days = ticks // clock.period
                grids, daily = read_bars(con, src, days, stocks)
                for width, grid in grids.items():
                    records.append(
                        dict(seed=seed, round=stage, width=width, **shape(grid, daily))
                    )
                if seed == seeds[0]:
                    first.append(grids[360])
    for stage in (baseline, r):
        for width in WIDTHS:
            rows = [x for x in records if x["round"] == stage and x["width"] == width]
            stats = {k: mean(x[k] for x in rows) for k in list(rows[0])[3:]}
            records.append(dict(seed="mean", round=stage, width=width, **stats))
    return records, np.array(first), days


def plot(path, bars, days, seed, r, baseline=None, *, panel_titles=None):
    """Price and volume scales are shared within each before/after pair."""
    for name in ("msyh", "msyhbd"):
        font = Path("C:/Windows/Fonts", name + ".ttc")
        if font.exists():
            fontManager.addfont(font)
    families = {f.name for f in fontManager.ttflist}
    candidates = ("Microsoft YaHei", "Noto Sans CJK SC", "PingFang SC", "SimHei")
    family = next((s for s in candidates if s in families), None)
    if not family:
        raise ValueError("请安装微软雅黑或 Noto Sans CJK SC 等中文字体")
    fig = Figure(figsize=(16, 14.5), dpi=130)
    FigureCanvasAgg(fig)
    ink, muted, grid = "#142d47", "#526981", "#e2e9ef"
    up, down, even = "#ce3549", "#008268", "#77879a"

    def label(x, y, text, size=11, color=muted, **kwargs):
        fig.text(x, y, text, family=family, fontsize=size, color=color, **kwargs)

    label(.038, .954, f"第 {r} 轮    五股成交走势", 24, ink, weight="bold")
    slots = bars.shape[2] // days
    label(.039, .929, f"种子 {seed}     ·     {days} 个交易日     ·     每日 {slots} 根 360 tick K 线", 12)
    for x, name, color in ((.75, "收涨", up), (.825, "收跌", down), (.90, "平盘", even)):
        label(x, .948, f"■  {name}", 12, color)
    ticks = np.unique(np.r_[1, np.arange(5, days + 1, 5), days])
    for col, left in enumerate((.083, .554)):
        previous = r - 1 if baseline is None else baseline
        label_new = f"A{r}" if previous == r - 1 else f"A{previous+1}–A{r}"
        title = f"加入 {label_new} 后    第 {r} 轮" if col else f"对照    第 {previous} 轮"
        if panel_titles is not None:
            title = panel_titles[col]
        label(left, .889, title, 15, ink, weight="bold")
        for i in range(5):
            top = .873 - i * .164
            if not col:
                label(.021, top - .021, f"S{i+1}", 14, ink, weight="bold")
            price = fig.add_axes([left, top - .112, .397, .112])
            volume = fig.add_axes([left, top - .143, .397, .027])
            for ax in (price, volume):
                ax.spines[:].set_visible(False)
                ax.set_axisbelow(True)
                ax.tick_params(length=0, labelsize=10, colors=muted, pad=4)
                ax.set_xlim(-.75, days * slots - .25)
                labels = ticks if ax is volume and i == 4 else [""] * len(ticks)
                ax.set_xticks((ticks - .5) * slots - .5, labels)
                ax.grid(axis="x", color=grid, linewidth=.7)
            pair = bars[:, i]
            lo, hi = np.nanmin(pair[:, :, 2]) / 100, np.nanmax(pair[:, :, 1]) / 100
            pad = max(.05, .06 * (hi - lo))
            price.set_ylim(max(0, lo - pad), hi + pad)
            price.yaxis.set_major_locator(MaxNLocator(nbins=4, min_n_ticks=3))
            price.grid(axis="y", color=grid, linewidth=.8)
            x = np.flatnonzero(np.isfinite(pair[col, :, 3]))
            o, h, l, c, v = pair[col, x].T
            colors = np.where(c > o, up, np.where(c < o, down, even))
            price.vlines(x, l / 100, h / 100, color=colors, lw=1)
            bottom = np.minimum(c, o) / 100
            price.bar(x, abs(c - o) / 100, bottom=bottom, width=.70, color=colors)
            price.hlines(c / 100, x - .35, x + .35, color=colors, lw=.85)
            price.text(
                1.012, c[-1] / 100, f"{c[-1]/100:.2f}", va="center",
                transform=price.get_yaxis_transform(), color=ink, weight="bold", fontsize=10,
            )
            peak = np.nanmax(pair[:, :, 4]) / 10000
            volume.set_ylim(0, peak * 1.08)
            volume.set_yticks([peak], [f"{peak:.1f}"])
            volume.bar(x, v / 10000, width=.74, color=colors, alpha=.7)
    label(.039, .019, "同一股票的左右两图分别共用价格（元）和成交量（万股）刻度。右侧为末笔成交价，空缺表示该时段无成交。")
    label(.952, .019, "交易日", ha="right")
    fig.savefig(path)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="已完成的成对 market 实验目录")
    root = parser.parse_args(argv).root
    report = json.loads((root / "report.json").read_bytes())
    rows, first, days = collect(root, report)
    plot(root / "comparison.png", first, days, report["seeds"][0], report["round"], report.get("baseline"))
    with (root / "shape.csv").open("w", newline="", encoding="utf8") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(rows[0])
        for row in rows:
            writer.writerow(f"{x:.10g}" if isinstance(x, float) else x for x in row.values())


if __name__ == "__main__":
    main()
