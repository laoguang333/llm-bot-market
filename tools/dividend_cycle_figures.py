"""Offline charts for the five-stock experiments, with no external quotes."""

from __future__ import annotations

import argparse
import base64
import gzip
import json
from pathlib import Path

import matplotlib as mpl
import numpy as np

mpl.use("Agg")
import matplotlib.pyplot as plt
from dividend_cycle_publish import rows
from dividend_five_check import read, require
from dividend_five_publish import plot_font
from matplotlib.ticker import FuncFormatter, MaxNLocator

INK, FADE, LINE = "#183745", "#566d76", "#dce6e8"
TEAL, BLUE, GOLD, VIOLET, RED = "#06756e", "#4562b2", "#bd7922", "#8d56a2", "#bb493c"
FINISH = "#e5f3eb"


def setup():
    plot_font()
    mpl.rcParams.update(
        {
            "text.color": INK,
            "axes.labelcolor": FADE,
            "xtick.color": FADE,
            "ytick.color": FADE,
            "font.size": 10,
            "axes.edgecolor": LINE,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.spines.left": False,
            "axes.grid": False,
            "axes.axisbelow": True,
            "grid.color": LINE,
            "grid.linewidth": 0.6,
            "axes.titleweight": "bold",
            "xtick.major.size": 0,
            "ytick.major.size": 0,
            "ytick.major.pad": 8,
            "legend.frameon": False,
            "legend.fontsize": 9.5,
            "figure.facecolor": "white",
        }
    )


def heading(fig, title, summary):
    fig.text(0.061, 0.935, title, fontsize=21, weight="bold")
    fig.text(0.061, 0.893, summary, fontsize=11, color=FADE)


def caption(fig, text):
    fig.text(0.061, 0.024, text, color=FADE, fontsize=9)


def label(ax, title, color=INK):
    ax.set_title(title, pad=9, loc="left", fontsize=11.2, color=color)
    ax.grid(axis="y")


def finish(fig, dst):
    fig.savefig(dst, dpi=144)
    plt.close(fig)


def unpack(code):
    return np.asarray(json.loads(gzip.decompress(base64.b64decode(code))), dtype=float)


def short_num(x, _):
    if abs(x) >= 10000:
        return f"{x / 10000:g}万"
    return f"{x:g}"


def chart_pair(main, other, dst):
    m, b = main["view"], other["view"]
    j = main["ident"]
    a, c = unpack(m["candles"]), unpack(b["candles"])
    require(np.array_equal(a[:, 0], c[:, 0]), "misaligned candles")
    x = a[:, 0] + 1
    t = j["ticks"]
    h = main["table"]["markets"][0]
    ref = other["table"]["markets"][0]
    fig, axes = plt.subplots(
        4,
        1,
        figsize=(13, 9.6),
        sharex=True,
        gridspec_kw={"height_ratios": [2.8, 1.1, 1.1, 1.0]},
    )
    fig.subplots_adjust(left=0.076, right=0.967, bottom=0.085, top=0.819, hspace=0.56)
    heading(
        fig,
        "S5 分红中心升至十倍，股价由订单撮合形成",
        f"种子 {j['seed']}　/　{t:,} tick　/　同一开局　　最后 5% 成交均价　十倍 {h['focus_tail']:.2f} 元　　一倍 {ref['focus_tail']:.2f} 元　　两者之比 {h['focus_tail'] / ref['focus_tail']:.2f} 倍",
    )
    for ax in axes:
        ax.axvspan(0.95 * t, t, color=FINISH, zorder=-1)
        for cutoff in [0.1, 0.9]:
            ax.axvline(t * cutoff, color="#879da0", lw=0.8, ls=(0, (4, 3)))
        ax.set_xlim(0, t)
        ax.yaxis.set_major_locator(MaxNLocator(5 if ax == axes[0] else 3))
        ax.set_xticks(np.linspace(0, t, 11))
        ax.xaxis.set_major_formatter(FuncFormatter(short_num))

    def actual(z):
        return np.where(z > 0, z / 100, np.nan)

    def price(rows, color, name):
        # Display the full range of real trades in each 250-tick band.
        n = 250 // m["width"]
        if len(x) % n == 0:
            l = np.nanmin(actual(rows[:, 3]).reshape(-1, n), axis=1)
            u = np.nanmax(actual(rows[:, 4]).reshape(-1, n), axis=1)
            axes[0].fill_between(
                x[n - 1 :: n], l, u, color=color, alpha=0.17, linewidth=0
            )
        axes[0].plot(x, actual(rows[:, 2]), lw=0.72, color=color, label=name)

    price(c, BLUE, "1 倍组 S5")
    price(a, TEAL, "10 倍组 S5")
    axes[0].plot(x, actual(a[:, 11]), lw=0.93, color=GOLD, label="10 倍组其他四股均价")
    label(axes[0], "成交价　元")
    axes[0].legend(loc="lower right", bbox_to_anchor=(1, 1.0), ncol=3, borderaxespad=0)
    label(axes[1], "分红中心　千分之一分 / 股 / 期")
    axes[1].plot(x, c[:, 7], color=BLUE, lw=1.45)
    axes[1].plot(x, a[:, 7], color=TEAL, lw=1.4)
    axes[1].axhline(0, color=FADE, lw=0.6)
    axes[1].set_yticks([0, 100, 200, 250])
    label(axes[2], "相对历史最高收盘价的回撤　%")
    label(axes[3], "纯交易普通户持有的 S5　占总股本 %")
    for raw, color in [(c, BLUE), (a, TEAL)]:
        closes = raw[:, 2].copy()
        peak = np.maximum.accumulate(np.maximum(m["begin"], closes))
        dd = np.where(closes > 0, 100 * (closes / peak - 1), np.nan)
        axes[2].plot(x, dd, lw=0.78, color=color)
        axes[3].plot(x, 100 * raw[:, 9] / m["supply"], lw=1.1, color=color)
    caption(
        fig,
        "横轴为已完成的个人 tick 数。折线采用每 5 tick 最后成交，价格带覆盖 250 tick 内成交高低。两条虚线标出抬升开始和结束，浅绿色标出中心固定的最后 5%。",
    )
    finish(fig, dst)


