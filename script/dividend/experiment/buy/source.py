"""Prepare reconciled prices, book changes and reference tapes for paired audits."""

import argparse
import json

import numpy as np

from script.dividend.experiment.buy.runs import ORIGINAL, SEEDS, WORK, folder, reference
from script.dividend.analysis.liquidity import (
    EVENT,
    ROOT,
    aggregate,
    reconcile,
    require,
    roles,
    stock_rows,
)
from script.dividend.analysis.macd_tape import BAR, NAMES, read_match, read_tape
from script.dividend.experiment.sell.results import digest, read
from script.dividend.experiment.sell.study import reference as compact


def ledgers(seed):
    return ROOT / "formation" if seed == ORIGINAL else folder(seed)


def prepare(seed):
    base = folder(seed)
    base.mkdir(exist_ok=True, parents=True)
    ready = base / "ready.json"
    src = ROOT / "official" if seed == ORIGINAL else base / "source"
    summary = read(src / "summary.json")
    require(summary["seed"] == seed and summary["accounts"] == 807, "not this match")
    if ready.is_file():
        check(seed)
        return
    if seed == ORIGINAL:
        tape = read_tape(src)
    else:
        manifest = read(base / "source.manifest.json")
        require(digest(WORK / "baseline.exe") == manifest["binary"], "source binary")
        tape = read_match(src, seed)
        audit = summary["liquidity_audit"]
        groups, lut = roles(src)
        require(audit["format"] == 1 and len(audit["counts"]) == 5, "book format")
        for (s, expected), counts in zip(
            stock_rows(src, len(lut) // BAR), audit["counts"], strict=True
        ):
            ev = np.memmap(src / f"events-{s}.bin", dtype=EVENT, mode="r")
            makers = np.memmap(src / f"makers-{s}.bin", dtype="<u4", mode="r")
            require(
                counts == {"events": len(ev), "fills": len(makers)}, "missing event"
            )
            data, receipts = aggregate(ev, makers, lut, len(groups))
            reconcile(data, receipts, expected)
            np.savez(base / f"{s}.npz", **data, groups=groups)
            print(seed, s, len(makers), flush=True)
        compact(reference(seed), src, summary["trades"])
    np.save(base / "tape.npy", tape)
    paths = [base / "tape.npy", src / "summary.json", src / "bars.json"]
    paths.extend(reference(seed) / f"{s}.bin" for s in NAMES)
    paths.extend(ledgers(seed) / f"{s}.npz" for s in NAMES)
    ready.write_text(
        json.dumps(
            {"seed": seed, "files": {str(f): digest(f) for f in paths}}, indent=2
        ),
        encoding="utf8",
    )
    print(seed, "ready", summary["trades"], flush=True)


def check(seed):
    from pathlib import Path

    manifest = read(folder(seed) / "ready.json")
    require(
        manifest["seed"] == seed
        and all(digest(Path(p)) == h for p, h in manifest["files"].items()),
        "input changed",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("seeds", type=int, choices=SEEDS, nargs="+")
    for seed in parser.parse_args().seeds:
        prepare(seed)
