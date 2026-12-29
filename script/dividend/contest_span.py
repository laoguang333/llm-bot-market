"""Compare R10 and R20 on the original R10 seeds, outside acceptance."""
import argparse
import json
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .contest import compare, export, read_game
from .contest_charts import main as charts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--exe", default="target/release/dividend-lab")
    parser.add_argument("--jobs", type=int, default=10)
    parser.add_argument("--original", type=Path, help="已有第 10 轮 market 数据，按种子分目录")
    args = parser.parse_args()
    seeds = [2104553381306020, 4144075154882120, 1078409819444508, 727931682687084, 2364839336344028]
    args.root.mkdir(parents=True)

    def run(pair):
        seed, r = pair
        path = args.root / f"{seed}-r{r}"
        if r == 10 and args.original:
            shutil.copytree(args.original / str(seed), path)
        else:
            with path.with_suffix(".log").open("wb") as log:
                subprocess.run([args.exe, "--contest-round", str(r), "--seed", str(seed),
                                "--threads", "1", "--ticks", "36000", "--output", "market",
                                "--out", str(path)], stdout=log, stderr=subprocess.STDOUT, check=True)
        return read_game(path, r, seed, 36000)

    pairs = [(s, r) for s in seeds for r in (10, 20)]
    with ThreadPoolExecutor(args.jobs) as pool:
        games = {f"{s}-r{r}": m for (s, r), m in zip(pairs, pool.map(run, pairs), strict=True)}
    report = dict(seeds=seeds, baseline=10, round=20, ticks=36000, games=games,
                  path_changes=[compare(games[f"{s}-r20"], games[f"{s}-r10"]) for s in seeds])
    (args.root / "report.json").write_text(json.dumps(report), encoding="utf8")
    export(report, args.root / "groups.csv")
    charts([str(args.root)])


if __name__ == "__main__":
    main()
