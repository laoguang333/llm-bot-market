"""Reconcile the frozen dividend-lab v1 ledgers and decompose trading P&L offline."""

import argparse
import json
from collections import defaultdict
from pathlib import Path

import numpy as np
from dividend_lab import digest
from dividend_pressure import jobs
from dividend_reversal_report import write_csv
from dividend_reversals import check_files
from dividend_turn_metrics import STYLES, portfolio, require
from dividend_windows import read

ROOT = Path(__file__).resolve().parents[1]
GROUPS = (*STYLES, "maker", "oracle", "chart")
HORIZONS = (5, 20, 100, 200, 300, 500)


def net_shares(bars, flows):
    """Rows are five-tick intervals. Slot 6 includes both kinds of spread desk."""
    result = np.array(
        [
            [*b["net_slots"], f["maker_net"], b["net_oracle"], b["net_chart"]]
            for b, f in zip(bars, flows, strict=True)
        ],
        dtype=np.int64,
    )
    result[:, 6] -= result[:, 8]
    require((result.sum(axis=1) == 0).all(), "unbalanced net shares")
    return result


def inventory_pnl(net, prices, mark):
    """Mark changes on deviations from opening inventory, including the last stub."""
    moves = np.diff(prices, append=mark)
    pnl = net.cumsum(axis=0) * moves[:, None]
    np.testing.assert_allclose(
        pnl.sum(axis=0), (net * (mark - prices[:, None])).sum(axis=0), atol=1e-5
    )
    return pnl


def forward_moves(net, prices):
    """Same sample for all horizons, excluding the seats' final 120-tick unwind."""
    n = len(prices) - (max(HORIZONS) + 120) // 5
    require(n > 0, "insufficient bars")
    weights = np.abs(net[:n]).sum(axis=0)
    changes = {}
    for h in HORIZONS:
        start = h // 5
        delta = prices[start : start + n] - prices[:n]
        changes[h] = (net[:n] * delta[:, None]).sum(axis=0)
    return weights, changes


