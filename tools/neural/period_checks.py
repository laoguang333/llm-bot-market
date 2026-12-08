"""Independent mechanism checks and single-thread speed summaries for v4."""

import gzip
import json
import sys
from collections import defaultdict
from pathlib import Path
from statistics import median

from period_report import diff, estimate, market, net, series, strategy
from period_run import PLAN


def read(root, info):
    for c in info["codes"]:
        for s in info["seeds"]:
            with gzip.open(root / f"{c}-{s}.json.gz") as f:
                d = json.load(f)
                assert d["seed"] == s
                yield (c, s), d


def diagnosis(root, info):
    assert (
        info["seeds"] == list(range(87001, 87025)) and info["codes"] == PLAN["products"]
    )
    data = defaultdict(dict)
    rules = defaultdict(dict)
    for key, d in read(root, info):
        assert [m["regime"] for m in d["modes"]] == [
            "base",
            "take_near",
            "mid_near",
            "local",
            "hard",
            "stop_near",
            "stop_slice",
        ]
        for m in d["modes"]:
            name = m["regime"]
            h = m["bars"]
            assert h[0][0] == d["start"] and len(h) == 480
            last = d["start"]
            for b in h:
                assert b[0] == last and b[4] == sum(b[7:11]) and b[11] == 0
                assert b[5] <= b[9] and b[6] <= b[10]
                last = b[3]
            data[name][key] = market(h, PLAN["unit"][key[0]])
            expected = (
                []
                if name in ("hard", "stop_slice", "stop_near")
                else ["grid", "short_grid", "touch_grid"]
            )
            assert [r["rule"] for r in m["trials"]] == expected
            for r in m["trials"]:
                assert 0 <= r["far_passive"] <= r["passive"] <= r["volume"]
                assert r["peak_lots"] <= 15 and abs(r["residual"]) <= r["peak_lots"]
                rules[name + "/" + r["rule"]][key] = r
    markets = {
        n: {k: estimate(series(t, k)) for k in next(iter(t.values())) if k != "at2000"}
        for n, t in data.items()
    }
    pnl = {n: {k: net(v) for k, v in t.items()} for n, t in rules.items()}
    return {
        "manifest": info,
        "markets": markets,
        "grid": {n: strategy(t) for n, t in rules.items()},
        "effects": {n: diff(t, pnl["base/" + n.split("/")[1]]) for n, t in pnl.items()},
        "risk": {
            n: diff(series(data[n], "run"), series(data["hard"], "run"))
            for n in ["stop_slice", "stop_near"]
        },
    }


def speed(root, info):
    assert info["seeds"] == PLAN["performance"] and info["workers"] == 1
    trials = [d for _, d in read(root, info)]

    def md(x):
        return round(median(x), 7)

    def labs(i):
        return [t["rows"][i] for t in trials]

    detail = labs(1)
    timings = {}
    for i in range(len(trials[0]["rows"])):
        rows = labs(i)
        key = rows[0]
        assert all(
            (x["scaled"], x["n"], x["days"]) == (key["scaled"], key["n"], key["days"])
            for x in rows
        )
        label = (
            "profile"
            if key["profile"]["enabled"]
            else ("scaled" if key["scaled"] else "ordinary") + str(key["n"])
        )
        timings[label] = {
            "days": key["days"],
            "seconds": md(x["elapsed"] for x in rows),
            "first_day": md(x["laps"][0] for x in rows),
            "opportunities": md(x["calls"] for x in rows),
            "per_second": md(x["calls"] / x["elapsed"] for x in rows),
        }
    return {
        "manifest": info,
        "trials": trials,
        "summary": timings,
        "policy_per_second": md(1e6 / x["policy"] for x in trials),
        "features_us": md(x["features"] * 10 for x in trials),
        "month": md(x["laps"][1] for x in labs(0)),
        "percent": {
            k: md(1e-7 * x["profile"][k] / x["elapsed"] for x in detail)
            for k in ["policy", "matching", "public"]
        },
    }


if __name__ == "__main__":
    root = Path(sys.argv[1])
    info = json.loads((root / "manifest.json").read_text("utf8"))
    f = {"diagnose": diagnosis, "bench": speed}[info["phase"]]
    (root / "results.json").write_text(
        json.dumps(f(root, info), indent=2) + "\n", "utf8"
    )
