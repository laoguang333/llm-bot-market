"""Offline figures for the S2 branch comparisons and the balanced noise panel."""

import argparse
import csv
from pathlib import Path

import matplotlib
import numpy as np

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from dividend_horizon_diagnostics import package, unpack
from dividend_horizon_preview import (
    DIM,
    DOWN,
    GOLD,
    GRID,
    INK,
    UP,
    VIOLET,
    area,
    macd,
    page,
    text,
)
from dividend_s2_replay import BALANCED, CONTROL, PULSE, SEED

BLUE = "#7dceff"
TITLES = {
    "unchanged": "原局",
    "no_trend_bid": "趋势账户不再提交新买单",
    "no_chase": "暂停新一轮追价",
    "no_new_chase": "涨势形成后暂停新一轮追价",
    "ioc": "追价单未成交部分立即撤销",
    "rotate": "触发退出后回到普通策略",
    "no_profit": "停用趋势专用止盈",
    "freeze": "固定各人分红中心，保留支付噪声",
}
PULSE_LABELS = ("个人独立", "30% 同步", "个人独立", "30% 同步")


def rows(folder, table):
    with (folder / (table + ".csv")).open(encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def val(data, key):
    return np.array([float(r[key]) for r in data])


def candle(ax, tape, key, n, scale=1):
    x = val(tape, key)
    o, h, l, c = (val(tape, k) / scale for k in ("open", "high", "low", "close"))
    col = np.where(c >= o, UP, DOWN)
    ax.vlines(x, l, h, color=col, lw=0.85, zorder=3)
    ax.bar(x, abs(o - c), width=n * 0.7, bottom=np.minimum(o, c), color=col, zorder=3)
    tiny = abs(c - o) < 0.025
    ax.hlines(
        c[tiny],
        x[tiny] - 0.34 * n,
        x[tiny] + 0.34 * n,
        color=col[tiny],
        linewidth=0.72,
        zorder=4,
    )
    return x


def detail(out, pack):
    original = unpack(pack, SEED, 2)
    data = [r for r in rows(out, "detail") if 12900 <= int(r["end"]) < 13360]
    by_tick = rows(out, "ticks")
    frames = [
        [r for r in by_tick if r["arm"] == name and 13240 <= int(r["tick"]) < 13280]
        for name in ("unchanged", "rotate")
    ]
    control, slow = frames
    fig = page(
        "S2 为何从缓涨变成急涨急跌？",
        "先是趋势账户增持，接着追价者不断抬高挂买价格。高点后的 9 tick 内，成交价从最高 18.91 元降到收盘 15.23 元。",
        "第 6 局    /    37200006    /    S2",
        "左侧成交按 5 tick 汇总，分红中心取每根末尾。右侧按 1 tick 展开。金色虚线标记实际最高价所在时点。所有时间均为个人 tick。",
    )
    axes = area(
        fig,
        (0.055, 0.103, 0.523, 0.718),
        [
            "5 tick 成交 K 线    /    元",
            "平均分红中心    /    千分之一分，每股每 tick",
            "MACD    /    12，26，9",
            "追价买入（上）与快退卖出（下）    /    股",
        ],
        [0.44, 0.17, 0.16, 0.23],
    )
    a, c, m, v = axes
    x = candle(a, data, "end", 5)
    a.set_ylim(13.55, 19.75)
    a.set_yticks([14, 15, 16, 17, 18, 19])
    a.text(12912, 18.98, "趋势组净买入 6,317 股", color=INK, fontsize=11.2)
    a.text(12912, 18.45, "T 13120 – 13179", color=DIM, fontsize=10)
    a.annotate(
        "18.91",
        xy=(13254, 18.91),
        xytext=(13275, 19.14),
        ha="left",
        color=INK,
        arrowprops={"arrowstyle": "-", "color": INK},
        fontsize=11,
    )
    for ax in axes:
        ax.set_xlim(12900, 13365)
        ax.set_xticks(np.arange(12900, 13361, 60))
        ax.axvspan(13120, 13180, color=VIOLET, alpha=0.095)
        ax.axvspan(13180, 13250, color=GOLD, alpha=0.06)
        ax.axvline(13250, color=GOLD, ls=(0, (3, 3)), lw=1, zorder=4)
    c.axhline(28, color=DIM, ls="--", lw=0.85)
    c.plot(x, val(data, "center"), color=BLUE, lw=1.7)
    c.set_ylim(26.75, 29.25)
    c.set_yticks([27, 28, 29])
    c.text(12906, 28.8, "基础中心 28", fontsize=9.5, color=DIM)
    indicators = macd(np.asarray(original, dtype=float)[:, 1] / 100)[
        12900 // 5 : 13360 // 5
    ]
    m.bar(
        x, indicators[:, 2], width=3.55, color=np.where(indicators[:, 2] >= 0, UP, DOWN)
    )
    m.plot(x, indicators[:, 0], color=INK, lw=1.35)
    m.plot(x, indicators[:, 1], color=GOLD, lw=1.35)
    v.axhline(0, color=DIM, lw=0.6)
    v.bar(x, val(data, "chase_taker"), width=3.55, color=GOLD, label="追价主动买入")
    v.bar(
        x,
        val(data, "chase_passive"),
        bottom=val(data, "chase_taker"),
        width=3.55,
        color=UP,
        label="追价挂单成交",
    )
    v.bar(x, -val(data, "exit"), width=3.55, color=DOWN, label="快退")
    v.legend(frameon=False, ncol=3, fontsize=9.4, loc="upper left", columnspacing=1.2)
    v.set_ylim(-2480, 2360)
    v.set_yticks([-2000, 0, 2000])
    r, l = area(
        fig,
        (0.638, 0.397, 0.337, 0.424),
        ["1 tick 成交 K 线    /    最高点附近", "快速退出成交量    /    股"],
        [0.66, 0.34],
    )
    tx = candle(r, control, "tick", 1, 100)
    r.plot(
        tx, val(slow, "close") / 100, color=GOLD, lw=1.65, label="取消新快退后的收盘价"
    )
    r.set_ylim(14.25, 19.32)
    r.set_yticks([15, 16, 17, 18, 19])
    r.legend(loc="lower left", fontsize=9.5, frameon=False)
    r.scatter([13259, 13259], [15.23, 17.57], s=16, c=[DOWN, GOLD], zorder=5)
    r.annotate(
        "17.57", xy=(13259, 17.57), xytext=(13260, 18.03), color=GOLD, fontsize=10.5
    )
    r.annotate(
        "15.23",
        xy=(13259, 15.23),
        xytext=(13265, 15.98),
        color=DOWN,
        fontsize=10.5,
        arrowprops={"arrowstyle": "-", "color": DOWN},
    )
    l.bar(tx, val(control, "sprint_filled"), color=DOWN, width=0.71)
    l.plot(tx, val(slow, "sprint_filled"), color=GOLD, lw=1.5)
    l.set_ylim(0, 1000)
    for ax in (r, l):
        ax.set_xlim(13239, 13280)
        ax.set_xticks(np.arange(13240, 13281, 5))
        ax.axvline(13250, color=GOLD, ls=(0, (3, 3)), lw=1)
    text(
        fig, 0.638, 0.321, "同样冲到 18.91 元，退出方式改变了下跌速度", 12.4, INK, True
    )
    for i, (name, ordinary, alternative) in enumerate(
        [
            ("T 13250 – 13259", "原局", "回到普通策略"),
            ("快退卖出", "3,852 股", "189 股"),
            ("T 13259 收盘", "15.23 元", "17.57 元"),
            ("T 13299 收盘", "14.69 元", "15.74 元"),
        ]
    ):
        y = 0.265 - i * 0.047
        text(fig, 0.638, y, name, 10.5, DIM)
        text(fig, 0.841, y, ordinary, 10.6, DOWN, True, True)
        text(fig, 0.968, y, alternative, 10.6, GOLD, True, True)
    return fig


def controls(out):
    data = rows(out, "control_candles")
    stats = {r["arm"]: r for r in rows(out, "controls")}
    fig = page(
        "从同一段历史出发，一次只改一项",
        "每格都是 S2 实际成交的 5 tick K 线。灰线为原局收盘价，金色竖线为切换时点。每格右上角是 T 13180 至 13399 的最高成交价。",
        "第 6 局    /    37200006    /    S2",
        "各组在切换之前的十股行情、分组成交和盘口统计一致。图中停止趋势止盈一组的价格轴上限为 27 元，其余为 20 元。",
    )
    labels = [
        "unchanged",
        "freeze",
        "no_trend_bid",
        "no_chase",
        "no_new_chase",
        "ioc",
        "no_profit",
        "rotate",
    ]
    assert set(labels) == set(CONTROL)
    real = [r for r in data if r["arm"] == "unchanged"]
    for i, key in enumerate(labels):
        x = 0.057 + (i % 2) * 0.49
        y = 0.705 - (i // 2) * 0.205
        t = stats[key]
        start = "   ·   T " + t["cut"] if t["cut"] else ""
        text(fig, x, y + 0.153, TITLES[key] + start, 10.8, INK, True)
        text(
            fig,
            x + 0.425,
            y + 0.153,
            f"最高 {float(t['peak']):.2f} 元",
            11,
            GOLD,
            True,
            True,
        )
        a = fig.add_axes((x, y, 0.425, 0.133))
        seq = [r for r in data if r["arm"] == key]
        if key != "unchanged":
            a.plot(
                val(real, "end"),
                val(real, "close"),
                c="#97adc2",
                lw=1.03,
                alpha=0.85,
                zorder=2,
            )
            a.axvline(float(t["cut"]), c=GOLD, ls=(0, (3, 3)), lw=0.95)
        candle(a, seq, "end", 5)
        a.set_xlim(12898, 13460)
        a.set_ylim(12.8, 27 if key == "no_profit" else 20)
        a.set_yticks([14, 18, 22, 26] if key == "no_profit" else [14, 16, 18])
        a.set_xticks(np.arange(12900, 13461, 100))
        a.tick_params(axis="both", labelsize=8.5, length=0, pad=4)
        a.grid(axis="y", color=GRID, lw=0.6)
        a.set_axisbelow(True)
    return fig


def pulse(out):
    data = rows(out, "pulse_candles")
    stats = rows(out, "pulse")
    base = next(float(r["inner_range_pct"]) for r in stats if r["arm"] == "unchanged")
    fig = page(
        "随机分红何时能打破横盘？",
        f"从同一段历史重跑 T 12000 – 12999。每格 50 根 20 tick 成交 K 线，共用价格刻度。百分数为这 50 根成交均价的振幅，原局为 {base:.2f}%。",
        "第 6 局    /    37200006    /    S2",
        "1,440 人的私人中心加或减 20 个单位，各人正负时间相等。同步组中 480 人共用方向，另 960 人独立。每行的 5 次重跑均来自同一局。",
    )
    return panel_rows(
        fig,
        data,
        stats,
        [
            (arm, PULSE_LABELS[i], "每 tick 重抽" if i < 2 else "每 100 tick 重抽")
            for i, arm in enumerate(PULSE)
        ],
    )


def balanced(out):
    data = rows(out, "pulse_candles") + rows(out, "balanced_candles")
    stats = rows(out, "pulse") + rows(out, "balanced")
    fig = page(
        "如果私人分红反向变化，能打破横盘吗？",
        "三种分配方式都每 100 tick 重抽一次。第一行比较平均分红中心，其余三行是 20 tick 成交 K 线。每列用同一份随机数表。",
        "第 6 局    /    37200006    /    S2",
        "第二行的 480 人跟随蓝线的共同方向。第三行为 720 对各自反向。第四行让 480 人同向、480 人反向，剩余 240 对各自反向。百分数为成交均价振幅。",
    )
    text(fig, 0.025, 0.803, "分红中心", 13.8, INK, True)
    text(fig, 0.025, 0.764, "480 人同步", 11, BLUE)
    text(fig, 0.025, 0.727, "原局与两种抵消组", 11, GOLD)
    text(fig, 0.025, 0.693, "千分之一分 / 股 / tick", 9.4, DIM)
    baseline = [r for r in data if r["arm"] == "unchanged"]
    for j in range(5):
        seq = [r for r in data if r["arm"] == "group_slow" and r["rep"] == str(j)]
        x = 0.195 + j * 0.159
        text(fig, x, 0.837, "第 " + str(j + 1) + " 次", 9.3, DIM)
        ax = fig.add_axes((x, 0.683, 0.142, 0.135))
        ax.plot(
            val(seq, "end"),
            val(seq, "center"),
            color=BLUE,
            lw=1.5,
            drawstyle="steps-post",
        )
        ax.plot(val(baseline, "end"), val(baseline, "center"), color=GOLD, lw=1.3)
        ax.set_xlim(12000, 13015)
        ax.set_ylim(18.8, 37.2)
        ax.set_yticks([21, 28, 35])
        ax.tick_params(
            axis="both",
            labelsize=8.6,
            length=0,
            pad=4,
            labelbottom=False,
            labelleft=j == 0,
        )
        ax.grid(axis="y", color=GRID, lw=0.63)
        ax.set_axisbelow(True)
    return panel_rows(
        fig,
        data,
        stats,
        [
            ("group_slow", "30% 同步", "其余人独立"),
            (BALANCED[0], "逐对抵消", "平均中心同原局"),
            (BALANCED[1], "两群反向", "平均中心同原局"),
        ],
    )


def panel_rows(fig, data, stats, panels):
    selected = [r for r in stats if r["arm"] in {p[0] for p in panels}]
    bottom = min(13.2, val(selected, "low").min() - 0.23)
    top = max(19.15, val(selected, "high").max() + 0.25)
    for i, (arm, label, frequency) in enumerate(panels, 4 - len(panels)):
        samples = sorted(
            [r for r in stats if r["arm"] == arm], key=lambda r: int(r["rep"])
        )
        if [int(r["rep"]) for r in samples] != list(range(5)):
            raise ValueError("the panel needs the five complete paired draws")
        y = 0.683 - i * 0.196
        text(fig, 0.025, y + 0.119, label, 13.8, INK, True)
        text(fig, 0.025, y + 0.083, frequency, 11, DIM)
        text(
            fig,
            0.025,
            y + 0.032,
            f"中位 {np.median(val(samples, 'inner_range_pct')):.2f}%",
            13.6,
            GOLD,
            True,
        )
        for j, row in enumerate(samples):
            x = 0.195 + j * 0.159
            seq = [r for r in data if r["arm"] == arm and r["rep"] == row["rep"]]
            if len(seq) != 50:
                raise ValueError("need 50 VWAP values")
            text(fig, x, y + 0.154, "第 " + str(j + 1) + " 次", 9.3, DIM)
            rng = float(row["inner_range_pct"])
            text(
                fig,
                x + 0.142,
                y + 0.154,
                f"{rng:.2f}%",
                11,
                INK if rng < 5 else GOLD,
                True,
                True,
            )
            ax = fig.add_axes((x, y, 0.142, 0.135))
            candle(ax, seq, "end", 20)
            ax.set_xlim(12000, 13015)
            ax.set_yticks(np.arange(2 * np.ceil(bottom / 2), top, 2))
            ax.set_ylim(bottom, top)
            ax.set_xticks([12100, 12500, 12900])
            ax.tick_params(
                axis="both",
                labelsize=8.6,
                length=0,
                pad=4,
                labelbottom=i == 3,
                labelleft=j == 0,
            )
            ax.grid(axis="y", color=GRID, lw=0.63)
            ax.set_axisbelow(True)
    return fig


def limits(out):
    stats = {r["arm"]: r for r in rows(out, "late")}
    data = rows(out, "late_candles")
    fig = page(
        "同一处高点，谁还有余力继续买？",
        "T 13245 – 13249，940 次追价决策中有 641 次已达到本轮加仓上限。以下三组在 T 13250 前有相同历史，金线标出切换位置。",
        "第 6 局    /    37200006    /    S2",
        "价格按每 5 tick 的实际成交绘制，最高价统计至 T 13399。翻倍仅针对每轮追价能加仓的股数，仍受现金、持仓、风险和单笔上限约束。",
    )
    for i, (arm, label, note) in enumerate(
        [
            ("unchanged", "沿用原局", "追价者回撤退出"),
            ("no_profit_at_peak", "取消趋势专用止盈", "保留常规卖出和风险控制"),
            ("capacity_at_peak", "追价加仓上限翻倍", "保留原有趋势止盈"),
        ]
    ):
        r = stats[arm]
        start = 0.05 + i * 0.319
        color = (DOWN, GOLD, BLUE)[i]
        text(fig, start, 0.838, label, 14, color, True)
        text(fig, start, 0.797, note, 10.8, DIM)
        ax = fig.add_axes((start, 0.435, 0.278, 0.313))
        seq = [v for v in data if v["arm"] == arm]
        candle(ax, seq, "end", 5)
        if i:
            base = [v for v in data if v["arm"] == "unchanged"]
            ax.plot(
                val(base, "end"),
                val(base, "close"),
                color=DIM,
                alpha=0.85,
                lw=1.25,
                label="原局收盘价",
            )
            ax.legend(frameon=False, fontsize=9.5, loc="upper left")
        ax.axvline(13250, color=GOLD, ls=(0, (3, 3)), lw=1)
        ax.set_ylim(13, 27)
        ax.set_xlim(13179, 13403)
        ax.set_xticks([13180, 13250, 13320, 13399])
        ax.set_yticks([14, 18, 22, 26])
        ax.tick_params(labelsize=9, length=0, pad=4)
        ax.grid(axis="y", color=GRID, lw=0.65)
        ax.set_axisbelow(True)
        text(fig, start, 0.364, "最高价", 10.5, DIM)
        text(
            fig,
            start + 0.278,
            0.364,
            f"{float(r['peak']):.2f} 元    T {r['peak_tick']}",
            12.8,
            color,
            True,
            True,
        )
        text(fig, start, 0.293, "T 13250 – 13259    /    10 tick 合计", 10.5, INK, True)
        for j, (key, title) in enumerate(
            [
                ("chased_10", "追价买入"),
                ("profit_10", "趋势止盈卖出"),
                ("sprint_10", "快速退出卖出"),
                ("close_13259", "T 13259 收盘价"),
            ]
        ):
            y = 0.237 - j * 0.051
            text(fig, start, y, title, 11, DIM)
            value = f"{int(r[key]):,} 股" if j < 3 else f"{float(r[key]):.2f} 元"
            text(fig, start + 0.278, y, value, 12, color if j == 3 else INK, True, True)
    return fig


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument(
        "--horizon", type=Path, default=Path("docs/dividend-lab/horizon")
    )
    opt = parser.parse_args()
    for key, plot in (
        ("sequence", lambda out: detail(out, package(opt.horizon))),
        ("controls", controls),
        ("limits", limits),
        ("pulse", pulse),
        ("balanced", balanced),
    ):
        fig = plot(opt.report)
        fig.savefig(opt.report / (key + ".png"))
        plt.close(fig)


if __name__ == "__main__":
    main()