def shock(folder, dst):
    points = list(rows(folder / "points.csv"))
    fig, axes = plt.subplots(
        3, 1, figsize=(12.8, 8.6), gridspec_kw={"height_ratios": [2.2, 1.0, 1.2]}
    )
    fig.subplots_adjust(left=0.083, right=0.965, bottom=0.104, top=0.819, hspace=0.63)
    heading(
        fig,
        "S5 急跌与反弹　同一开局的订单对照",
        "种子 556204　/　两类报价户都调整　/　限制时段以外按各自新形成的行情继续交易",
    )
    for ax in axes[:2]:
        ax.axvspan(5345, 5374, color="#f9e8e2", zorder=-1)
        ax.axvspan(5375, 5424, color=FINISH, zorder=-1)
        ax.set_xlim(5250, 5510)
        ax.set_xticks([5250, 5290, 5345, 5375, 5425, 5470, 5510])
        ax.xaxis.set_major_formatter(FuncFormatter(lambda x, _: str(round(x))))
    cases = [
        ("replay", "原始", INK),
        ("keep", "缓撤买单", BLUE),
        ("join", "不压卖价", GOLD),
        ("risk-sells", "防御状态暂停卖出", TEAL),
        ("post", "普通卖单不打买一", VIOLET),
    ]
    for key, name, color in reversed(cases):
        active = [p for p in points if p["arm"] == key]
        axes[0].plot(
            [p["tick"] for p in active],
            [p["last"] / 100 for p in active],
            color=color,
            lw=2 if key == "replay" else 1.35,
            label=name,
        )
    label(axes[0], "每 tick 末最新成交　元")
    axes[0].legend(
        loc="lower right",
        bbox_to_anchor=(1, 1.01),
        ncol=5,
        borderaxespad=0,
        columnspacing=1,
    )
    raw = [p for p in points if p["arm"] == "replay"]
    x = [p["tick"] for p in raw]
    label(axes[1], "原始盘口　距离各侧最优价五分以内的股数")
    for col, name, color in [("bid_5c", "买盘", TEAL), ("ask_5c", "卖盘", RED)]:
        axes[1].plot(x, [p[col] for p in raw], color=color, lw=1.2, label=name)
    axes[1].legend(loc="lower right", bbox_to_anchor=(1, 1), ncol=2, borderaxespad=0)
    labels = {
        "carry": "收息",
        "rotation": "轮动",
        "discount": "折价",
        "shield": "防守",
        "trend": "趋势",
        "fade": "逆势",
        "spread": "单边价差",
        "flow": "订单流",
        "maker": "双边做市",
    }
    flows = [
        r
        for r in rows(folder / "flows.csv")
        if r["arm"] == "replay" and r["group"] in labels
    ]
    xs = np.arange(len(labels))
    for k, (stage, stage_name, color) in enumerate(
        [("fall", "急跌", GOLD), ("recovery", "反弹", TEAL)]
    ):
        y = [
            next(r["net"] for r in flows if r["stage"] == stage and r["group"] == group)
            for group in labels
        ]
        axes[2].bar(xs + (k - 0.5) * 0.36, y, width=0.35, color=color, label=stage_name)
    axes[2].axhline(0, lw=0.7, color=FADE)
    axes[2].set_xticks(xs, labels.values())
    label(axes[2], "原始路径中各类普通户的净买入　股")
    axes[2].legend(loc="lower right", bbox_to_anchor=(1, 1), ncol=2, borderaxespad=0)
    caption(
        fig,
        "橙色区域为急跌期 5,345–5,374，绿色区域为反弹期 5,375–5,424。限制只作用于 S5。防守户是一类策略，防御状态覆盖触发回撤风控的多类账户。",
    )
    finish(fig, dst)


def comparison(pairs, dst):
    pairs = sorted(
        (p for p in pairs if p["policy"] == "baseline"),
        key=lambda r: (r["ticks"], r["seed"]),
    )
    require(pairs, "no paired markets")
    names = [f"{p['ticks'] // 10000}万  ·  {p['seed']}" for p in pairs]
    fig, axes = plt.subplots(
        1, 3, figsize=(13.3, max(5.7, min(10.2, 3.1 + len(names) * 0.47))), sharey=True
    )
    fig.subplots_adjust(left=0.159, right=0.961, bottom=0.16, top=0.771, wspace=0.18)
    heading(
        fig,
        "分红相同倍数下，各组股价走了多远",
        f"{len(names)} 组独立开局　/　每行同一种子　/　末段取最后 5% 的成交量加权均价　/　原机制",
    )
    for k, (before, after, title, unit) in enumerate(
        [
            ("base_tail", "growth_tail", "S5 末段成交均价", "元"),
            ("other_ratio", "tail_ratio", "十倍组 ÷ 一倍组", "倍"),
            ("base_dd_pct", "growth_dd_pct", "最大收盘回撤", "%"),
        ]
    ):
        ax = axes[k]
        x1 = np.array([r[before] for r in pairs])
        x2 = np.array([r[after] for r in pairs])
        y = np.arange(len(pairs))[::-1]
        ax.set_yticks(y, names)
        ax.hlines(y, np.minimum(x1, x2), np.maximum(x1, x2), lw=2, color=LINE)
        ax.scatter(
            x1,
            y,
            color=GOLD if k == 1 else BLUE,
            s=35,
            zorder=3,
            label="其他四股" if k == 1 else "一倍组",
        )
        ax.scatter(
            x2, y, color=TEAL, s=38, zorder=4, label="S5" if k == 1 else "十倍组"
        )
        pad = 0.015 * max(x1.max(), x2.max())
        for a, b in zip(x2, y):
            ax.text(
                a + pad,
                b + 0.07,
                f"{a:.2f}" if k == 1 else f"{a:.1f}",
                fontsize=8.3,
                color=TEAL,
                va="bottom",
            )
        ax.set_xlim(0, max(x1.max(), x2.max()) * 1.21)
        ax.set_ylim(-0.73, len(pairs) - 0.28)
        ax.set_title(title + "　" + unit, fontsize=11, pad=27, weight="bold")
        ax.grid(axis="x")
        ax.legend(
            loc="lower center",
            bbox_to_anchor=(0.5, 0.994),
            ncol=2,
            fontsize=9,
            borderaxespad=0,
        )
        ax.xaxis.set_major_locator(MaxNLocator(5))
    caption(
        fig,
        "中图的其他四股取各自末段均价的算术平均，再比较两个分红组。右图按每 5 tick 收盘价计算。标签标出绿色点的数值。",
    )
    finish(fig, dst)


