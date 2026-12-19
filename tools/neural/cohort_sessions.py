"""Training-only, volume-only reference tapes for common participation.

The product, contract and adjacent minute labels come from the same causal
snapshot as the benchmark. Skip the first bar of a segment like activity_data
does. Keep full segments for a random-phase market as well as hour starts.
"""

import argparse
import json
import os
from pathlib import Path

import numpy as np
from cohort_book import BOOK
from historical import CODES, SPLIT, load_tape
from retail_run import windows_build_budget


def slices(tape):
    _, starts, size = np.unique(tape.segment, return_index=True, return_counts=True)
    segments = []
    for s, n in zip(starts, size, strict=True):
        if n < 61:
            continue
        block = slice(s + 1, s + n)
        assert (tape.day[block] == tape.day[s]).all()
        assert (tape.contract[block] == tape.contract[s]).all()
        assert (np.diff(tape.minute[block]) == 1).all()
        volume = tape.raw[block, 4]
        assert (volume >= 0).all() and (volume < 100_000_000).all()
        segments.append(
            {
                "day": int(tape.day[s]),
                "contract": str(tape.contract[s]),
                "minute": int(tape.minute[s + 1]),
                "volume": volume.tolist(),
            }
        )
    return segments


def build_sessions(book, code):
    tape = load_tape(code, 20260101, SPLIT - 1)
    assert (tape.day < SPLIT).all()
    segments = slices(tape)
    profile = {"code": code, "split": SPLIT, "sha256": tape.sha, "segments": segments}
    path = book / f"{code}.sessions.json"
    book.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(profile, separators=(",", ":")), "utf8", newline="\n")
    print(
        code,
        len(segments),
        sum(len(s["volume"]) // 60 for s in segments),
        "hours",
        segments[0]["contract"],
        max(s["day"] for s in segments),
        flush=True,
    )


if __name__ == "__main__":
    if os.name == "nt":
        windows_build_budget()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--book", type=Path, default=BOOK)
    p.add_argument("--codes", nargs="+", choices=CODES, default=CODES)
    args = p.parse_args()
    for product in args.codes:
        build_sessions(args.book, product)
