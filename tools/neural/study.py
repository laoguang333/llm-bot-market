"""Freeze sampling on validation sessions before scoring late October and paired impacts."""

import gzip
import hashlib
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from prepare import PRODUCTS, np, windows_build_budget

ROOT = Path(__file__).resolve().parents[2]
EXE = (
    ROOT
    / "target/release"
    / ("neural-market.exe" if os.name == "nt" else "neural-market")
)
KEYS = ("range", "volume", "depth", "spread", "mid_moves", "rv")
STYLES = {
    "neural": {},
    "batch10": {"cadence": 10},
    "visible": {"visible_only": True},
    "no_private": {"public_only": True},
    "blind": {"blind": True},
}


def real(r):
    i = np.arange(0, len(r) - 600, 600)
    i = i[r[i, 1] == r[i + 600, 1]]
    w = r[i[:, None] + np.arange(601)]
    dm = np.diff((w[:, :, 2] + w[:, :, 3]) / 2, axis=1)
    return {
        "range": float(np.ptp(w[:, :, 6], axis=1).mean()),
        "volume": float((w[:, -1, 7] - w[:, 0, 7]).mean()),
        "depth": float(w[:, :-1, 4:6].mean()),
        "spread": float((w[:, :-1, 3] - w[:, :-1, 2]).mean()),
        "mid_moves": float(np.mean(dm != 0)),
        "rv": float(np.sqrt((dm**2).sum(axis=1)).mean()),
        "windows": len(i),
    }


def batch(root, code, jobs):
    s = "".join(json.dumps(j) + "\n" for j in jobs)
    p = subprocess.run(
        [EXE, root, code], input=s, text=True, capture_output=True, check=False
    )
    if p.returncode:
        raise RuntimeError(p.stderr)
    rows = [json.loads(line) for line in p.stdout.splitlines()]
    for j, row in zip(jobs, rows, strict=True):
        assert all(
            row[k] == v or (k == "temperature" and abs(row[k] - v) < 1e-5)
            for k, v in j.items()
        )
    return rows


def avg(rows):
    return {
        k: float(np.mean([r[k] for r in rows]))
        for k in KEYS + ("clipped", "refills", "snap_range")
    }


def interval(vals):
    x = np.array(vals)
    h = 1.96 * x.std(ddof=1) / len(x) ** 0.5
    return [round(float(v), 4) for v in (x.mean(), x.mean() - h, x.mean() + h)]


def experiment(code, root, out):
    r = np.load(root / f"{code}.npy")
    train = real(r[r[:, 0] < 20261001])
    val = real(r[(r[:, 0] >= 20261001) & (r[:, 0] <= 20261016)])
    calibration = []
    for temp in [0.85, 0.925, 1.0, 1.075, 1.15, 1.225]:
        rows = batch(
            root,
            code,
            [
                {"seed": s, "target": 0, "active": False, "temperature": temp}
                for s in range(61001, 61033)
            ],
        )
        summary = avg(rows)
        score = float(np.mean([abs(np.log(summary[k] / val[k])) for k in KEYS]))
        calibration.append({"temp": temp, "metrics": summary, "score": score})
    temp = min(calibration, key=lambda x: x["score"])["temp"]
    test = real(r[r[:, 0] > 20261016])
    # Target is relative to TRAINING window volume. No generated, future or
    # test volume enters the bot. Every intervention has a same-endowment idle.
    jobs = []
    for s in range(62001, 62097):
        for mode, options in STYLES.items():
            for rate in [5, 15, 30] if mode == "neural" else [15]:
                for sign in (1, -1):
                    for active in (False, True):
                        jobs.append(
                            dict(
                                seed=s,
                                target=sign * round(train["volume"] * rate / 100),
                                active=active,
                                temperature=temp,
                                **options,
                                trace=(mode == "neural" and rate == 15 and s == 62001),
                            )
                        )
    rows = batch(root, code, jobs)
    with gzip.open(out / f"{code}.jsonl.gz", "wt", encoding="utf8") as f:
        for row in rows:
            f.write(json.dumps(row, separators=(",", ":")) + "\n")
    groups = {}
    examples = []
    for i in range(0, len(rows), 2):
        a, b = rows[i : i + 2]
        assert (
            not a["active"]
            and b["active"]
            and a["arrival"] == b["arrival"]
            and a["net"] == 0
        )
        assert 0 <= b["net"] / b["target"] <= 1
        mode = next(
            (
                k
                for k, v in STYLES.items()
                if v and all(b[name] == x for name, x in v.items())
            ),
            "neural",
        )
        key = (mode, b["target"])
        groups.setdefault(key, []).append((a, b))
        if b["trace"]:
            examples.extend([a, b])
    summary = []
    for (mode, q), pairs in groups.items():
        idle = avg([a for a, b in pairs])
        active = avg([b for a, b in pairs])
        diffs = {
            k: interval(
                [
                    (b[k] - a[k]) * (np.sign(q) if k in ("close", "after") else 1)
                    for a, b in pairs
                ]
            )
            for k in ("range", "volume", "rv", "close", "after", "snap_range")
        }
        summary.append(
            {
                "mode": mode,
                "target": q,
                "rate": round(100 * abs(q) / train["volume"]),
                "idle": idle,
                "active": active,
                "delta": diffs,
                "fill": float(np.mean([b["net"] / q for a, b in pairs])),
                "complete": sum(b["net"] == q for a, b in pairs),
                "slip": interval(
                    [b["slip"] for a, b in pairs if b["slip"] is not None]
                ),
            }
        )
    (out / f"{code}.example.json").write_text(
        json.dumps(examples, separators=(",", ":")), "utf8"
    )
    result = {
        "train": train,
        "validation": val,
        "test": test,
        "calibration": calibration,
        "temp": temp,
        "arms": summary,
        "jobs": len(jobs),
        "fit": json.loads((root / f"{code}.fit.json").read_text("utf8")),
        "models": {
            f.name: hashlib.sha256(f.read_bytes()).hexdigest()
            for f in [
                root / f"{code}.{suffix}"
                for suffix in ("model.json", "bin", "private.bin")
            ]
        },
    }
    print(code, temp, len(jobs), flush=True)
    return code, result


if __name__ == "__main__":
    root, out = map(Path, sys.argv[1:3])
    out.mkdir(parents=True, exist_ok=False)
    workers = min(
        len(PRODUCTS),
        windows_build_budget() if os.name == "nt" else (os.cpu_count() or 1),
    )
    start = time.perf_counter()
    with ThreadPoolExecutor(workers) as pool:
        results = dict(pool.map(lambda c: experiment(c, root, out), PRODUCTS))
    report = {
        "products": results,
        "workers": workers,
        "seconds": round(time.perf_counter() - start, 2),
        "validation_seeds": [61001, 61032],
        "evaluation_seeds": [62001, 62096],
    }
    (out / "summary.json").write_text(json.dumps(report, indent=2) + "\n", "utf8")
    print(report["seconds"], flush=True)
