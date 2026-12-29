"""Read-only risk diagnostics for an already audited fixed-roster evolution run.

The original return ranking remains in evolution.py. Aggregate marked net equity
at its actual samples; do not average individual Sharpes, reconstruct missing
equity from bars, or use these diagnostics to alter trading rules.
"""
import argparse
import json
import math
import statistics
from collections import defaultdict
from pathlib import Path

from script.dividend.experiment.evolution import net_inflow

PRIVATE = {"carry", "rotation", "discount"}
SAMPLE = 50
SESSION = 1200


def measure(start, samples, ticks):
    if start <= 0 or ticks % SESSION or sorted(samples) != list(range(SAMPLE - 1, ticks, SAMPLE)):
        raise ValueError("missing sample or invalid opening/session boundary")
    values = [start] + [samples[k] for k in sorted(samples)]
    daily = [start] + [samples[k] for k in range(SESSION - 1, ticks, SESSION)]
    peak = start
    drawdown = 0
    for value in values:
        peak = max(peak, value)
        drawdown = max(drawdown, 1 - value / peak)
    returns = None if min(daily) <= 0 else [y / x - 1 for x, y in zip(daily, daily[1:])]
    sd = statistics.stdev(returns) if returns and len(returns) > 1 else None
    sharpe = statistics.mean(returns) / sd if sd else None
    return {
        "sessions": len(daily) - 1,
        "daily_sharpe": sharpe,
        "sharpe_252_convention": sharpe * math.sqrt(252) if sharpe is not None else None,
        "sampled_max_drawdown": drawdown,
        "terminal_net_return": (daily[-1] - start) / start,
        "session_equity": [v / start for v in daily],
    }


def diagnostics(folder):
    folder = Path(folder)
    summary = json.loads((folder / "summary.json").read_text())
    rows = [json.loads(line) for line in (folder / "accounts.jsonl").read_text().splitlines()]
    labels = summary["evolution"]["labels"]
    if len(labels) != len(rows) or len(rows) != summary["accounts"]:
        raise ValueError("invalid fixed roster")
    start = defaultdict(int)
    finish = defaultdict(int)
    sizes = defaultdict(int)
    for i, (r, label) in enumerate(zip(rows, labels, strict=True)):
        if r["id"] != i or net_inflow(r) or label == "market":
            raise ValueError("unexpected account, outside funding, or reserved label")
        for g in (label, "market"):
            start[g] += r["initial"]
            finish[g] += r["marked"]
            sizes[g] += 1
    vals = defaultdict(lambda: defaultdict(int))
    counts = defaultdict(lambda: defaultdict(int))
    seen = set()
    for r in json.loads((folder / "balances.json").read_text()):
        tick, label = r["tick"], r["group"]
        if (tick, label) in seen:
            raise ValueError("duplicate balance record")
        seen.add((tick, label))
        g = "dividend" if label in PRIVATE else label
        if g not in start or g == "market":
            raise ValueError("unexpected group in balances")
        for k in (g, "market"):
            vals[k][tick] += r["equity"]
            counts[k][tick] += r["count"]
    result = {}
    for g in start:
        if any(n != sizes[g] for n in counts[g].values()):
            raise ValueError("group count changed")
        if vals[g][summary["ticks"] - 1] != finish[g]:
            raise ValueError("final marked balance disagrees with account ledger")
        result[g] = measure(start[g], vals[g], summary["ticks"])
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    print(json.dumps(diagnostics(args.folder), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
