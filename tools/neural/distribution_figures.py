"""Plot individual third-wave paths and the paired test of cross-account selling."""

import gzip
import json
import os
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from distribution_run import CODES, DEST
from matplotlib.patches import Patch
from matplotlib.ticker import FuncFormatter, MaxNLocator
from retail_run import windows_build_budget
from waves_figures import BLUE, DOWN, NAMES, SHADE, UP, draw, style, zoom

TITLES = {
    "hold": "持仓停手",
    "push": "继续只买",
    "sell": "只主动卖",
    "passive": "边买边挂卖",
    "mixed": "边买边主动卖",
    "heavy": "边买边加倍主动卖",
}
GREY = "#aebcc4"
PURPLE = "#785390"


def read_world(folder, code, seed, regime=0):
    with gzip.open(folder / f"{code}-{seed}-{regime}.json.gz") as source:
        return json.load(source)


def third_figure(folder):
    d = read_world(folder, "v", 92501)
    prefix = np.asarray(d["prefix"])
    arms = {a["rule"]: a for a in d["cases"]}
    fig = plt.figure(figsize=(13, 10.4), layout="constrained")
    grid = fig.add_gridspec(3, 2)
    reference = arms["hold"]
    prices = np.asarray(reference["bars"] + reference["normal"]["bars"][:30])[:, 3]
    for i, mode in enumerate(("hold", "push", "passive", "mixed", "sell", "heavy")):
        a = arms[mode]
        b = np.asarray(a["bars"])
        joined = np.concatenate((prefix[-10:], b, np.asarray(a["normal"]["bars"][:30])))
        gs = grid[i // 2, i % 2].subgridspec(2, 1, height_ratios=(3, 1), hspace=0.05)
        ax = fig.add_subplot(gs[0])
        vol = fig.add_subplot(gs[1], sharex=ax)
        draw(ax, joined, -10, 1)
        if mode != "hold":
            ax.plot(np.arange(1, 61), prices, ls="--", color=BLUE, lw=1)
        for p in ax, vol:
            p.axvspan(0, 30, color=SHADE, alpha=0.47, zorder=-2)
            p.axvline(30, color="#776e5e", ls=":", lw=1)
            p.set_xlim(-10, 60)
            style(p)
        ax.set_ylabel("距第三波开盘")
        ax.yaxis.set_major_formatter(FuncFormatter(zoom(b[0, 0])))
        ax.yaxis.set_major_locator(MaxNLocator(4))
        ax.tick_params(labelbottom=False)
        x = np.arange(-10, 60) + 0.5
        vol.bar(x, joined[:, 4], color=GREY, width=0.82)
        vol.bar(x, joined[:, 9].clip(min=0), color=UP, width=0.82)
        vol.bar(x, (-joined[:, 9]).clip(min=0), color=DOWN, width=0.82)
        vol.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v / 1000:g}"))
        vol.yaxis.set_major_locator(MaxNLocator(2))
        vol.set_ylabel("千手")
        vol.set_xticks([-10, 0, 10, 20, 30, 40, 50, 60])
        if i >= 4:
            vol.set_xlabel("距第三波开始的分钟数")
        buy, sell = b[:, 9].clip(min=0).sum(), (-b[:, 9]).clip(min=0).sum()
        ax.set_title(
            f"{TITLES[mode]}　｜　实买 {buy:,} 手　实卖 {sell:,} 手",
            loc="left",
            fontsize=11,
        )
    fig.suptitle(
        "PVC 第三波与随后半小时　｜　90,000 户，同一盘口，种子 92501\n"
        "一分钟成交 K 线，浅黄为第三波。虚线为持仓停手的配对收盘，各图纵轴独立。",
        fontsize=15,
    )
    fig.legend(
        handles=[
            Patch(color=GREY, label="市场总成交"),
            Patch(color=UP, label="其中大户买入"),
            Patch(color=DOWN, label="其中大户卖出"),
        ],
        loc="outside lower center",
        ncol=3,
    )
    fig.savefig(DEST / "pvc-third.png", dpi=140)
    plt.close(fig)


