"""Paired effects, seed-level contrasts and descriptive follow-ups."""

import argparse
from collections import defaultdict
from pathlib import Path

import numpy as np

from .measure import measure, write
from .run import ROOT

DEST = Path("docs/dividend/research/wave")
LABELS = {
    "thirdUp": "三买候选",
    "insideUp": "上破回中枢",
    "longUp": "长涨",
    "shortUp": "短涨",
    "range": "横盘",
    "shortDown": "短跌",
    "longDown": "长跌",
    "insideDown": "下破回中枢",
    "thirdDown": "三卖候选",
}
KEYS = [
    "executed",
    "executed_smooth",
    "new_smooth",
    "lost_smooth",
    "continuous600",
    "above600",
    "recover600",
    "reversed600",
    "base_reversed600",
    "delta_reversed600",
    "continuous2160",
    "above2160",
    "recover2160",
    "reversed2160",
    "base_reversed2160",
    "delta_reversed2160",
    "overshoot_early",
    "rebound_above",
    "extra_reverse",
    "lost_reverse",
    "added_hold",
    "lost_hold",
    "delta_stop_vwap",
    "delta_late_vwap",
    "delta_ordinary_flow",
    "delta_research_flow",
    "delta_tide_flow",
    "delta_north_flow",
    "delta_south_flow",
    "delta_ordinary_net",
    "delta_research_net",
    "delta_tide_net",
    "delta_north_net",
    "delta_south_net",
    "smooth",
    "native_smooth",
    "strict",
    "steps",
    "eff",
    "drawdown",
    "jump",
    "base_smooth",
    "stop",
    "native",
    "base_stop",
    "delta_stop",
    "early",
    "base_early",
    "delta_early",
    "bounce",
    "base_bounce",
    "delta_bounce",
    "reverse1",
    "base_reverse1",
    "delta_reverse1",
    "late",
    "base_late",
    "delta_late",
    "late1",
    "late_negative",
    "reversal",
    "base_reversal",
    "delta_reversal",
    "reverse2",
    "base_reverse2",
    "delta_reverse2",
    "carry",
    "base_carry",
    "delta_carry",
    "half",
    "both",
    "smooth_carry",
    "held",
    "base_held",
    "delta_held",
    "edge_hold",
    "base_edge_hold",
    "flow",
    "base_flow",
    "delta_flow",
    "active_same",
    "delta_active_same",
    "active_other",
    "delta_active_other",
    "funds",
    "delta_funds",
    "against_funds",
    "qty",
    "fill",
    "value",
    "slippage",
    "exit_qty",
    "exit_drag",
    "flat",
    "fees",
    "net",
    "excess",
    "absolute",
    "cash",
    "max_fade",
    "extension",
    "volume",
    "recent",
    "ret",
    "level60",
    "delta_level60",
    "level240",
    "delta_level240",
    "level360",
    "delta_level360",
]


for window in (600, 1080, 2160):
    for metric in ("level", "half", "carry", "held"):
        for prefix in ("", "base_", "delta_"):
            KEYS.append(f"{prefix}{metric}{window}")


def groups(rows, keys):
    out = defaultdict(list)
    for r in rows:
        out[tuple(r[k] for k in keys)].append(r)
    return out


def mean(rows, k):
    if k == "slippage":
        rows = [r for r in rows if r["qty"]]
        if not rows:
            return float("nan")
    return sum(float(r[k]) for r in rows) / len(rows)


def describe(rows):
    flat = [r for r in rows if r["flat"]]
    good = [r for r in rows if r["smooth"]]
    return dict(
        count=len(rows),
        **{k: mean(rows, k) for k in KEYS if k in rows[0]},
        med_excess=np.median([r["excess"] for r in rows]),
        abs_net=np.mean([abs(r["net"]) for r in rows]),
        profitable=sum(r["excess"] > 0 for r in rows) / len(rows),
        flat_cash=mean(flat, "cash") if flat else None,
        flat_win=sum(r["cash"] > 0 for r in flat) / len(flat) if flat else None,
        smooth_late=mean(good, "late") if good else None,
        smooth_delta_late=mean(good, "delta_late") if good else None,
        smooth_half=mean(good, "half") if good else None,
        smooth_reverse1=mean(good, "reverse1") if good else None,
        smooth_carry_rate=mean(good, "carry") if good else None,
    )


def summarize(rows, by):
    return [
        dict(zip(by, key), **describe(sub))
        for key, sub in sorted(groups(rows, by).items())
    ]


