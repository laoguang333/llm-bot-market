"""Reproduce a single JSON experiment or export an offline paired round-trip viewer."""

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from activity_run import (
    PLAN,
    ROOT,
    build,
    hashes,
    os,
    read,
    simulate,
    windows_build_budget,
)

ARMS = ["peg_joint", "exact_joint", "4", "8", "16", "-1"]


def arm(task):
    if task["joint"]:
        return "peg_joint" if task["peg"] else "exact_joint"
    return "peg" if task["peg"] else str(task["band"])


def compact(r):
    t = r["trace"]
    return [r[k] for k in ("o", "h", "l", "c", "v", "whale")] + [
        t[k] for k in ("min_fill", "max_fill", "passive", "rate")
    ]


def reproduce(source, workers):
    meta = json.loads((source / "run.json").read_text("utf8"))
    assert meta["models"] == hashes(meta["stage"] == "final") and meta["stage"] in (
        "replication",
        "final",
    )
    mode = meta.get("final", {}).get("mode", "flow")
    jobs = {code: [] for code in PLAN["products"]}
    for code, j, pre, results in read(source):
        if j["mode"] != mode:
            continue
        grid = []
        reference = {}
        for g, r in zip(j["grid"], results, strict=True):
            if g["qty"] == 300 and g["minutes"] == 30 and arm(g) in ARMS:
                grid.append(dict(g, path=True))
                reference[arm(g)] = r
        assert len(grid) == len(ARMS)
        jobs[code].append(
            ({"seed": j["seed"], "mode": mode, "grid": grid}, reference, pre)
        )
    data = {}

    def replay(code):
        output = {}
        for start in range(0, len(jobs[code]), 4):
            block = jobs[code][start : start + 4]
            lines = simulate(code, [x[0] for x in block])
            for (_, results, before), line in zip(block, lines, strict=True):
                req, pre, paths = json.loads(line)
                assert pre == before
                record = {}
                for task, r in zip(req["grid"], paths, strict=True):
                    bars = r.pop("bars")
                    assert r == results[arm(task)]
                    assert all(x["whale"] == 0 for x in bars[30:45])
                    assert all(
                        x["v"]
                        == sum(x["open"])
                        + sum(x["close"])
                        + abs(x["whale"])
                        - x["trace"]["passive"]
                        for x in bars
                    )
                    assert sum(x["whale"] for x in bars[:30]) == r["entry"]["lots"]
                    assert sum(x["whale"] for x in bars) == r["residual"]
                    record[arm(task)] = [compact(x) for x in bars]
                output[req["seed"]] = record
        assert len(output) == 64
        print(code, len(output), flush=True)
        return code, output

    with ThreadPoolExecutor(workers) as pool:
        data.update(pool.map(replay, PLAN["products"]))
    (source / "paths.json").write_text(json.dumps(data, separators=(",", ":")), "utf8")


def export(source, dest):
    paths = (source / "paths.json").read_text("utf8")
    results = json.loads((source / "summary.json").read_text("utf8"))
    mode = results["meta"].get("final", {}).get("mode", "flow")
    grid = [r for r in results["cells"] if r["mode"] == mode and r["band"] != "peg"]
    html = Path(__file__).with_suffix(".html").read_text("utf8")
    dest.mkdir(exist_ok=True, parents=True)
    (dest / "lab.html").write_text(
        html.replace("/*PATHS*/", paths).replace(
            "/*GRID*/", json.dumps(grid, separators=(",", ":"))
        ),
        "utf8",
    )


if __name__ == "__main__":
    if os.name == "nt":
        windows_build_budget()
    if sys.argv[1] == "generate":
        reproduce(Path(sys.argv[2]), min(5, build()))
    elif sys.argv[1] == "export":
        export(Path(sys.argv[2]), ROOT / "docs/retail-v3")
    else:
        build()
        code, mode, seed, dest = sys.argv[1:5]
        req = {"mode": mode, "seed": int(seed)}
        if len(sys.argv) > 5:
            req["grid"] = [dict(json.loads(sys.argv[5]), path=True)]
        line = simulate(code, [req])[0]
        with Path(dest).open("x", encoding="utf8") as f:
            f.write(line + "\n")