def volatility_curve(records, dst):
    """Compare horizons on one horizontal scale, retaining single-seed ratios."""
    spans = sorted({r["ticks"] for r in records if r["width"] == 500})
    if not spans:
        return
    fig, axes = plt.subplots(
        3, len(spans), figsize=(13.3, 9.1), squeeze=False, sharex=True, sharey="row"
    )
    fig.subplots_adjust(
        left=0.077, right=0.966, top=0.797, bottom=0.106, wspace=0.145, hspace=0.405
    )
    heading(
        fig,
        "同一段涨势，换个时间尺度看波动",
        "S5 分红抬升阶段　/　以每个可用的 5 tick 收盘为起点　/　各开局等权　/　横轴为对数刻度",
    )
    for col, n in enumerate(spans):
        part = [s for s in records if s["ticks"] == n and s["vol_ratio"] is not None]
        if not part:
            continue
        seeds = sorted({s["seed"] for s in part})
        widths = sorted({s["width"] for s in part})
        panel = {(s["seed"], s["width"]): s for s in part}

        def values(name, panel=panel, widths=widths, seeds=seeds):
            return np.array(
                [
                    [panel.get((seed, w), {}).get(name) for w in widths]
                    for seed in seeds
                ],
                dtype=float,
            )

        ax, middle, bottom = axes[:, col]
        for chart in axes[:, col]:
            chart.set_xscale("log")
            chart.set_xticks(
                [5, 10, 30, 50, 100, 200, 500, 1000, 2000, 4000],
                ["5", "10", "30", "50", "100", "200", "500", "1千", "2千", "4千"],
            )
            chart.minorticks_off()
            chart.margins(x=0.025)
            chart.tick_params(axis="both", labelsize=9)
        label(
            ax, f"{n / 10000:g} 万 tick  ·  {len(seeds)} 个开局  /  对数收益标准差（%）"
        )
        label(middle, "同开局的波动率之比  ·  高于 1 表示十倍组波动更大")
        label(bottom, "相邻两段收益的相关系数  ·  负值表示倾向反向")
        ax.set_ylim(
            0,
            max(r[k] for r in records for k in ("base_vol_pct", "growth_vol_pct"))
            * 1.08,
        )
        correlations = [
            r[k]
            for r in records
            for k in ("base_adjacent_corr", "growth_adjacent_corr")
            if r[k] is not None
        ]
        bottom.set_ylim(
            min([-0.56, *correlations]) - 0.08, max([0.36, *correlations]) + 0.08
        )
        bottom.axhline(0, color=FADE, lw=0.85)
        bottom.set_xlabel("观察周期（tick）", labelpad=6)
        for side, name, color in [("base", "一倍组", BLUE), ("growth", "十倍组", TEAL)]:
            for chart, key in [(ax, "vol_pct"), (bottom, "adjacent_corr")]:
                y = values(side + "_" + key)
                present = np.any(np.isfinite(y), axis=0)
                series = np.full(len(widths), np.nan)
                series[present] = np.nanmean(y[:, present], axis=0)
                chart.plot(
                    widths, series, lw=2, marker="o", ms=3.4, color=color, label=name
                )
        ax.legend(loc="upper left", ncol=2, handlelength=1.3)
        middle.axhline(1, color=FADE, lw=0.85, ls="--")
        ratios = values("vol_ratio")
        for line in ratios:
            middle.plot(widths, line, lw=1.15, color="#bccad0")
        average = np.nanmean(ratios, axis=0)
        middle.plot(widths, average, lw=2, color=VIOLET)
        middle.scatter(
            widths, average, s=21, zorder=5, c=[RED if v > 1 else TEAL for v in average]
        )
        for w in [50, 500]:
            if w in widths:
                v = average[widths.index(w)]
                middle.annotate(
                    f"{v:.2f} 倍",
                    xy=(w, v),
                    xytext=(2, 10),
                    textcoords="offset points",
                    ha="center",
                    color=VIOLET,
                    fontsize=9,
                )
        middle.margins(y=0.23)
    caption(
        fig,
        "中图细线代表各个开局，粗线为比值的平均。相邻两段共享一个端点，统计覆盖所有起点。不同起点和观察周期共用行情，不能重复计作独立开局。",
    )
    finish(fig, dst)


def role_changes(lottery, merit, role):
    """Separate two actual market paths from a same-ticket hiring calculation."""

    def by_role(market, table):
        return next(r for r in market["table"][table] if r["role"] == role)

    a, b = (by_role(m, "operators") for m in (lottery, merit))
    h = by_role(merit, "hiring")
    require(a["open_n"] == b["open_n"] == h["initial"], "role opening counts")
    require(b["entry"] == h["hires"] and b["close_n"] <= h["closing"], "role handover")
    return (
        a["close_n"] - a["open_n"],
        b["close_n"] - b["open_n"],
        h["hires"] - h["lottery_same_tickets"],
        b["trading_net_per_1k"],
    )


