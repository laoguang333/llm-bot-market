"""Frozen-model long runs and a separate earlier historical reference."""

import json
import subprocess
import sys
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from activity_data import SOURCE, digest, duckdb, np, windows
from activity_report import quality
from activity_run import BIN, DIRECTION, MODELS, NEW, PLAN, ROOT, build, hashes

CFG = tomllib.loads((ROOT / "docs/retail-v3-validation.toml").read_text("utf8"))


def simulate(product, dest):
    a, b = CFG["seeds"]
    n = 60 * CFG["blocks"]
    requests = [
        {"seed": i, "mode": m, "observe": n}
        for i in range(a, b + 1)
        for m in CFG["modes"]
    ]
    output = []
    for j in range(0, len(requests), 8):
        jobs = requests[j : j + 8]
        proc = subprocess.run(
            [BIN, MODELS, product, NEW],
            input="".join(json.dumps(r) + "\n" for r in jobs),
            text=True,
            capture_output=True,
            check=True,
        )
        for req, line in zip(jobs, proc.stdout.splitlines(), strict=True):
            echoed, rows = json.loads(line)
            assert len(rows) == n and all(echoed[k] == v for k, v in req.items())
            output.append(rows)
    raw = np.array(output).reshape(b - a + 1, len(CFG["modes"]), CFG["blocks"], 60, 7)
    np.savez_compressed(dest / f"{product}.npz", data=raw)


def events(blocks):
    n = CFG["lookback"]
    threshold = CFG["threshold"]
    o, h, l, c, v = blocks.transpose(2, 0, 1)
    amp = h - l

    def average(x):
        return np.lib.stride_tricks.sliding_window_view(x, n, axis=1).mean(axis=2)

    r, vv = average(amp), average(v)
    large = (np.abs(c - o)[:, n:-n] >= threshold * r[:, : -n - 1]) & (
        v[:, n:-n] >= threshold * vv[:, : -n - 1]
    )
    large &= (r[:, : -n - 1] > 0) & (vv[:, : -n - 1] > 0)
    ok = large.any(axis=1)
    i = np.flatnonzero(ok)
    t = large[ok].argmax(1) + n

    def lift(a):
        denominator = a[i, t - n]
        assert (denominator > 0).all()
        return float(np.median(a[i, t + 1] / denominator))

    out = {"n": len(blocks), "events": len(i), "freq": float(ok.mean())}
    if len(i):
        signed = (c[i, t + n] - c[i, t]) * np.sign(c[i, t] - o[i, t])
        direction = np.sign(c[i, t] - o[i, t])
        out.update(
            first=float(np.mean(direction * (c[i, t + 1] - c[i, t]) / r[i, t - n])),
            after_first=float(np.mean(direction * (c[i, t + n] - c[i, t + 1]) > 0)),
            tenth=float(np.mean(signed / r[i, t - n])),
            body=float(np.median(abs(c[i, t] - o[i, t]) / r[i, t - n])),
        )
        out.update(
            volume_ratio=lift(vv),
            range_ratio=lift(r),
            continuation=float((signed > 0).mean()),
            flat=float((signed == 0).mean()),
        )
    return out


def summary(dest, features):
    products = {}
    for code in PLAN["products"]:
        path = SOURCE / f"{code}.parquet"
        expected = json.loads((MODELS / f"{code}.fit.json").read_text())["data"]
        assert digest(path) == expected["sha256"]
        with duckdb.connect(config={"threads": 3}) as q:
            hist = q.execute(
                """select day,minute,contract,decision_day,raw_high,raw_low,raw_close,volume_source
                from read_parquet(?) where day between ? and ? order by day,minute""",
                [str(path), CFG["historical_first"], CFG["historical_last"]],
            ).fetchnumpy()
        assert (hist["day"] > hist["decision_day"]).all()
        raw = np.load(dest / f"{code}.npz")["data"]
        samples = {
            "real_2021": windows(hist, CFG["historical_first"] - 1)[0],
            "real_2026": np.load(features / f"{code}.npz")["windows"],
        }
        result = {}
        for idx, name in enumerate(CFG["modes"]):
            samples[name] = raw[:, idx, :, :, :5].reshape(-1, 60, 5)
        for name, blocks in samples.items():
            rows = [quality(z) for z in blocks]
            stats = {k: float(np.mean([r[k] for r in rows])) for k in PLAN["quality"]}
            stats.update(events(blocks))
            if not name.startswith("real"):
                x = raw[:, CFG["modes"].index(name)]
                stats.update(
                    rates=x[:, :, :, 5].mean(axis=(0, 2)).tolist(),
                    oi=x[:, :, -1, 6].mean(axis=0).tolist(),
                    zero_minutes=int((x[:, :, :, 4] == 0).sum()),
                    abs_change=float(np.mean(np.abs(x[:, -1, -1, 3] - x[:, 0, 0, 0]))),
                )
            result[name] = stats
        products[code] = result
    overall = {}
    for name in products["v"]:
        by = [p[name] for p in products.values()]
        overall[name] = {}
        for k in by[0]:
            if k in ["n", "events", "zero_minutes"]:
                overall[name][k] = sum(r[k] for r in by)
            elif all(k in r for r in by):
                overall[name][k] = np.mean([r[k] for r in by], axis=0).round(6).tolist()
    return {"summary": overall, "products": products}


def main(dest, features):
    if not (dest / "run.json").exists():
        dest.mkdir(parents=True, exist_ok=False)
        workers = min(build(), 5)
        start = time.perf_counter()
        with ThreadPoolExecutor(workers) as pool:
            list(pool.map(lambda c: simulate(c, dest), PLAN["products"]))
        meta = {
            "plan": CFG,
            "workers": workers,
            "seconds": round(time.perf_counter() - start, 2),
            "models": hashes(CFG == DIRECTION),
        }
        (dest / "run.json").write_text(json.dumps(meta, indent=2) + "\n", "utf8")
    meta = json.loads((dest / "run.json").read_text("utf8"))
    assert meta["plan"] == CFG and meta["models"] == hashes(CFG == DIRECTION)
    report = summary(dest, features)
    report["meta"] = meta
    (dest / "summary.json").write_text(
        json.dumps(report, allow_nan=False, indent=2) + "\n", "utf8"
    )
    print(meta["seconds"], report["summary"]["flow"])


if __name__ == "__main__":
    if sys.argv[3:] == ["direction"]:
        CFG = DIRECTION
    main(*map(Path, sys.argv[1:3]))
