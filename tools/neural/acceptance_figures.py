"""Generate the two PVC figures used in the acceptance report."""

import gzip
import json
import os
import sys
from pathlib import Path

import matplotlib
from acceptance_report import features, np, reference
from acceptance_run import OUT
from retail_run import windows_build_budget

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle


def example(windows):
    x = features(windows[:, :, :5])
    center = np.median(x, axis=0)
    index = np.argmin((np.abs(x - center) / np.maximum(x.std(0), 1e-9)).mean(1))
    return windows[index, :, :5], int(index)


def candles(ax, volume, data):
    scale = (data[:, 1] - data[:, 2]).mean()
    bars = (data[:, :4] - data[0, 0]) / scale
    for i, (o, h, l, c) in enumerate(bars):
        color = "#ba4539" if c > o else "#167d68" if c < o else "#607184"
        ax.vlines(i, l, h, color=color, lw=0.85)
        ax.add_patch(
            Rectangle((i - 0.34, min(o, c)), 0.68, max(abs(o - c), 0.045), color=color)
        )
        volume.bar(i, data[i, 4], color=color, width=0.72)
    ax.tick_params(labelbottom=False)
    volume.set_xlabel("分钟")
    for a in [ax, volume]:
        a.grid(axis="y", alpha=0.2)
        a.spines[["top", "right"]].set_visible(False)
        a.set_xlim(-1, 60)


def main(folder):
    plt.rcParams.update(
        {
            "font.family": "sans-serif",
            "font.sans-serif": ["Microsoft YaHei", "DejaVu Sans"],
            "axes.unicode_minus": False,
            "font.size": 9,
        }
    )
    scale = json.loads((OUT / "scale.json").read_text("utf8"))["v"]
    n = scale["population"]
    rows = {}
    for size in [4000, n]:
        rows[size] = []
        for path in sorted(folder.glob(f"v-{size}-*.json.gz")):
            with gzip.open(path) as f:
                rows[size].append(json.load(f))
    real = reference(20260901, 20261030)["v"]
    frame, axes = plt.subplots(
        2, 3, figsize=(13, 4.7), height_ratios=[3, 1], layout="constrained"
    )
    sets = [("真实主力合约", real)] + [
        (
            f"模拟 · {size:,} 户",
            np.array([r["cases"][0]["bars"] for r in rs]).reshape(-1, 60, 13),
        )
        for size, rs in rows.items()
    ]
    for j, (label, windows) in enumerate(sets):
        data, i = example(windows)
        candles(axes[0, j], axes[1, j], data)
        axes[0, j].set_title(f"{label}　窗口 {i + 1}/{len(windows)}")
    axes[0, 0].set_ylabel("相对起点位移 / 本段平均分钟振幅")
    axes[1, 0].set_ylabel("成交量（手）")
    frame.suptitle("PVC 自主行情　各组最接近本组 12 项特征中位数的一段", fontsize=14)
    frame.savefig(OUT / "pvc-candles.png", dpi=155)
    plt.close(frame)

    frame, panels = plt.subplots(
        2, 2, figsize=(11, 6.2), height_ratios=[2, 1], layout="constrained"
    )
    times = np.arange(151)
    for j, arm in enumerate((1, 2)):
        prices = []
        fills = []
        ref = []
        for r in rows[n]:
            arr = np.array(r["cases"][arm]["bars"])
            idle = np.array(r["cases"][0]["bars"])
            prices.append(np.r_[0, 100 * (arr[60:210, 3] / arr[60, 0] - 1)])
            ref.append(np.r_[0, 100 * (idle[60:210, 3] / idle[60, 0] - 1)])
            fills.append(np.r_[0, arr[60:210, 9].cumsum()])
        for a in panels[:, j]:
            for start in (0, 50, 100):
                a.axvspan(start, start + 30, color="#eed5ac", alpha=0.42)
            a.spines[["top", "right"]].set_visible(False)
            a.grid(axis="y", alpha=0.2)
            a.set_xlim(0, 150)
        panel = panels[0, j]
        low, mid, high = np.quantile(prices, [0.1, 0.5, 0.9], axis=0)
        panel.fill_between(
            times,
            low,
            high,
            color="#4b8cac",
            alpha=0.23,
            label="12 个种子的 10% 至 90% 分位",
        )
        panel.plot(times, mid, color="#225f82", label="干预中位数")
        panel.plot(
            times,
            np.median(ref, axis=0),
            color="#67736a",
            ls="--",
            label="无大户对照中位数",
        )
        panel.set_title(f"每波目标 {scale['doses'][j]:,} 手")
        panel.legend(loc="upper left", fontsize=8)
        panels[1, j].plot(
            times, np.median(fills, axis=0), color="#724738", label="实际累计成交中位数"
        )
        target = np.array(
            [
                sum(min(max(t - s, 0), 30) for s in (0, 50, 100))
                * scale["doses"][j]
                / 30
                for t in times
            ]
        )
        panels[1, j].plot(times, target, ls="--", color="#849097", label="累计计划")
        panels[1, j].legend(fontsize=8)
        panels[1, j].set_xlabel("自第一波起的模拟分钟")
    panels[0, 0].set_ylabel("相对第一波起点涨幅（%）")
    panels[1, 0].set_ylabel("累计成交（手）")
    frame.suptitle(
        f"PVC · {n:,} 户　连续三轮买入与完全停手　阴影竖带为买入时段", fontsize=14
    )
    frame.savefig(OUT / "pvc-waves.png", dpi=155)
    plt.close(frame)


if __name__ == "__main__":
    if os.name == "nt":
        windows_build_budget()
    main(Path(sys.argv[1]))