def transmission_figure(folder, regime, out, high_buyers=False):
    with gzip.open(DEST / "paths.json.gz") as source:
        rows = json.load(source)
    rows = [
        r
        for r in rows
        if r["regime"] == regime
        and r["seed"] >= 92601
        and r["transmission"]
        and (regime == 0 or r["mode"] == ("passive" if high_buyers else "hold"))
        and (not high_buyers or r["high_transmission"])
    ]
    order = ["hold", "heavy", "mixed", "passive", "sell", "push", "idle"]
    if not rows:
        return
    r = min(
        rows, key=lambda r: (order.index(r["mode"]), CODES.index(r["code"]), r["seed"])
    )
    d = read_world(folder, r["code"], r["seed"], regime)
    a = (
        d["idle"]
        if r["mode"] == "idle"
        else next(a for a in d["cases"] if a["rule"] == r["mode"])
    )
    whole = np.asarray(a["bars"] + a["normal"]["bars"][:60])
    normal = np.asarray(a["normal"]["bars"])
    flow = np.asarray(a["normal"]["flow"])
    early = np.asarray(a["early"]["bars"])
    second = np.asarray(a["early"]["flow"])
    delay = np.asarray(a["defer"]["bars"])
    fig = plt.figure(figsize=(12.8, 7.7), layout="constrained")
    gs = fig.add_gridspec(2, 2, height_ratios=[1.3, 1.55])
    phase = fig.add_subplot(gs[0, :])
    draw(phase, whole, -30, 1)
    phase.axvspan(-30, 0, color=SHADE, alpha=0.6)
    phase.axvline(0, color=BLUE, ls="--")
    phase.axhline(r["end"], color=GREY, lw=1)
    phase.set_xlim(-30, 60)
    phase.set_ylabel("模拟成交价")
    phase.set_xlabel("距第三波结束的分钟数")
    phase.set_title("第三波与随后一小时的一分钟 K 线", loc="left")
    px = fig.add_subplot(gs[1, 0])
    for bars, color, label, ls in (
        (normal, "#202e37", "自由交易", "-"),
        (early, PURPLE, "仅暂缓第一批亏损卖盘 10 分钟", "--"),
        (delay, BLUE, "暂缓全部亏损多头主动卖单 20 分钟", ":"),
    ):
        px.plot(
            np.arange(21),
            np.r_[r["end"], bars[:20, 3]],
            color=color,
            lw=1.75,
            ls=ls,
            label=label,
        )
    px.axhline(r["end"], color=GREY, lw=1)
    px.axvline(10, color=GREY, ls=":")
    px.set(
        xlabel="停手后分钟数", ylabel="模拟收盘价", title="同一停手盘口的三条价格路径"
    )
    px.legend(fontsize=8)
    vol = fig.add_subplot(gs[1, 1])
    x = np.arange(1, 21)
    cohort = 14 if high_buyers else 9
    label = (
        "其中停手时尚未亏损的高位多头" if high_buyers else "其中停手时尚未亏损的多头"
    )
    vol.bar(x, flow[:20, 1], color=GREY, label="全部主动亏损平多")
    vol.bar(x, flow[:20, cohort], color=DOWN, label=label)
    vol.plot(
        x,
        second[:20, cohort],
        color=PURPLE,
        marker="o",
        ms=2.8,
        lw=1,
        label="暂缓第一批后，同一组的亏损平多",
    )
    vol.axvline(10.5, color=GREY, ls=":")
    vol.set(
        xlabel="停手后分钟数",
        ylabel="每分钟实成交手数",
        title="各自持仓成本跌破后的卖盘",
    )
    vol.legend(fontsize=8)
    for ax in (phase, px, vol):
        style(ax)
    label = "全程无大户" if r["mode"] == "idle" else TITLES[r["mode"]]
    policy = "原网络" if not regime else "部分散户分批止盈"
    fig.suptitle(
        f"{NAMES[r['code']]} · {label} · 跨账户亏损平多传导　｜　{policy}，种子 {r['seed']}\n"
        "停手后所有成交均来自散户。两条暂缓分支仅用于识别卖盘影响。",
        fontsize=14,
    )
    fig.savefig(DEST / out, dpi=145)
    plt.close(fig)
    print(out, r["code"], r["seed"], r["mode"])


if __name__ == "__main__":
    if os.name == "nt":
        windows_build_budget()
    plt.rcParams.update(
        {
            "font.family": "sans-serif",
            "font.sans-serif": ["Microsoft YaHei", "DejaVu Sans"],
            "font.size": 9,
            "axes.unicode_minus": False,
        }
    )
    folder = Path(sys.argv[1])
    third_figure(folder)
    transmission_figure(folder, 0, "cascade.png")
    transmission_figure(folder, 2, "self-reversal.png")
    transmission_figure(folder, 5, "high-buyers.png", high_buyers=True)
