"""Actual palm-oil closes in two historical sessions and a matched simulation."""

import argparse
import gzip
import json
import os
from pathlib import Path

import numpy as np
from resilience_stats import DEST, measures, real_windows, windows_build_budget
from retail_data import SOURCE, duckdb
from waves_figures import plt, style

INK, TEAL, RUST, GREY = "#183950", "#087e75", "#ae4929", "#738494"


def real_days():
    with duckdb.connect(config={"threads": 2}) as db:
        _, w, _ = real_windows(db, "p", 20260101, 20261030)
        days = db.execute(
            """select day,contract from read_parquet(?) where day between 20260101 and 20261030
               group by day,contract having count(*)>=271 order by day""",
            [str(SOURCE / "p.parquet")],
        ).fetchall()
    assert len(days) == len(w)
    chosen = np.flatnonzero(measures(w)["positive"].all(1))
    assert len(chosen) == 2
    for i in chosen:
        day, contract = days[i]
        values = np.r_[w[i, 0, 20, 0], w[i, :, 20:, 3].ravel()]
        yield f"{day}  ·  {contract.upper()}", 100 * (values / values[0] - 1)


def figure(folder):
    with gzip.open(folder / "p-risk-95302.json.gz") as f:
        cases = json.load(f)["cases"]
    five, four, idle = [np.array(cases[j]["bars"]) for j in (5, 4, 0)]
    assert (five[59:260, 3] == four[59:260, 3]).all()
    assert all(five[t + 29, 3] > five[t, 0] for t in range(60, 310, 50))
    trim = np.array(cases[5]["trimmed"])
    plt.rcParams.update(
        {
            "font.family": "sans-serif",
            "font.sans-serif": ["Microsoft YaHei", "DejaVu Sans"],
            "font.size": 10,
            "axes.unicode_minus": False,
            "text.color": INK,
            "axes.labelcolor": INK,
            "ytick.color": GREY,
            "xtick.color": GREY,
        }
    )
    fig = plt.figure(figsize=(11.6, 9.2), layout="constrained")
    grid = fig.add_gridspec(3, 1, height_ratios=[1, 1, 0.9], hspace=0.065)
    axes = [fig.add_subplot(s) for s in grid]
    fig.suptitle(
        "棕榈油  |  五段都涨，段间怎么走？",
        fontsize=18,
        fontweight="bold",
        x=0.055,
        ha="left",
    )
    for a in axes:
        style(a)
        a.spines[["bottom", "left"]].set_color("#becdd4")
        a.grid(axis="y", alpha=0.18)
    for a in axes[:2]:
        for j in range(5):
            a.axvspan(j * 50, j * 50 + 30, color="#f6e7cd", alpha=0.72, lw=0)
        a.set_xlim(0, 250)
        a.set_xticks(np.arange(0, 251, 25))
        a.set_xlabel("交易分钟")
        a.set_ylabel("相对起点变动（%）")
    a, b, c = axes
    a.set_title(
        "真实行情   /   2026 年样本中五段全涨的两天，浅黄为每段前 30 分钟",
        loc="left",
        color=INK,
        pad=10,
    )
    for (label, values), color in zip(real_days(), [INK, TEAL], strict=True):
        a.plot(values, color=color, lw=1.6, label=label)
    a.axhline(0, color=GREY, lw=0.75)
    a.legend(frameon=False, ncol=2, loc="upper left")
    b.set_title(
        "双均线加追价上限   /   种子 95302，浅黄时段各买 6,000 手，其他时间持有",
        loc="left",
        color=INK,
        pad=10,
    )
    for path, label, color, ls in [
        (five, "买五波", RUST, "-"),
        (idle, "全程不买", GREY, "--"),
    ]:
        b.plot(
            100 * (path[59:310, 3] / path[59, 3] - 1),
            color=color,
            lw=1.7,
            ls=ls,
            label=label,
        )
    b.legend(frameon=False, ncol=2, loc="upper left")
    c.set_title(
        "放大第五波   /   前四波盘口与账户完全一致，纵轴为相对第五波起点的点数",
        loc="left",
        color=INK,
        pad=10,
    )
    c.axvspan(0, 30, color="#f6e7cd", alpha=0.72, lw=0)
    c.set_xlim(0, 50)
    c.set_xlabel("第五波开始后的交易分钟")
    c.set_ylabel("变动（模拟点）")
    for path, label, color, ls in [
        (five, "继续买", RUST, "-"),
        (four, "取消第五波", INK, "--"),
    ]:
        c.plot(path[259:310, 3] - five[259, 3], color=color, lw=1.8, ls=ls, label=label)
    c.plot(
        np.arange(30, 51),
        np.r_[five[289, 3], trim[:, 0]] - five[259, 3],
        color=TEAL,
        lw=1.8,
        label="买完后改为部分强平",
    )
    c.legend(frameon=False, loc="upper left", ncol=3, fontsize=9)
    fig.savefig(DEST / "palm.png", dpi=155, bbox_inches="tight")
    plt.close(fig)


if __name__ == "__main__":
    if os.name == "nt":
        windows_build_budget()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("risk_folder", type=Path)
    figure(parser.parse_args().risk_folder)
