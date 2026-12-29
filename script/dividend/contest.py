"""Run matched single-thread contests and retain each raw summary under runs/."""
import argparse
import concurrent.futures
import csv
import json
import math
import secrets
import statistics
import subprocess
import time
from pathlib import Path


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def read_game(path, r, seed, ticks):
    d = json.loads((path / "summary.json").read_text(encoding="utf8"))
    require((d["accounts"], d["threads"], d["ticks"], d["seed"], d["contest_round"])
            == (4000, 1, ticks, seed, r), path)
    m = d["contest_metrics"]
    for key, val in m["checks"].items():
        require(not any(val if isinstance(val, list) else [val]), (path, key, val))
    groups = m["groups"]
    expected = {f"A{i}": 200 if i <= 10 else 40 for i in range(1, r + 1)}
    expected["D"] = 4000 - sum(expected.values())
    require({k: v["count"] for k, v in groups.items()} == expected, path)
    rights = m["rights"]
    quota = expected["D"] * 3 // 5
    require(rights["opening"] == rights["closing"] == [quota] * 5, path)
    require(rights["eligible_ticks"] == [quota * (ticks-1)] * 5, path)
    for k, v in groups.items():
        require(v["start"] == 1200000 * expected[k], (path, k, "start"))
        require(v["initial_cash"] == 600000 * expected[k], (path, k, "cash"))
        require(v["opening_shares"] == [100 * expected[k]] * 5, (path, k, "shares"))
        require(v["pnl"] == v["marked"] - v["start"], (path, k, "pnl"))
        if k != "D":
            require(v["dividends"] == v["passive_dividends"] == 0, (path, k))
    require(d["trades"] > 0 and all(x["volume"] for x in m["stocks"]), path)
    if ticks >= 36000:
        require(min(rights["swaps"]) >= 2 * quota, path)
        require(groups["D"]["positive_dividends"] > 0 > groups["D"]["negative_dividends"], path)
    for v in groups.values():
        v["return"] = v["sum_account_return"] / v["count"]
        v["weighted"] = v["pnl"] / v["start"]
        v["trade_share"] = v["volume"] / (2 * sum(s["volume"] for s in m["stocks"]))
        v["cash_share"] = v["cash"] / sum(x["cash"] for x in groups.values())
        v["inventory_share"] = sum(v["closing_shares"]) / sum(
            sum(x["closing_shares"]) for x in groups.values())
    m["market"] = {
        "return": sum(v["sum_account_return"] for v in groups.values()) / 4000,
        "weighted": sum(v["pnl"] for v in groups.values()) / sum(v["start"] for v in groups.values()),
    }
    return m


def opening(m):
    rows = list(m["groups"].values())
    return [sum(x[k] for x in rows) for k in ("start", "initial_cash")] + [
        sum(x["opening_shares"][i] for x in rows) for i in range(5)]


def compare(m, control):
    require(opening(m) == opening(control), "opening assets differ")
    changes = []
    for a, b in zip(m["stocks"], control["stocks"], strict=True):
        changes.extend(abs(x/y - 1) for x, y in zip(a["close_path"], b["close_path"], strict=True)
                       if x and y)
    return statistics.mean(changes) if changes else None


def export(report, destination):
    """Small per-seed tables, excluding raw books and tick histories."""
    with destination.open("x", encoding="utf8", newline="") as f:
        writer = None
        for run, m in report["games"].items():
            books = m["stocks"]
            n = sum(x["book_samples"] for x in books)
            for name, g in m["groups"].items():
                row = dict(run=run, group=name, market=m["market"]["return"],
                           two_sided_ratio=sum(x["two_sided"] for x in books)/n if n else None,
                           spreads=[x["mean_spread_cents"] for x in books],
                           depth=[x["mean_thinner_depth"] for x in books],
                           swaps=m["rights"]["swaps"], **g)
                if writer is None:
                    writer = csv.DictWriter(f, fieldnames=list(row))
                    writer.writeheader()
                writer.writerow(row)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("round", type=int, choices=range(21))
    p.add_argument("out", type=Path)
    p.add_argument("--ticks", type=int, default=36000)
    p.add_argument("--jobs", type=int, default=1)
    p.add_argument("--exe", default="target/release/dividend-lab")
    s = p.add_mutually_exclusive_group(required=True)
    s.add_argument("--seeds", type=int, nargs="+")
    s.add_argument("--fresh", type=int)
    a = p.parse_args()
    seeds = a.seeds or [secrets.randbits(52) for _ in range(a.fresh)]
    require(len(set(seeds)) == len(seeds) > 0, seeds)
    a.out.mkdir(parents=True)
    (a.out / "seeds.json").write_text(json.dumps(seeds))
    start = time.monotonic()

    def run(pair):
        seed, r = pair
        path = a.out / f"{seed}-r{r}"
        cmd = [a.exe, "--contest-round", str(r), "--ticks", str(a.ticks), "--seed",
               str(seed), "--threads", "1", "--output", "market" if a.round > 10 else "summary",
               "--out", str(path)]
        with path.with_suffix(".log").open("wb") as log:
            subprocess.run(cmd, check=True, stdout=log, stderr=subprocess.STDOUT)
        return read_game(path, r, seed, a.ticks)

    pairs = [(seed, r) for seed in seeds for r in range(max(0, a.round-1), a.round+1)]
    with concurrent.futures.ThreadPoolExecutor(a.jobs) as pool:
        games = dict(zip(pairs, pool.map(run, pairs), strict=True))
    sample = [games[seed, a.round] for seed in seeds]
    means = {k: {field: statistics.mean((m["groups"] | {"market": m["market"]})[k][field]
                                        for m in sample) for field in ("return", "weighted")}
             for k in [*sample[0]["groups"], "market"]}
    report = dict(seconds=time.monotonic()-start, seeds=seeds, ticks=a.ticks,
                  jobs=a.jobs, round=a.round, means=means)
    if a.round:
        new = f"A{a.round}"
        report["path_changes"] = [compare(games[x, a.round], games[x, a.round-1]) for x in seeds]
        report["beats"] = all(math.isfinite(means[new][f]) and means[new][f] > means[k][f]
                              for k in means if k != new for f in means[new])
    print(json.dumps(report, indent=2))
    report["games"] = {f"{x}-r{r}": m for (x, r), m in games.items()}
    (a.out / "report.json").write_text(json.dumps(report, indent=2), encoding="utf8")
    export(report, a.out / "groups.csv")


if __name__ == "__main__":
    main()
