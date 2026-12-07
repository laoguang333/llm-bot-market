"""Export causal main-contract snapshots; split at trading-day and session gaps."""

import hashlib
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from build_release import windows_build_budget

if os.name == "nt":
    windows_build_budget()
os.environ["OPENBLAS_NUM_THREADS"] = "1"
import duckdb
import numpy as np

SNAPSHOT = "causal-main-20261108-v1"
PRODUCTS = ("v", "l", "pp", "p", "bu")
SOURCE = Path("Z:/期货数据下载/futures.py")


def export(item):
    root, code = item
    path = root / f"{code}.parquet"
    if not path.exists():
        subprocess.run(
            [
                sys.executable,
                str(SOURCE),
                "--snapshot",
                SNAPSHOT,
                "ticks",
                code,
                "--from",
                "20260901",
                "--to",
                "20261030",
                "--output",
                str(path.resolve()),
            ],
            check=True,
        )
    with path.open("rb") as f:
        sha = hashlib.file_digest(f, "sha256").hexdigest()
    with duckdb.connect(config={"threads": 2}) as db:
        d = db.execute(
            """select day, contract, product, sequence,
            ((epoch(cast(time as time))::bigint+21600)%86400)*1000+millisecond ms,
            LastPrice last_px,Volume vol,BidPrice1 bid,AskPrice1 ask,BidVolume1 bq,AskVolume1 aq,
            source_crc32 crc from read_parquet(?) order by day, sequence""",
            [str(path)],
        ).fetchnumpy()
    if (
        set(d["product"]) != {code}
        or min(d["day"]) != 20260901
        or max(d["day"]) != 20261030
    ):
        raise ValueError(f"unexpected snapshot {path}")
    same = np.diff(d["day"]) == 0
    if np.any(same & (np.diff(d["sequence"]) <= 0)):
        raise ValueError("duplicate snapshot")
    valid = (
        (d["ask"] > d["bid"]) & (d["bid"] > 0) & (d["ask"] < 1e6) & (d["last_px"] > 0)
    )
    valid &= (d["bq"] > 0) & (d["aq"] > 0) & (d["vol"] >= 0)
    fit = (d["day"] < 20261001) & valid
    spread = d["ask"] - d["bid"]
    tick = float(np.min(spread[fit]))
    for field in ("last_px", "bid", "ask"):
        if not np.allclose(
            d[field][valid] / tick, np.rint(d[field][valid] / tick), rtol=0, atol=1e-6
        ):
            raise ValueError(f"inconsistent price step {code} {field}")
    gap = np.diff(d["ms"])
    paired = same & (gap > 0) & (gap <= 2000) & valid[:-1] & valid[1:]
    paired &= (d["contract"][1:] == d["contract"][:-1]) & (np.diff(d["vol"]) >= 0)
    # Each row includes only current and past information, not the next transition.
    segment = np.cumsum(np.r_[True, ~paired])
    rows = np.stack(
        [
            d["day"],
            segment,
            d["bid"] / tick,
            d["ask"] / tick,
            d["bq"],
            d["aq"],
            d["last_px"] / tick,
            d["vol"],
        ],
        axis=1,
    )
    np.save(root / f"{code}.npy", np.rint(rows[valid]).astype(np.int64))
    manifest = {
        "code": code,
        "sha256": sha,
        "snapshot": SNAPSHOT,
        "tick": tick,
        "rows": len(rows),
        "valid": int(valid.sum()),
        "pairs": int(paired.sum()),
        "train_one_tick": float(np.mean(spread[fit] == tick)),
        "files": [
            [int(d["day"][i]), d["contract"][i], int(d["crc"][i])]
            for i in np.flatnonzero(np.r_[True, ~same])
        ],
    }
    (root / f"{code}.json").write_text(json.dumps(manifest, indent=2) + "\n", "utf8")
    print(code, tick, len(rows), manifest["train_one_tick"], flush=True)


if __name__ == "__main__":
    root = Path(sys.argv[1])
    root.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(export, [(root, c) for c in PRODUCTS]))