def comparisons(rows):
    # Each observation here is a whole seed's between-context difference of means.
    for (accounts, cap, slope, d), arm in sorted(
        groups(rows, ["accounts", "cap", "slope", "side"]).items()
    ):
        by_seed = groups(arm, ["seed"])
        for x, y in [
            ("thirdUp", "insideUp"),
            ("thirdUp", "range"),
            ("thirdDown", "insideDown"),
            ("thirdDown", "range"),
            ("longDown", "range"),
            ("longDown", "shortDown"),
            ("longUp", "range"),
            ("longUp", "shortUp"),
            ("longUp", "longDown"),
        ]:
            pairs = [
                ([r for r in rs if r["kind"] == x], [r for r in rs if r["kind"] == y])
                for seed, rs in sorted(by_seed.items())
            ]
            pairs = [(a, b) for a, b in pairs if a and b]
            if len(pairs) < 2:
                continue
            for k in KEYS:
                if k not in arm[0]:
                    continue
                delta = np.array([mean(a, k) - mean(b, k) for a, b in pairs])
                # Two-sided t intervals are descriptive only, especially with 4-6 seeds.
                crit = {2: 12.706, 3: 4.303, 4: 3.182, 5: 2.776, 6: 2.571}[len(delta)]
                avg = np.mean(delta)
                err = crit * np.std(delta, ddof=1) / np.sqrt(len(delta))
                yield {
                    "accounts": accounts,
                    "cap": cap,
                    "slope": slope,
                    "side": d,
                    "left": x,
                    "right": y,
                    "metric": k,
                    "difference": avg,
                    "lo": avg - err,
                    "hi": avg + err,
                    "positive": sum(delta > 0),
                    "seeds": len(delta),
                    "values": " ".join(f"{v:.5f}" for v in delta),
                }


def splits(rows):
    for (n, q, s, d), arm in sorted(
        groups(rows, ["accounts", "cap", "slope", "side"]).items()
    ):
        # Ex ante cutoffs in shares per ordinary account. No ranking on later days.
        for r in arm:
            vol = int(r["volume"]) / (n - 7)
            r["liquidity"] = "low" if vol <= 5 else "high" if vol >= 7.5 else "mid"
        buckets = {
            "low_volume": lambda r: r["liquidity"] == "low",
            "high_volume": lambda r: r["liquidity"] == "high",
            "active_same": lambda r, d=d: r["recent_flow"] * d > 0.1,
            "active_opposite": lambda r, d=d: r["recent_flow"] * d < -0.1,
            "peers_same": lambda r, d=d: r["peers"] * d > 0,
            "peers_opposite": lambda r, d=d: r["peers"] * d < 0,
            "recent_same": lambda r, d=d: float(r["recent"]) * d > 0.01,
            "recent_opposite": lambda r, d=d: float(r["recent"]) * d < -0.01,
            "outside_outer": lambda r, d=d: (
                r["kind"] == ("thirdUp" if d == 1 else "thirdDown")
                and d * (int(r["extreme"]) - int(r["outer"])) > 0
            ),
            "long_last_same": lambda r, d=d: (
                r["kind"] == ("longUp" if d == 1 else "longDown")
                and d * float(r["recent"]) > 0
            ),
        }
        for label, predicate in buckets.items():
            sub = [r for r in arm if predicate(r)]
            if sub:
                yield dict(
                    accounts=n, cap=q, slope=s, side=d, condition=label, **describe(sub)
                )


def export(rows, dest):
    dest.mkdir(parents=True, exist_ok=True)
    by = ["accounts", "cap", "slope", "side"]
    write(dest / "arms.csv", summarize(rows, by))
    write(dest / "states.csv", summarize(rows, by + ["kind"]))
    mature = [r for r in rows if int(r["at"]) >= 12000]
    write(dest / "after10.csv", summarize(mature, by + ["kind"]))
    write(dest / "seeds.csv", summarize(rows, by + ["kind", "seed"]))
    write(dest / "contrasts.csv", list(comparisons(rows)))
    write(dest / "splits.csv", list(splits(rows)))
    write(
        dest / "paired.csv",
        [
            {k: v for k, v in r.items() if k not in ("history", "path", "base_path")}
            for r in rows
        ],
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dest", type=Path, default=DEST)
    p.add_argument("--main-only", action="store_true")
    p.add_argument(
        "--long", action="store_true", help="two-day holdout, exported separately"
    )
    a = p.parse_args()
    jobs = [(800, i, "main") for i in range(78101, 78107)]
    if not a.main_only:
        jobs += [(4000, i, "main") for i in range(79100, 79104)]
    if a.long:
        jobs = [(800, i, "long") for i in range(78201, 78207)]
        a.dest = a.dest / "long"
    from .board import Board

    board = Board()
    rows = []
    for n, i, name in jobs:
        rows.extend(measure(ROOT / str(n) / str(i), name, board))
        print(i, len(rows), flush=True)
    export(rows, a.dest)
    from .figures import examples, persistence
    from .viewer import render

    render(rows, a.dest, board.chunks, long=a.long)
    if a.long:
        persistence(rows, a.dest)
    elif not a.main_only:
        examples(rows, a.dest)
        examples(rows, a.dest, 4000)
