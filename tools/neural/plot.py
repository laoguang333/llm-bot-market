"""Plot the frozen test summary and reproduce a fixed-seed palm-oil path."""

from pair import DOC, json, os, pair, windows_build_budget

if os.name == "nt":
    windows_build_budget()

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib import font_manager

for family in ("Microsoft YaHei", "Noto Sans CJK SC", "SimHei"):
    if family in {x.name for x in font_manager.fontManager.ttflist}:
        plt.rcParams["font.family"] = family
        break

ink = "#152f43"
muted = "#526a7d"
blue = "#315cb4"
green = "#007c70"
red = "#c25324"
plt.rcParams.update(
    {
        "axes.unicode_minus": False,
        "font.size": 11,
        "text.color": ink,
        "xtick.color": muted,
        "ytick.color": muted,
        "axes.labelcolor": muted,
    }
)
p = json.loads((DOC / "summary.json").read_text("utf8"))["products"]
labels = ["PVC", "聚乙烯", "聚丙烯", "棕榈油", "沥青"]
series = [p[c] for c in ("v", "l", "pp", "p", "bu")]
fig, axes = plt.subplots(2, 2, figsize=(14, 9.2))
fig.subplots_adjust(
    left=0.065, right=0.96, top=0.805, bottom=0.11, wspace=0.2, hspace=0.56
)
fig.text(0.044, 0.935, "五个期货市场的神经网络交易实验", size=23, weight="bold")
fig.text(
    0.046,
    0.877,
    "2026 年 9—10 月  ·  756 万条一档快照  ·  每个品种独立训练  ·  每组 96 个配对种子  ·  价格单位为最小价位",
    size=12,
    color=muted,
)
for ax, title in zip(
    axes.flat,
    [
        "01   没有大户时，模拟振幅接近实盘吗？",
        "02   任务越大，振幅增加越多",
        "03   相同目标量，改变下单节奏",
        "04   棕榈油的一次模拟买入（种子 62001）",
    ],
):
    ax.set_title(title, loc="left", pad=15, weight="bold")
    ax.spines[:].set_visible(False)
    ax.grid(axis="y", color="#dce6ec")
    ax.tick_params(length=0, pad=6)
    ax.set_axisbelow(True)


def bars(ax, values, limit):
    for i, (name, color, y) in enumerate(values):
        b = ax.bar(np.arange(5) + (i - 0.5) * 0.39, y, 0.37, label=name, color=color)
        ax.bar_label(b, fmt="%.1f", fontsize=9, padding=3)
    ax.set_xticks(range(5), labels)
    ax.legend(frameon=False, ncol=2, loc="upper left", fontsize=10)
    ax.set_ylim(0, limit)


def extra(r, mode="neural", rate=15):
    return np.mean(
        [
            a["delta"]["range"][0]
            for a in r["arms"]
            if a["mode"] == mode and a["rate"] == rate
        ]
    )


ax = axes[0, 0]
bars(
    ax,
    [
        ("真实留出期", muted, [r["test"]["range"] for r in series]),
        ("模拟静默组", green, [r["arms"][0]["idle"]["snap_range"] for r in series]),
    ],
    40,
)
ax.set_xlabel("600 个快照的末价高低差，取均值")
ax = axes[0, 1]
for i, (r, color) in enumerate(zip(series, [blue, "#9162ad", red, green, muted])):
    ax.plot(
        [5, 15, 30],
        [extra(r, rate=x) for x in (5, 15, 30)],
        marker=["o", "s", "D", "^", "v"][i],
        color=color,
        lw=2,
        label=labels[i],
    )
ax.set_xticks([5, 15, 30], ["5%", "15%", "30%"])
ax.set_ylim(0, 86)
ax.set_xlabel("目标量占训练期平均窗口成交量的比例")
ax.set_ylabel("相对静默组增加的振幅")
ax.legend(frameon=False, fontsize=9, loc="upper left", ncol=2)
ax = axes[1, 0]
bars(
    ax,
    [
        ("每步补量", blue, [extra(r) for r in series]),
        ("每 10 步一批", green, [extra(r, "batch10") for r in series]),
    ],
    47,
)
ax.set_xlabel("目标 15% 时的额外振幅，买卖两方向等权")
ax = axes[1, 1]
idle, buy = pair("p", 1267, 62001)
_, lumpy = pair("p", 1267, 62001, 10)
for r, name, color in [
    (idle, "静默", muted),
    (buy, "每步补量", blue),
    (lumpy, "分批", green),
]:
    ax.plot(
        range(841),
        [0] + [x[0] / 2 - r["arrival"] for x in r["series"]],
        label=name,
        color=color,
        lw=1.25,
    )
ax.axvspan(600, 840, alpha=0.07, color=blue)
ax.set_xlim(0, 840)
ax.set_xticks([0, 200, 400, 600, 840])
ax.set_xlabel("执行 600 步，阴影区为停止下单后的 240 步")
ax.set_ylabel("中间价相对入场价的变化")
ax.legend(frameon=False, ncol=3, fontsize=9, loc="upper left")
ax.margins(y=0.16)
fig.text(
    0.045,
    0.022,
    "模拟盘口由网络输出和撮合共同形成。图 02、03 统计逐笔振幅差，图 04 是单次路径。订单冲击尚未经真实大单记录验证。",
    color=muted,
    fontsize=10,
)
fig.savefig(DOC / "overview.png", dpi=135)
