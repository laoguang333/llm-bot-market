"""Results-only figure. It can be regenerated from the committed tables."""

import gzip
import json

import numpy as np
from flow_train import DOC
from waves_figures import plt

NAVY, TEAL, ORANGE, GREY = "#16314a", "#007b73", "#bc5322", "#52667a"
LABELS = {
    "base": "双均线原版",
    "fixed": "固定风险挂单",
    "maker": "学习盘口挂单",
    "finite": "仅限制开仓量",
    "fitted": "学习平仓倾向",
    "prior": "盈亏行为假设",
    "private": "行为＋额度",
    "mix": "行为＋额度＋挂单",
    "learn": "学习平仓＋额度＋挂单",
}


def panel(ax, title, names):
    ax.set_title(title, loc="left", color=NAVY, fontsize=12, pad=15, weight="bold")
    ax.set_yticks(range(len(names)), [LABELS[n] for n in names])
    ax.set_ylim(len(names) - 0.5, -0.5)
    ax.grid(axis="x", color="#e2e9ed", lw=0.8)
    ax.set_axisbelow(True)
    ax.spines[:].set_visible(False)
    ax.tick_params(length=0, pad=6, colors=GREY)


def main():
    with gzip.open(DOC / "trial.json.gz") as f:
        data = json.load(f)
    with gzip.open(DOC / "trial-waves.json.gz") as f:
        rows = json.load(f)
    plt.rcParams.update(
        {
            "font.sans-serif": ["Microsoft YaHei", "DejaVu Sans"],
            "axes.unicode_minus": False,
            "font.size": 10,
            "axes.labelcolor": GREY,
            "text.color": NAVY,
        }
    )
    fig = plt.figure(figsize=(14.2, 7.3), dpi=150)
    fig.text(
        0.036, 0.94, "挂单户接下多少买单，后来谁在卖？", fontsize=20, weight="bold"
    )
    fig.text(
        0.037,
        0.892,
        "五个期货品种  /  每组 40 个市场  /  常规和双倍买量各 200 波  /  每波买 30 分钟、停 20 分钟",
        color=GREY,
    )
    ax = fig.add_axes([0.15, 0.19, 0.325, 0.59])
    top = fig.add_axes([0.669, 0.555, 0.287, 0.225])
    low = fig.add_axes([0.669, 0.19, 0.287, 0.225])
    arms = {k: v["pooled"] for k, v in data["arms"].items()}
    panel(ax, "", LABELS)
    fig.text(
        0.15,
        0.84,
        "01    有效突破后，20 分钟内的下探幅度中位数",
        fontsize=12,
        weight="bold",
    )
    ax.axvline(1.12, ls=(0, (4, 3)), lw=1.4, color=GREY, zorder=0)
    ax.text(
        1.12,
        0.99,
        " 真实 1.12",
        transform=ax.get_xaxis_transform(),
        va="top",
        color=GREY,
        fontsize=9,
    )
    all_dips = []
    for y, name in enumerate(LABELS):
        for offset, size, color in [(-0.17, "low", TEAL), (0.17, "high", ORANGE)]:
            value = arms[name][size]["breakouts"]["dip_units"]
            all_dips.append(value)
            ax.barh(y + offset, value, 0.265, color=color)
            ax.text(
                value + 0.02,
                y + offset,
                f"{value:.2f}",
                va="center",
                fontsize=9,
                color=color,
                bbox={"fc": "white", "ec": "none", "pad": 0.4},
            )
    ax.set_xlim(0, max(1.55, max(all_dips) + 0.24))
    ax.set_xlabel("单位为每波开始前 20 分钟的平均一分钟振幅", labelpad=10)
    fig.text(0.15, 0.795, "■ 常规买量", color=TEAL)
    fig.text(0.24, 0.795, "■ 双倍买量", color=ORANGE)
    desks = ["fixed", "maker", "mix", "learn"]
    panel(top, "02    对大户的卖出成交占比与净库存变化", desks)
    for j, arm in enumerate(desks):
        selected = [r for r in rows if r["arm"] == arm]
        lots = sum(r["lots"] for r in selected)
        sale = 100 * sum(r["to_whale"] for r in selected) / lots
        change = 100 * sum(abs(r["maker_net_sold"]) for r in selected) / lots
        top.barh(j, sale, 0.48, color="#337b9d")
        top.plot(change, j, "o", color=ORANGE, ms=5, clip_on=False)
        top.text(
            sale + 0.6, j, f"{sale:.1f}%  /  {change:.2f}%", va="center", fontsize=9
        )
    top.set_xlim(0, 43)
    top.set_xticks([0, 10, 20, 30, 40], ["0", "10%", "20%", "30%", "40%"])
    fig.text(
        0.669,
        0.49,
        "条为卖给大户的手数，点为逐波净仓变化绝对值。均除以大户总买量。",
        fontsize=8.7,
        color=GREY,
    )
    panel(low, "03    恢复交易后，普通散户主动亏损平多的增量", desks)
    low.axvline(0, color=GREY, ls="--", lw=1.1)
    for j, arm in enumerate(desks):
        effect = arms[arm]["both"]["breaks"]["extra_sell"]
        low.hlines(j, *effect["ci"], color="#88aabb", lw=3)
        low.plot(effect["mean"], j, "o", ms=7, color=NAVY)
    low.set_xlabel("正常挂单减暂停新开仓，手 / 次有效突破", labelpad=9)
    fig.text(
        0.037,
        0.055,
        "下探按分钟收盘计算。右下图只暂停挂单户开仓 5 分钟，随后两边策略相同。点为后 15 分钟的平均手数差，线为按种子重采样的 95% 区间。",
        fontsize=9.2,
        color=GREY,
    )
    fig.savefig(DOC / "flow.png", facecolor="white")
    plt.close(fig)
    curves = json.loads((DOC / "split.json").read_text("utf8"))["trajectory"]
    fig, axes = plt.subplots(1, 3, figsize=(13.6, 4.6), dpi=145)
    fig.subplots_adjust(left=0.065, right=0.974, bottom=0.235, top=0.70, wspace=0.275)
    fig.text(0.032, 0.89, "亏损空头继续扛仓，谁还在接盘？", fontsize=17, weight="bold")
    fig.text(
        0.033,
        0.796,
        "124 次有效突破，从停买时的同一盘口分叉。图中为保留全部反应减去关闭亏损空头反应的平均差值。",
        fontsize=10,
        color=GREY,
    )
    x = np.arange(21)
    for k, (ax, title, color) in enumerate(
        zip(
            axes,
            [
                "空头主动亏损回补  ·  累计手数",
                "多头主动亏损卖出  ·  累计手数",
                "成交价  ·  模拟点",
            ],
            [TEAL, ORANGE, NAVY],
            strict=True,
        )
    ):
        z = np.concatenate(
            [np.zeros((3, 1)), np.array([curves["mean"], *curves["ci"]])[:, :, k]],
            axis=1,
        )
        ax.axhline(0, color="#9eacb8", lw=1)
        ax.fill_between(x, z[1], z[2], color=color, alpha=0.14, lw=0)
        ax.plot(x, z[0], lw=2.5, color=color)
        ax.scatter(20, z[0, -1], color=color, zorder=3)
        ax.set_xticks([0, 5, 10, 15, 20])
        ax.tick_params(colors=GREY, length=0, pad=5)
        ax.set_xlabel("停买后的分钟数")
        ax.set_title(title, loc="left", color=color, fontsize=11, weight="bold", pad=9)
        ax.grid(axis="y", lw=0.75, color="#e6ecef")
        ax.set_axisbelow(True)
        ax.spines[:].set_visible(False)
    fig.text(
        0.033,
        0.045,
        "只改变模拟账户的减仓概率。两边均保留强平，手数统计排除强平。阴影为按种子重采样的逐分钟 95% 区间。",
        fontsize=9,
        color=GREY,
    )
    fig.savefig(DOC / "sides.png", facecolor="white")
    plt.close(fig)


if __name__ == "__main__":
    main()