def analyze(folder, market):
    summary = read(folder / "summary.json")
    bars = read(folder / "bars.json")["bars"]
    flows = read(folder / "flows.json")
    finance = portfolio(folder, market, summary, bars, flows, {})
    people = defaultdict(list)
    with (folder / "accounts.jsonl").open(encoding="utf8") as file:
        for line in file:
            r = json.loads(line)
            r["gross"] = (
                r["cash_change"] - r["dividends"] + r["fees"] + r["residual_mark"]
            )
            people[r["group"]].append(r)

    stages = np.zeros((3, len(GROUPS)))
    longer = np.zeros(len(GROUPS))
    weights = np.zeros(len(GROUPS))
    moves = {h: np.zeros(len(GROUPS)) for h in HORIZONS}
    for stock, series, records in zip(summary["stocks"], bars, flows, strict=True):
        net = net_shares(series, records)
        volume = np.array([b["volume"] for b in series])
        value = np.array([b["turnover_cents"] for b in series])
        require(len(volume) == 3000 and volume.min() > 0, "missing trades")
        prices = value / volume
        mark = stock["mark"]
        require(mark == value[-4:].sum() // volume[-4:].sum(), "terminal mark")
        pnl = inventory_pnl(net, prices, mark)
        stages += pnl.reshape(3, -1, len(GROUPS)).sum(axis=1)
        prices20 = value.reshape(-1, 4).sum(axis=1) / volume.reshape(-1, 4).sum(axis=1)
        net20 = net.reshape(-1, 4, len(GROUPS)).sum(axis=1)
        longer += inventory_pnl(net20, prices20, mark).sum(axis=0)
        weight, delta = forward_moves(net, prices)
        weights += weight
        for h in HORIZONS:
            moves[h] += delta[h]

    require(sum(r["gross"] for rs in people.values() for r in rs) == 0, "gross P&L")
    require(
        sum(r["cash_change"] for rs in people.values() for r in rs)
        == -summary["treasury"],
        "cash conservation",
    )
    for i, group in enumerate(GROUPS):
        rs = people[group]
        n = len(rs)
        gross = sum(r["gross"] for r in rs)
        g = finance[group]
        require(n == g["count"] and weights[i] > 0, "missing cohort or flow")
        require(
            gross
            == round(
                100 * (g["excess_yuan"] - g["extra_income_yuan"] + g["fees_yuan"])
            ),
            "trading P&L",
        )
        yield dict(
            seed=market.seed,
            group=group,
            **g,
            gross_yuan=gross / 100,
            within5_yuan=(gross - stages[:, i].sum()) / 100,
            inventory5_yuan=stages[:, i].sum() / 100,
            inventory20_yuan=longer[i] / 100,
            **{
                f"stage{j + 1}_inventory_yuan": v / 100
                for j, v in enumerate(stages[:, i])
            },
            cash_yuan=sum(r["cash"] for r in rs) / 100,
            cash_under_half=sum(2 * r["cash"] < r["initial_cash"] for r in rs),
            positive_absolute=sum(r["marked"] > r["initial"] for r in rs),
            positive_excess=sum(r["excess"] > 0 for r in rs),
            positive_gross=sum(r["gross"] > 0 for r in rs),
            flat_vs_open=sum(r["residual_abs_shares"] == 0 for r in rs),
            s5_net_shares=sum(r["inventory_change"][4] for r in rs),
            **{f"signed_move_{h}_cents": moves[h][i] / weights[i] for h in HORIZONS},
        )


def review(folder):
    archive = read(ROOT / "archive/dividend-lab-v1/manifest.json")
    path = folder / "manifest.json"
    require(
        digest(path) == archive["original_manifest_sha256"], "expected v1 originals"
    )
    manifest = read(path)
    for market, frozen in zip(jobs("horizon"), archive["runs"], strict=True):
        require(market.seed == frozen["seed"], "seed order")
        check_files(folder, manifest, market)
        yield from analyze(folder / market.name, market)


def plot(rows, path):
    from dividend_horizon_preview import (
        DIM,
        DOWN,
        GOLD,
        GRID,
        UP,
        VIOLET,
        page,
        plt,
        text,
    )

    fig = page(
        "趋势组的交易方向先占优，做市组持续承受逆向波动",
        "左图剔除分红并加回手续费，按实际成交和终局标记价计值。右图追踪各组净买卖之后的价格变化。",
        "dividend-lab v1    /    10 局    ·    每局 10 股",
        "每局先按各股每根 5 tick 的净买量加权，净卖按反向计算，再对十局等权。右图各期限使用相同起点样本，未模拟平仓。",
    )
    names = dict(
        zip(
            GROUPS,
            (
                "收息",
                "轮动",
                "折价",
                "防守",
                "趋势",
                "逆向",
                "单边价差",
                "订单流",
                "双边做市",
                "全知",
                "行情",
            ),
            strict=True,
        )
    )
    by_group = defaultdict(list)
    for r in rows:
        by_group[r["group"]].append(r)
    text(fig, 0.04, 0.81, "普通账户的人均交易毛损益（元）", 14, bold=True)
    a = fig.add_axes((0.09, 0.155, 0.35, 0.58))
    gross = {
        group: np.mean([r["gross_yuan"] / r["count"] for r in by_group[group]])
        for group in GROUPS[:-2]
    }
    order = sorted(gross, key=gross.get)
    for i, g in enumerate(order):
        x = gross[g]
        color = UP if x > 0 else DOWN
        a.barh(i, x, height=0.5, color=color)
        a.text(
            x + np.sign(x) * 150,
            i,
            f"{x:+,.0f}",
            color=color,
            va="center",
            ha="left" if x > 0 else "right",
        )
    a.set_yticks(range(len(order)), [names[g] for g in order])
    a.set_xlim(-6300, 9400)
    a.set_axisbelow(True)
    a.grid(axis="x", color=GRID)
    a.axvline(0, color=DIM, lw=1)
    text(fig, 0.49, 0.81, "按净买卖方向计算的后续均价变动（分）", 14, bold=True)
    b = fig.add_axes((0.505, 0.155, 0.455, 0.58))
    b.grid(color=GRID)
    b.axhline(0, color=DIM, lw=1)
    for g, color in (
        ("discount", UP),
        ("fade", VIOLET),
        ("maker", "#67c2ff"),
        ("trend", GOLD),
        ("spread", DOWN),
    ):
        y = [
            np.mean([r[f"signed_move_{h}_cents"] for r in by_group[g]])
            for h in HORIZONS
        ]
        b.plot(HORIZONS, y, color=color, lw=2.2, marker="o", ms=5)
        b.text(
            514,
            y[-1] + {"trend": -3, "spread": 3}.get(g, 0),
            names[g],
            color=color,
            fontsize=10,
            va="center",
        )
    b.set(xlim=(-12, 580), ylim=(-82, 72), xticks=HORIZONS)
    b.set_xlabel("距当根成交均价的时间（tick）", labelpad=10)
    fig.savefig(path)
    plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--runs", type=Path, default=ROOT / "runs/dividend-lab/horizon-01/horizon"
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--plot", type=Path)
    args = parser.parse_args()
    rows = list(review(args.runs))
    write_csv(args.out, rows)
    if args.plot:
        plot(rows, args.plot)
    print(
        f"{len(rows)} groups, {sum(row['count'] for row in rows)} account observations"
    )