def succession(trials, ticks, seeds, dst):
    shared = [
        s
        for s in seeds
        if all(
            (ticks, s, p, m) in trials for p in ("lottery", "merit") for m in (1, 10)
        )
    ]
    if not shared:
        return
    names = {
        "carry": "收息",
        "rotation": "轮动",
        "discount": "折价",
        "shield": "防守",
        "trend": "趋势",
        "fade": "逆势",
        "spread": "单边价差",
        "flow": "订单流",
        "maker": "双边做市",
    }
    paired = [
        (trials[ticks, s, "lottery", m], trials[ticks, s, "merit", m])
        for m in (1, 10)
        for s in shared
    ]
    # No estimate of a role's P&L is available if it never had a mandate.
    for a, b in paired:
        if any(
            not {r["role"] for r in market["table"]["operators"]}.issuperset(names)
            for market in (a, b)
        ):
            return
    values = np.asarray(
        [[role_changes(a, b, r) for r in names] for a, b in paired], dtype=float
    )
    if not np.isfinite(values).all():
        return
    values = values.reshape(2, len(shared), len(names), 4)
    fig, axes = plt.subplots(2, 3, figsize=(13.3, 9.6), sharex="col", sharey=True)
    fig.subplots_adjust(
        left=0.106, right=0.963, top=0.818, bottom=0.115, wspace=0.17, hspace=0.36
    )
    heading(
        fig,
        "哪些策略扩张了，任内交易结果如何",
        f"{ticks:,} tick　/　{len(shared)} 个配对开局等权　/　横线为各开局范围，圆点为均值　/　分红户与纯交易户分池补位",
    )
    y = np.arange(len(names))
    for row, tag in enumerate(("一倍", "十倍")):
        for col, title in enumerate(
            (
                "期末比开局多出的人数",
                "同样的空缺和抽签下多聘的人次",
                "任内净交易　元 / 人 / 千 tick",
            )
        ):
            ax = axes[row, col]
            ax.set_title(
                f"{tag}　{title}" if col == 0 else title,
                loc="left",
                fontsize=11,
                pad=10,
            )
            ax.grid(axis="x")
            ax.axvline(0, color=FADE, lw=0.9)
            ax.axhline(3.5, color=LINE, lw=1.2)
            ax.set_yticks(y, list(names.values()))
            ax.set_ylim(len(y) - 0.48, -0.48)
            if col == 0:
                for i, (color, name) in enumerate(
                    ((GOLD, "随机补位"), (TEAL, "择优补位"))
                ):
                    xs = values[row, :, :, i]
                    pos = y + (i - 0.5) * 0.32
                    ax.hlines(
                        pos,
                        xs.min(axis=0),
                        xs.max(axis=0),
                        color=color,
                        lw=1.75,
                        alpha=0.56,
                    )
                    ax.scatter(
                        xs.mean(axis=0), pos, s=29, color=color, label=name, zorder=4
                    )
            else:
                xs = values[row, :, :, col + 1]
                color = VIOLET if col == 1 else BLUE
                ax.hlines(
                    y, xs.min(axis=0), xs.max(axis=0), color=color, lw=2.6, alpha=0.55
                )
                ax.scatter(xs.mean(axis=0), y, s=38, color=color, zorder=4)
            ax.xaxis.set_major_locator(MaxNLocator(5))
            ax.margins(x=0.09)
            ax.tick_params(axis="x", labelbottom=True)
    axes[1, 0].legend(loc="upper left", bbox_to_anchor=(-0.04, -0.092), ncol=2)
    caption(
        fig,
        "左列分别重跑两种市场。中列只在择优局中按开局比例重抽。右列按择优局在任时间折算每人每千 tick 的净交易结果，包含库存重估与净费用，不含分红。",
    )
    finish(fig, dst)


def finances(records, dst):
    # All eligible runs are equally weighted by seed. Require the same seeds
    # in all arms, distinguishing the opening mandate from actual strategies.
    fig, axes = plt.subplots(2, 2, figsize=(13, 8.9))
    fig.subplots_adjust(
        left=0.081, right=0.956, bottom=0.123, top=0.814, hspace=0.56, wspace=0.24
    )
    seeds = sorted({r["ident"]["seed"] for r in records})
    ticks = records[0]["ident"]["ticks"]
    heading(
        fig,
        "策略更替、交易费用与新增本金",
        f"{ticks:,} tick　/　{len(seeds)} 个相同种子配对　/　每个种子等权　/　上排看在岗人数，下排看开局账户与全市场现金",
    )
    for ax, (name, tag) in zip(
        axes[0], [("lottery", "随机补位"), ("merit", "择优补位")], strict=True
    ):
        trials = [
            r
            for r in records
            if r["ident"]["policy"] == name and r["ident"]["multiple"] == 10
        ]
        trace = np.stack([unpack(r["view"]["balances"]) for r in trials]).mean(axis=0)
        x = trace[:, 0] + 1
        for k, role, color in [
            (5, "趋势", TEAL),
            (6, "逆势", BLUE),
            (7, "价差", GOLD),
            (8, "订单流", VIOLET),
            (9, "做市", RED),
        ]:
            ax.plot(x, trace[:, k], label=role, color=color, lw=1.85)
        ax.set_xlim(0, ticks)
        ax.set_ylim(bottom=0)
        ax.xaxis.set_major_formatter(FuncFormatter(short_num))
        ax.xaxis.set_major_locator(MaxNLocator(6))
        label(ax, tag + "　纯交易户在岗人数 · 十倍组")
    for ax in axes[0]:
        ax.set_ylim(0, max(q.get_ylim()[1] for q in axes[0]))
    axes[0, 0].legend(loc="upper center", bbox_to_anchor=(1.12, -0.144), ncol=5)

    def average(policy, m, key, group=None):
        def val(r):
            return (
                next(a for a in r["table"]["mandates"] if a["group"] == group)[key]
                if group
                else r["table"]["markets"][0][key]
            )

        return sum(
            val(r)
            for r in records
            if r["ident"]["policy"] == policy and r["ident"]["multiple"] == m
        ) / len(seeds)

    ax = axes[1, 0]
    index = np.arange(4)
    configs = [("baseline", 1), ("rebate", 1), ("baseline", 10), ("rebate", 10)]
    for k, (metric, text, color) in enumerate(
        [
            ("trading_gross", "毛利", TEAL),
            ("net_cost", "净费用", GOLD),
            ("excess", "原仓超额", BLUE),
        ]
    ):
        vals = [average(arm, m, metric, "maker") for arm, m in configs]
        ax.bar(index + (k - 1) * 0.24, vals, label=text, width=0.23, color=color)
    label(ax, "开局做市账户　元 / 户")
    ax.set_xticks(index, ["一倍", "一倍返费", "十倍", "十倍返费"])
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.132), ncol=3)
    ax.axhline(0, lw=0.9, color=FADE)
    ax = axes[1, 1]
    policies = [
        ("baseline", "原机制"),
        ("funded", "带资"),
        ("harvest", "提取"),
        ("combined", "择优等三项"),
    ]
    for k, (name, tag, color) in enumerate(
        [
            ("dividends", "分红", TEAL),
            ("net_cash_from_outside", "净注资", VIOLET),
            ("fees", "总费用", GOLD),
        ]
    ):
        ax.bar(
            index + (k - 1) * 0.24,
            [average(p, 10, name) / 1e8 for p, _ in policies],
            label=tag,
            width=0.23,
            color=color,
        )
    ax.set_xticks(index, [n for _, n in policies])
    ax.axhline(0, lw=0.9, color=FADE)
    label(ax, "十倍组累计收付　亿元")
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.132), ncol=3)
    caption(
        fig,
        "返费为累计手续费返还 50%。净注资为补位带来的资金减已取走的分红。择优等三项是择优补位、新人带资和分红提取。",
    )
    finish(fig, dst)


