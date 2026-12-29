"""Check committed contest results, optionally replay from a release binary."""
import argparse
import csv
import math
from pathlib import Path
from statistics import mean
import subprocess
import sys

ROOT = Path("docs/dividend/research")


def rows(path):
    with path.open(encoding="utf8", newline="") as stream:
        return list(csv.DictReader(stream))


def check(condition, detail):
    if not condition:
        raise ValueError(detail)


def compare(reference, actual):
    check(len(reference) == len(actual), "row count")
    for x, y in zip(reference, actual, strict=True):
        for key, value in x.items():
            if value != y[key]:
                check(math.isclose(float(value), float(y[key]), rel_tol=1e-12, abs_tol=1e-12),
                      (x["run"], x["group"], key, value, y[key]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", nargs="+", type=int, choices=range(21),
                        default=[i for i in range(21) if (ROOT / f"aris-r{i}.csv").exists()])
    parser.add_argument("--replay", type=Path, help="new directory under runs for full replays")
    parser.add_argument("--jobs", type=int, default=5)
    parser.add_argument("--exe", default="target/release/dividend-lab")
    args = parser.parse_args()
    if args.replay:
        args.replay.mkdir(parents=True)
    seen = set()
    for r in args.rounds:
        data = rows(ROOT / f"aris-r{r}.csv")
        seeds = sorted({x["run"].split("-")[0] for x in data})
        check(len(seeds) == 5 and not seen.intersection(seeds), (r, seeds))
        seen.update(seeds)
        groups = ["D"] + [f"A{i}" for i in range(1, r+1)]
        returns = {key: [] for key in groups + ["market"]}
        for seed in seeds:
            for j in range(max(0, r-1), r+1):
                run = f"{seed}-r{j}"
                game = [x for x in data if x["run"] == run]
                check(sorted(x["group"] for x in game) == sorted(groups[:j+1]), run)
                check(sum(int(x["count"]) for x in game) == 4000, run)
                check(sum(int(x["start"]) for x in game) == 4800000000, run)
                check(sum(int(x["volume"]) for x in game) ==
                      2 * sum(int(x["taker_volume"]) for x in game), run)
                market = sum(int(x["pnl"]) for x in game) / 4800000000
                for x in game:
                    key = x["group"]
                    check(int(x["start"]) == 1200000 * int(x["count"]), run)
                    check(int(x["marked"]) - int(x["passive"]) == int(x["excess"]), run)
                    check(int(x["marked"]) - int(x["start"]) == int(x["pnl"]), run)
                    check(key == "D" or int(x["dividends"]) == 0, run)
                    ret = int(x["pnl"]) / int(x["start"])
                    check(abs(ret - float(x["return"])) < 1e-12, run)
                    check(abs(market - float(x["market"])) < 1e-12, run)
                    if j == r:
                        returns[key].append(ret)
                if j == r:
                    returns["market"].append(market)
        averages = {k: mean(v) for k, v in returns.items()}
        newest = groups[-1]
        if r:
            check(averages[newest] > max(v for k, v in averages.items() if k != newest), r)
        print(f"R{r} {newest} {averages[newest]:.4%} market {averages['market']:.4%}", flush=True)
        if args.replay:
            out = args.replay / f"r{r}"
            # Preserve the original seed order in the CSV.
            ordered = dict.fromkeys(x["run"].split("-")[0] for x in data)
            subprocess.run([sys.executable, "-B", "-m", "script.dividend.contest", str(r),
                            str(out), "--jobs", str(args.jobs), "--exe", args.exe,
                            "--ticks", "36000", "--seeds", *ordered], check=True)
            compare(data, rows(out / "groups.csv"))


if __name__ == "__main__":
    main()
