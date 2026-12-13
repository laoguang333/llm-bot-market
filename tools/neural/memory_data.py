"""Long native histories, with the same next-bar L1 targets as the short baseline."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

from flow_train import CODES, ROOT, SPLIT, duckdb, np, quotes, read_quotes
from memory_features import WARM, context
from plan_data import CLOCKS, grids, measured, samples, targets
from retail_data import PLAN, digest

EARLY = ROOT / "runs/plan-history-ticks"
DATA = ROOT / "runs/plan-memory-data"


def early_archive(code):
    path = EARLY / f"{code}.parquet"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                sys.executable,
                "Z:/期货数据下载/futures.py",
                "--snapshot",
                PLAN["snapshot"],
                "ticks",
                code,
                "--from",
                "20260101",
                "--to",
                "20260831",
                "--output",
                str(path.resolve()),
            ],
            check=True,
        )
    sha = digest(path)
    fit = ROOT / "models/retail-memory/fit.json"
    if fit.exists():
        expected = json.loads(fit.read_text("utf8"))
        assert sha == expected[code]["early_sha256"]
    return path, sha


class History:
    """Concatenate only completed 10-second closes, never labels across breaks."""

    def __init__(self):
        self.closes = []
        self.contract = None
        self.count = self.shift = 0

    def append(self, px, contract):
        if self.contract is not None and contract != self.contract:
            # Forward adjustment uses only the first available new price.
            self.shift = self.closes[-1][-1] - px[0]
        self.contract = contract
        offset = self.count
        self.closes.append(px[20::20] + self.shift)
        self.count += len(self.closes[-1])
        return offset


def collect(t, tick, rng, history, parts, tape=None):
    for ix in grids(t):
        raw = measured(t, ix, tick, rng)
        offset = history.append(raw[0], t["contract"][ix[0]])
        if tape is not None:
            tape.capture(raw, t["contract"][ix[0]], t["day"][ix[0]])
        for out, (h, n) in zip(parts, CLOCKS, strict=True):
            rows = samples(raw, h, n)
            if rows is None:
                continue
            x, p, sparse = rows
            # t is the last observed close. The first label starts just after it.
            spot = offset + np.arange(len(x)) + n * (h // 20) - 1
            out.append((x, p, sparse, np.full(len(x), t["day"][ix[0]]), spot))


def prepare(db, code, dest, outlook=False):
    early, sha = early_archive(code)
    current, latest = quotes(db, code)
    t = read_quotes(db, early)
    assert 20260101 <= t["day"].min() <= 20260110 and t["day"].max() == 20260831
    assert current["day"].min() == 20260901
    tick = json.loads((ROOT / "models/retail-plans/fit.json").read_text("utf8"))[code][
        "tick"
    ]
    rng = np.random.default_rng(883111)
    parts = [[] for _ in CLOCKS]
    history = History()
    tape = None
    if outlook:
        from outlook_data import Tape, supervision

        tape = Tape()
    for batch in (t, current):
        on = (batch["a"] > batch["b"]) & (batch["b"] > 0) & (batch["a"] < 1e6)
        for key in ("b", "a", "px"):
            z = batch[key][on] / tick
            assert np.allclose(z, np.rint(z), atol=1e-6, rtol=0)
        collect(batch, tick, rng, history, parts, tape)
    del batch, t, current
    close = np.concatenate(history.closes)
    if tape is not None:
        blocks = tape.arrays()
    info = []
    for group, (h, n) in zip(parts, CLOCKS, strict=True):
        x, p, sparse, day, spot = (np.concatenate(c) for c in zip(*group, strict=True))
        group.clear()
        k = h // 20
        extra, _ = context(close, k)
        valid = spot >= (WARM - 1) * k
        x, p, sparse, day, spot = (v[valid] for v in (x, p, sparse, day, spot))
        x = np.column_stack([np.pad(x, ((0, 0), (0, 24 - 4 * n))), extra[spot]])
        fit = day < SPLIT
        y, vol, side = targets(p, fit)
        assert np.isfinite(x).all() and np.abs(p).max() < 10_000_000
        assert fit.any() and (sparse & ~fit).any()
        aux = {}
        if tape is not None:
            assert np.array_equal(blocks[spot, 5], day)
            aux = supervision(blocks, close, extra, k, spot, SPLIT)
        np.savez(dest / f"{code}-{h}.npz", x=x, p=p, y=y, day=day, sparse=sparse, **aux)
        info.append(
            {
                "seconds": h // 2,
                "history": n,
                "train": int(fit.sum()),
                "test": int((~fit).sum()),
                "aligned_train": int((sparse & fit).sum()),
                "aligned_test": int((sparse & ~fit).sum()),
                "volume_bins": vol,
                "pressure_bins": side,
            }
        )
    meta = {
        "code": code,
        "tick": tick,
        "early_sha256": sha,
        "sha256": latest,
        "snapshot": PLAN["snapshot"],
        "warm": WARM,
        "heads": info,
    }
    (dest / f"{code}.json").write_text(json.dumps(meta, indent=2), "utf8")
    print(code, [(x["train"], x["test"], x["aligned_test"]) for x in info], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dest", type=Path, default=DATA)
    parser.add_argument("--codes", nargs="+", choices=CODES, default=CODES)
    parser.add_argument(
        "--outlook", action="store_true", help="Also prepare 3, 6 and 12-bar targets"
    )
    args = parser.parse_args()
    if args.outlook and args.dest == DATA:
        args.dest = ROOT / "runs/plan-outlook-data"
    args.dest.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(config={"threads": 3}) as connection:
        for product in args.codes:
            prepare(connection, product, args.dest, args.outlook)