def entry_traces(control, funded):
    """Same progress interval in each arm. Replace final snapshots with settlement."""
    ca, cb = control["markets"][0], funded["markets"][0]
    require(ca["opening_cash"] == cb["opening_cash"], "unequal capital at opening")
    result = []
    for a, b, wa, wb in zip(
        control["timeline"],
        funded["timeline"],
        control["windows"],
        funded["windows"],
        strict=True,
    ):
        require(
            a["end"] == b["end"] == wa["end"] == wb["end"]
            and a["sample_tick"] == b["sample_tick"],
            "unequal funding snapshots",
        )
        if a["fraction_pct"] == 100:
            cash = cb["closing_cash"] - ca["closing_cash"]
            deposits = cb["subscriptions"] - ca["subscriptions"]
            payments = cb["dividends"] - ca["dividends"]
            costs = cb["fees"] - ca["fees"]
        elif a["sample_tick"] is None:
            cash = deposits = payments = costs = np.nan
        else:
            cash = b["cash"] - a["cash"]
            deposits = b["deposited"] - a["deposited"]
            payments = (
                b["paid_base"] + b["paid_combo"] - a["paid_base"] - a["paid_combo"]
            )
            costs = b["fees"] - a["fees"]
        result.append(
            [
                a["fraction_pct"],
                cash / 10000,
                deposits / 10000,
                payments / 10000,
                -costs / 10000,
                np.nan if not (wa["vwap"] and wb["vwap"]) else wb["vwap"] - wa["vwap"],
                np.nan
                if not (wa["others_vwap"] and wb["others_vwap"])
                else wb["others_vwap"] - wa["others_vwap"],
            ]
        )
    return np.array(result)


def entry_comparison(trials, ticks, seeds, dst):
    pairs = [
        s for s in seeds if all((ticks, s, "funded", m) in trials for m in (1, 10))
    ]
    if not pairs:
        return
    fig, axes = plt.subplots(2, 2, figsize=(13, 8.8), sharex=True)
    fig.subplots_adjust(
        left=0.09, right=0.953, top=0.78, bottom=0.128, hspace=0.33, wspace=0.22
    )
    heading(
        fig,
        "新人每次带入 3,000 元，市场里会多出多少钱",
        f"{ticks:,} tick　/　{len(pairs)} 个开局　/　带资组减同开局原组，按种子等权　/　色带为各开局的最小值到最大值",
    )
    for row, m in enumerate((1, 10)):
        traces = np.stack(
            [
                entry_traces(
                    *[trials[ticks, s, k, m]["table"] for k in ("baseline", "funded")]
                )
                for s in pairs
            ]
        )
        x = traces[0, :, 0]
        series = traces.mean(axis=0)
        for col, lines in enumerate(
            (
                [
                    (1, "现金差", TEAL),
                    (2, "新增本金", BLUE),
                    (3, "实付分红差", GOLD),
                    (4, "手续费影响", VIOLET),
                ],
                [(5, "S5", TEAL), (6, "其余四股平均", GOLD)],
            )
        ):
            ax = axes[row, col]
            for i, name, color in lines:
                if i in (1, 5):
                    ax.fill_between(
                        x,
                        traces[:, :, i].min(axis=0),
                        traces[:, :, i].max(axis=0),
                        color=color,
                        alpha=0.14,
                        lw=0,
                    )
                ax.plot(
                    x,
                    series[:, i],
                    color=color,
                    label=name,
                    lw=2.25 if i in (1, 5) else 1.6,
                    zorder=4,
                )
                ax.scatter(x[-1], series[-1, i], color=color, s=17, zorder=5)
            ax.set_xlim(0, 102)
            ax.axhline(0, lw=0.9, color=FADE, zorder=3)
            ax.set_xticks(range(0, 101, 20))
            ax.yaxis.set_major_locator(MaxNLocator(6))
            label(
                ax,
                f"{m} 倍组　"
                + (
                    "累计现金差及各项收支差额 · 万元"
                    if not col
                    else "每段成交均价差 · 元"
                ),
            )
            if row == 0:
                ax.legend(
                    ncol=len(lines),
                    loc="lower left",
                    bbox_to_anchor=(-0.025, 1.115),
                    columnspacing=1.3,
                )
            else:
                ax.set_xlabel("交易进度（%）")
    caption(
        fig,
        "左图按个人时钟采样，可能有在途收付，最后一点用结清后的总账。手续费增加时画在零线以下。右图每段占全局 5%，其余四股分别算成交均价后等权。",
    )
    finish(fig, dst)


