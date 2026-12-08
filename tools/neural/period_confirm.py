"""Frozen follow-up. Test PP vs other products and switch off K-bar direction only."""

import gzip
import hashlib
import json
import subprocess
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from period_report import diff, estimate, net, strategy
from period_run import ACT, BIN, MODELS, PLAN, build


def run(code, seeds, out):
    p = subprocess.run(
        [BIN, MODELS, code, ACT, "confirm"],
        input="".join(f"{seed}\n" for seed in seeds),
        check=True,
        text=True,
        capture_output=True,
    )
    with gzip.open(out / f"{code}.jsonl.gz", "xt", encoding="utf8") as f:
        f.write(p.stdout)


def summarize(root):
    info = json.loads((root / "manifest.json").read_text("utf8"))
    data = defaultdict(dict)
    for code in PLAN["products"]:
        with gzip.open(root / f"{code}.jsonl.gz") as f:
            for line, seed in zip(f, info["seeds"], strict=True):
                key, paths = json.loads(line)
                assert seed == key and [x[0] for x in paths] == [
                    "calibrated",
                    "neutral",
                ]
                for mode, rows in paths:
                    assert [r["rule"] for r in rows] == ["breakout", "cross"]
                    for r in rows:
                        assert (
                            not r["whale_entry"]
                            and r["peak_lots"] <= 1
                            and not r["margin"]
                        )
                        data[mode + "/" + r["rule"]][code, seed] = r
    result = {
        "manifest": info,
        "stats": {k: strategy(v) for k, v in data.items()},
        "pairs": {},
    }
    for rule in ["breakout", "cross"]:
        for group in ["pp", "other", "all"]:

            def keep(code, scope=group):
                return scope == "all" or (code == "pp") == (scope == "pp")

            a, b = [
                {k: net(v) for k, v in data[mode + "/" + rule].items() if keep(k[0])}
                for mode in ["calibrated", "neutral"]
            ]
            result["pairs"][rule + "/" + group] = {
                "calibrated": estimate(a),
                "neutral": estimate(b),
                "delta": diff(a, b),
            }
    return result


def main(root):
    seeds = list(range(88001, 88065))
    budget = build()
    root.mkdir(parents=True)
    start = time.monotonic()
    with ThreadPoolExecutor(min(budget, 5)) as workers:
        pending = [workers.submit(run, c, seeds, root) for c in PLAN["products"]]
        for job in pending:
            job.result()
    info = {
        "seeds": seeds,
        "workers": min(budget, 5),
        "seconds": round(time.monotonic() - start, 2),
        "binary": hashlib.sha256(BIN.read_bytes()).hexdigest(),
    }
    (root / "manifest.json").write_text(json.dumps(info, indent=2) + "\n", "utf8")
    (root / "results.json").write_text(
        json.dumps(summarize(root), indent=2) + "\n", "utf8"
    )


if __name__ == "__main__":
    main(Path(sys.argv[1]))