def capital_comparison(trials, ticks, seeds, dst):
    policies = [
        ("baseline", "原机制"),
        ("funded", "新人带资"),
        ("rebate", "返费一半"),
        ("harvest", "提取一半"),
        ("recycle", "带资和提取"),
        ("combined", "再加择优"),
        ("payout", "全额提取"),
        ("closed", "全提与全返"),
    ]
    shared = [
        s
        for s in seeds
        if all((ticks, s, k, m) in trials for k, _ in policies for m in (1, 10))
    ]
    if not shared:
        return
    fig, axes = plt.subplots(1, 3, figsize=(13, 7.1), sharey=True)
    fig.subplots_adjust(left=0.145, right=0.963, top=0.797, bottom=0.131, wspace=0.16)
    heading(
        fig,
        "留在市场里的现金怎样改变十倍分红的价格反应",
        f"{ticks:,} tick　/　{len(shared)} 个共同开局　/　大点为种子等权均值，横线为各开局结果的最小值至最大值",
    )
    y = np.arange(len(policies))[::-1]
    axes[0].set_yticks(y, [p[1] for p in policies])
    for ax in axes:
        ax.set_ylim(-0.6, len(y) - 0.4)
        ax.xaxis.set_major_locator(MaxNLocator(5))
        ax.axvline(1, color="#98aab4", lw=1, ls="--", zorder=1)
        for s in y[::2]:
            ax.axhspan(s - 0.46, s + 0.46, color="#f2f6f6", zorder=-1)

    def pair(series):
        base, growth = series
        return [
            growth["cash_multiple"],
            growth["focus_tail"] / base["focus_tail"],
            growth["focus_relative"] / base["focus_relative"],
        ]

    rows = []
    for k, _ in policies:
        rows.append(
            [
                pair([trials[ticks, s, k, m]["table"]["markets"][0] for m in (1, 10)])
                for s in shared
            ]
        )
    values = np.array(rows)
    for i, (ax, title, color) in enumerate(
        zip(
            axes,
            [
                "十倍组现金 / 开局现金（倍）",
                "S5 成交均价比（倍）",
                "相对其他四股的均价比（倍）",
            ],
            [GOLD, TEAL, BLUE],
            strict=True,
        )
    ):
        ax.set_title(title, loc="left", pad=14, color=color, fontsize=12)
        v = values[:, :, i]
        xmax = max(v.max(), 1) * 1.25
        ax.set_xlim(0, xmax)
        for t, vec in zip(y, v, strict=True):
            ax.plot([min(vec), max(vec)], [t, t], lw=2.6, color=color, alpha=0.58)
            ax.scatter(
                vec, np.repeat(t, len(vec)), s=22, color=color, alpha=0.45, zorder=3
            )
            ax.scatter(np.mean(vec), t, s=67, color=color, zorder=4, ec="white", lw=0.8)
            ax.text(
                max(vec) + xmax * 0.045,
                t,
                f"{np.mean(vec):.2f}",
                color=INK,
                va="center",
                fontsize=10,
            )
    caption(
        fig,
        "各价格比先用最后 5% 成交均价计算十倍组 / 一倍组。右图再除以其他四股的均价比。虚线为 1 倍。全提与全返按累计净分红高点提取，并返还全部实际成交费。",
    )
    finish(fig, dst)


def plateau(trials, ticks, seeds, dst):
    """Plot like-for-like windows across calendars, using only common seeds."""
    policies = [
        ("baseline", "常规抬升", TEAL, "-"),
        ("early", "提前抬升", BLUE, "-"),
        ("closed", "常规抬升，全提全返", GOLD, "--"),
        ("earlyclosed", "提前抬升，全提全返", VIOLET, "--"),
    ]
    common = [
        s
        for s in seeds
        if all((ticks, s, k, m) in trials for k, *_ in policies for m in (1, 10))
    ]
    if not common:
        return

    def paired_windows(seed, policy):
        base, high = [trials[ticks, seed, policy, m]["table"] for m in (1, 10)]
        cells = []
        for lo, hi, cash in zip(
            base["windows"], high["windows"], high["timeline"], strict=True
        ):
            require(lo["end"] == hi["end"] == cash["end"], "inconsistent price windows")
            cells.append(
                [
                    hi["end"] + 1,
                    hi["vwap"],
                    hi["relative"],
                    cash["cash"] / 1e8 if cash["cash"] is not None else None,
                    hi["vwap"] / lo["vwap"] if lo["vwap"] and hi["vwap"] else None,
                ]
            )
        return np.array(cells, dtype=float)

    fig, axes = plt.subplots(2, 2, figsize=(12.8, 8.5))
    fig.subplots_adjust(
        left=0.085, right=0.956, top=0.78, bottom=0.105, hspace=0.42, wspace=0.216
    )
    heading(
        fig,
        "分红中心提前固定，之后的价格还会变吗？",
        f"{ticks:,} tick　/　{len(common)} 个共同开局　/　每点覆盖全局 5%，放在该段末尾。先算每个开局的价格比，再按开局平均。",
    )
    for key, tag, color, ls in policies:
        data = np.stack([paired_windows(s, key) for s in common]).mean(axis=0)
        for i, ax in enumerate(axes.ravel(), start=1):
            ax.plot(
                data[:, 0],
                data[:, i],
                label=tag,
                color=color,
                ls=ls,
                lw=1.95,
                marker="o",
                markerfacecolor="white" if ls == "--" else color,
                markersize=3.8,
            )
    for ax, title in zip(
        axes.ravel(),
        [
            "十倍组 S5 成交均价　元",
            "十倍组 S5 均价 / 其他四股均价　倍",
            "十倍组普通户可用和冻结现金合计　亿元",
            "相同机制下，十倍组 S5 均价 / 一倍组 S5 均价　倍",
        ],
        strict=True,
    ):
        label(ax, title)
        ax.set_xlim(0, ticks * 1.015)
        for x, color in ((ticks // 4 * 19 // 20, BLUE), (ticks * 19 // 20, TEAL)):
            ax.axvline(x, c=color, lw=1.1, zorder=0, alpha=0.8, ls=":")
        ax.set_xticks(np.linspace(0, ticks, 6))
        ax.xaxis.set_major_formatter(FuncFormatter(short_num))
        ax.yaxis.set_major_locator(MaxNLocator(6))
        ax.set_ylim(bottom=0)
    fig.legend(
        *axes[0, 0].get_legend_handles_labels(),
        loc="center left",
        bbox_to_anchor=(0.053, 0.849),
        ncol=4,
        columnspacing=2.0,
        fontsize=10.8,
    )
    caption(
        fig,
        "两条竖线标记提前与常规路径进入固定中心的时点。虚线组提取累计净分红高点的 100%，并返还全部手续费。现金取个人时钟快照，可能有在途成交。",
    )
    finish(fig, dst)


def retention_path(record):
    """VWAP over each disjoint 500 tick block and all S5 event trigger times."""
    from dividend_cycle_horizons import period_prices
    from dividend_cycle_prices import FIELDS

    ticks = record["ident"]["ticks"]
    view = record["view"]
    raw = period_prices(view, ticks)

    def subtotal(k):
        return raw[:, FIELDS.index(k)].reshape(-1, 500 // view["width"]).sum(axis=1)

    volume, amount = subtotal("volume"), subtotal("turnover")
    require(np.all((volume > 0) == (amount > 0)), "turnover missing from active block")
    price = np.divide(
        amount, volume * 100, where=volume > 0, out=np.full_like(amount, np.nan)
    )
    focus = record["table"]["markets"][0]["focus"]
    events = [r["tick"] + 1 for r in record["table"]["selloffs"] if r["stock"] == focus]
    return price, events


def fixed_cash_windows(trials, ticks, seeds, dst):
    """Compare the same time windows for income, price and actual holdings."""
    if ticks != 600000:
        return
    runs = [
        trials[ticks, seed, "closed", 10]["table"]["windows"]
        for seed in seeds
        if all((ticks, seed, "closed", m) in trials for m in (1, 10))
    ]
    if not runs:
        return
    x = np.array([r["end"] + 1 for r in runs[0]])
    require(
        all([r["end"] + 1 for r in run] == x.tolist() for run in runs),
        "window alignment",
    )
    if any(r[k] is None for run in runs for r in run for k in ("vwap", "others_vwap")):
        return
    fig, axes = plt.subplots(
        3,
        1,
        figsize=(11.2, 8.9),
        sharex=True,
        gridspec_kw={"height_ratios": [1, 1.32, 1]},
    )
    fig.subplots_adjust(left=0.093, right=0.91, top=0.806, bottom=0.1, hspace=0.48)
    heading(
        fig,
        "分红中心升至十倍时，S5 的成交价与持股变化",
        f"60 万 tick　/　净分红全部提走、成交费全部返还　/　{len(runs)} 个开局等权，浅色带为开局间范围",
    )
    series = [
        (0, "center_mean", "分红中心", TEAL),
        (1, "vwap", "S5", BLUE),
        (1, "others_vwap", "其余四股均值", GOLD),
        (2, "public_pct", "纯交易户占比", VIOLET),
    ]
    for index, k, tag, c in series:
        ax = axes[index]
        a = np.array([[r[k] for r in run] for run in runs], dtype=float)
        y = a.mean(axis=0)
        ax.fill_between(x, a.min(axis=0), a.max(axis=0), color=c, alpha=0.14, lw=0)
        ax.plot(x, y, lw=2.0, color=c, marker="o", ms=4.0, label=tag)
        ax.annotate(
            f"{y[-1]:.2f}" + ("%" if index == 2 else ""),
            (x[-1], y[-1]),
            xytext=(9, 0),
            textcoords="offset points",
            color=c,
            weight="bold",
            va="center",
            annotation_clip=False,
        )
        if k == "vwap":
            peak = int(np.argmax(y))
            if 0 < peak < len(x) - 1:
                ax.annotate(
                    f"{y[peak]:.2f} 元",
                    (x[peak], y[peak]),
                    xytext=(0, 10),
                    textcoords="offset points",
                    ha="center",
                    weight="bold",
                    color=c,
                )
    for ax, text in zip(
        axes,
        (
            "S5 平均分红中心　每股每期，千分之一分",
            "区间成交均价　元",
            "纯交易普通户持有的 S5 占全部 S5 股数　%",
        ),
        strict=True,
    ):
        label(ax, text)
        ax.set_xlim(0, ticks + 5000)
        ax.set_xticks(np.arange(0, ticks + 1, 60000))
        ax.xaxis.set_major_formatter(FuncFormatter(short_num))
        ax.yaxis.set_major_locator(MaxNLocator(5))
        ax.margins(y=0.15)
        ax.axvline(ticks * 0.95, ls="--", color=FADE, lw=0.9)
    axes[0].set_ylim(0, 282)
    axes[1].margins(y=0.225)
    axes[1].legend(loc="lower right", bbox_to_anchor=(1, 1.02), ncol=2, borderaxespad=0)
    caption(
        fig,
        "横轴为完成的 tick 数。每点覆盖此前 3 万 tick，持股取段末。虚线之后中心固定为 250，均价不能反映段内最高与最低成交。",
    )
    finish(fig, dst)


def retention(trials, ticks, seeds, dst):
    modes = [
        ("baseline", "分红留在交易账户"),
        ("closed", "提取全部净分红，返还全部成交费"),
    ]
    use = [
        s
        for s in seeds
        if all((ticks, s, p, m) in trials for p, _ in modes for m in (1, 10))
    ]
    if not use or ticks % 500 or ticks < 5000:
        return
    fig, axes = plt.subplots(2, 2, figsize=(13, 8.5), sharex=True)
    fig.subplots_adjust(
        left=0.076, right=0.95, top=0.78, bottom=0.109, hspace=0.405, wspace=0.18
    )
    heading(
        fig,
        "提取分红和返费之后，S5 的价格与急跌",
        f"{ticks:,} tick　/　相同的 {len(use)} 个开局，各自成对后等权　/　上排价格范围不同，下排共用刻度",
    )
    x = np.arange(500, ticks + 1, 500)
    for col, (key, name) in enumerate(modes):
        top, bottom = axes[:, col]
        for m, color in [(1, BLUE), (10, TEAL)]:
            lines, events = [], []
            for s in use:
                price, ev = retention_path(trials[ticks, s, key, m])
                events.extend(ev)
                lines.append(price)
            time = np.array([0, *sorted(set(events)), ticks])
            top.plot(
                x, np.mean(lines, axis=0), color=color, lw=1.42, label=f"{m} 倍分红"
            )
            vals = np.searchsorted(sorted(events), time, side="right") / len(use)
            bottom.step(time, vals, where="post", lw=1.85, c=color)
        label(top, name + " · 成交均价（元）")
        label(bottom, "每局累计急跌次数")
        bottom.set_xlabel("完成的 tick 数")
        for ax in (top, bottom):
            ax.set_xlim(0, ticks)
            ax.set_ylim(bottom=0)
            ax.set_xticks(np.linspace(0, ticks, 6))
            ax.xaxis.set_major_formatter(FuncFormatter(short_num))
            ax.yaxis.set_major_locator(MaxNLocator(6))
            ax.axvspan(ticks * 0.95, ticks, fc=FINISH, zorder=0)
            if ticks == 600000:
                ax.axvline(240000, color=FADE, ls="--", lw=1)
    for ax in axes[1]:
        ax.set_ylim(0, max(r.get_ylim()[1] for r in axes[1]))
    fig.legend(
        *axes[0, 0].get_legend_handles_labels(),
        loc="center left",
        bbox_to_anchor=(0.05, 0.846),
        ncol=2,
        fontsize=10.8,
    )
    caption(
        fig,
        "每 500 tick 用实际成交额除以成交股数。急跌以 30 tick 内收盘下跌至少 10% 为准，同股事件有冷却期。浅色为固定中心时段。"
        + ("虚线为 24 万 tick。" if ticks == 600000 else ""),
    )
    finish(fig, dst)


def maker_reserves(trials, dst):
    groups = {}
    for (t, seed, policy, multiple), item in sorted(trials.items()):
        if policy != "baseline" or multiple != 10 or (t, seed, policy, 1) not in trials:
            continue
        for m in (1, 10):
            table = trials[t, seed, policy, m]["table"]
            path = [r for r in table.get("desk_balances", []) if r["group"] == "maker"]
            if len(path) == 20 and all(
                r["free_in_focus_shares"] is not None for r in path
            ):
                groups[t, seed, m] = path
    spans = sorted({t for t, seed, m in groups if (t, seed, 11 - m) in groups})
    if not spans:
        return
    use_log = all(
        r["free_in_focus_shares"] > 0 for path in groups.values() for r in path
    )
    ceiling = max(7500, max(r["free"] for path in groups.values() for r in path) * 1.15)
    fig, axes = plt.subplots(
        3, len(spans), sharex=True, sharey="row", squeeze=False, figsize=(13.3, 8.5)
    )
    fig.subplots_adjust(
        left=0.087, right=0.942, top=0.79, bottom=0.107, hspace=0.39, wspace=0.215
    )
    heading(
        fig,
        "做市户的现金能买回多少股票",
        "原机制　/　双边做市账户　/　各组采用相同开局　/　每推进 5% 取一次个人时钟快照",
    )
    x = np.arange(0, 101, 5)
    for col, t in enumerate(spans):
        seeds = sorted(
            s for n, s, m in groups if n == t and m == 10 and (t, s, 1) in groups
        )
        for row, (key, begin, title) in enumerate(
            [
                ("free", 6000, "可用现金（元）"),
                ("mean_focus", 100, "实际持有 S5（股）"),
                (
                    "free_in_focus_shares",
                    500,
                    "可用现金折算 S5（股，对数坐标）"
                    if use_log
                    else "可用现金折算 S5（股）",
                ),
            ]
        ):
            ax = axes[row, col]
            label(
                ax,
                (
                    f"{t / 10000:g} 万 tick · {len(seeds)} 个开局　/　"
                    if row == 0
                    else ""
                )
                + title,
            )
            ax.axvspan(0, 10, color="#f0f4f7")
            ax.axvspan(95, 100, color=FINISH)
            ax.set_xlim(0, 100)
            ax.set_xticks([0, 20, 40, 60, 80, 100])
            plotted = []
            for multiple, name, color in [(1, "一倍组", BLUE), (10, "十倍组", TEAL)]:
                curves = np.array(
                    [[begin] + [r[key] for r in groups[t, s, multiple]] for s in seeds]
                )
                y = curves.mean(axis=0)
                ax.plot(
                    x,
                    y,
                    color=color,
                    label=name,
                    marker="o",
                    ms=2.8,
                    lw=1.9,
                    clip_on=False,
                )
                plotted.append((y[-1], color))
            if row == 0:
                ax.set_ylim(bottom=0, top=ceiling)
                ax.legend(loc="upper right", ncol=2)
            if row == 1:
                ax.axhline(100, lw=0.8, color=FADE, ls="--")
                ax.margins(y=0.12)
            if row == 2:
                if use_log:
                    ax.set_yscale("log")
                    ax.set_yticks(
                        [1, 3, 10, 30, 100, 300, 600],
                        ["1", "3", "10", "30", "100", "300", "600"],
                    )
                    ax.minorticks_off()
                ax.set_xlabel("全局进度（%）", labelpad=6)
            near = (
                abs(
                    ax.transData.transform((0, plotted[0][0]))[1]
                    - ax.transData.transform((0, plotted[1][0]))[1]
                )
                < 16
            )
            for i, (value, color) in enumerate(plotted):
                up = (
                    1
                    if value > plotted[1 - i][0]
                    or (value == plotted[1 - i][0] and i == 0)
                    else -1
                )
                ax.annotate(
                    f"{value:,.0f}" if row == 0 else f"{value:.1f}",
                    (100, value),
                    xytext=(6, up * 6 if near else 0),
                    textcoords="offset points",
                    va="center",
                    color=color,
                    fontsize=9,
                )
    caption(
        fig,
        "折算量为人均可用现金除以当期 S5 收盘价，未计费用和盘口容量。快照可能包含在途成交。人员更换后继续跟踪原账户，股数没有随交接重置。",
    )
    finish(fig, dst)


def generate(cache, book, out):
    setup()
    out.mkdir(parents=True, exist_ok=True)
    items = [read(f) for f in cache.glob("*.json")]
    trials = {
        (
            r["ident"]["ticks"],
            r["ident"]["seed"],
            r["ident"]["policy"],
            r["ident"]["multiple"],
        ): r
        for r in items
    }
    pairs = list(rows(out / "matched.csv"))
    comparison(pairs, out / "paired.png")
    maker_reserves(trials, out / "maker.png")
    if (out / "horizons.csv").is_file():
        volatility_curve(list(rows(out / "horizons.csv")), out / "horizons.png")
    shock(book, out / "shock.png")
    for t in sorted({x[0] for x in trials}):
        seeds = sorted(
            {
                s
                for n, s, p, m in trials
                if t == n and p == "baseline" and m == 10 and (t, s, p, 1) in trials
            }
        )
        succession(trials, t, seeds, out / f"succession-{t}.png")
        entry_comparison(trials, t, seeds, out / f"entry-{t}.png")
        capital_comparison(trials, t, seeds, out / f"capital-{t}.png")
        plateau(trials, t, seeds, out / f"plateau-{t}.png")
        retention(trials, t, seeds, out / f"retention-{t}.png")
        fixed_cash_windows(trials, t, seeds, out / f"cash-path-{t}.png")
        if seeds:
            seed = seeds[0]
            chart_pair(
                trials[t, seed, "baseline", 10],
                trials[t, seed, "baseline", 1],
                out / f"path-{t}.png",
            )
        arms = [
            "baseline",
            "rebate",
            "lottery",
            "merit",
            "funded",
            "harvest",
            "combined",
        ]
        shared = [
            s
            for s in seeds
            if all((t, s, p, m) in trials for p in arms for m in (1, 10))
        ]
        if shared:
            finances(
                [trials[t, s, p, m] for s in shared for p in arms for m in (1, 10)],
                out / f"funds-{t}.png",
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("cache", "book", "out"):
        parser.add_argument("--" + arg, type=Path, required=True)
    args = parser.parse_args()
    generate(args.cache, args.book, args.out)
