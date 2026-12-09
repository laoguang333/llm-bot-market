"""Extend the same V6 order books to independently stopped three-, four-, and five-wave paths."""

import gzip
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from acceptance_run import CODES, OUT, PANEL, ROOT, build, job
from retail_run import BIN

OLD = range(92101, 92113)
FRESH = range(92401, 92413)
DEST = ROOT / "docs/retail-waves"


def check(world, previous=None):
    idle, *arms = world["cases"]
    assert [(a["dose"], a["rounds"]) for a in arms] == [
        (d, n) for d in world["job"]["acceptance"]["five_waves"] for n in (3, 4, 5)
    ]
    for a in [idle, *arms]:
        b = a["bars"]
        assert (
            len(b) == 480 and len(a["episode"]) == 420 and b[:60] == idle["bars"][:60]
        )
        assert a["cohort"][0] == idle["cohort"][0]
        assert all(
            row[2] > 0
            and row[2] <= min(row[0], row[3]) <= max(row[0], row[3]) <= row[1]
            for row in b
        )
        for i, row in enumerate(b):
            dt = i - 60
            if not 0 <= dt < 50 * a["rounds"] or dt % 50 >= 30:
                assert row[9] == 0
            assert 0 <= row[9] <= row[4]
        assert a["held"] == sum(t[9] for t in b)
        assert all(
            sum(t[9] for t in b[i : i + 30]) <= a["dose"] for i in range(60, 310, 50)
        )
        assert sum(r[0] + r[1] for r in a["episode"]) <= a["cohort"][0]["flat"]
    for i in (0, 3):
        three, four, five = arms[i : i + 3]
        for end, other in [(210, three), (260, four)]:
            assert five["bars"][:end] == other["bars"][:end]
            assert five["episode"][: end - 60] == other["episode"][: end - 60]
    if previous:
        assert idle["bars"] == previous["cases"][0]["bars"]
        for old, current in zip(previous["cases"][1:], [arms[0], arms[3]], strict=True):
            assert current["bars"][:240] == old["bars"][:240]


def product(code, folder):
    scale = json.loads((OUT / "scale.json").read_text("utf8"))[code]
    shift = json.loads((ROOT / "docs/retail-v5/calibration.json").read_text("utf8"))[
        code
    ]["shift"]
    args = [
        BIN,
        ROOT / "models/retail-v5",
        code,
        ROOT / "models/retail-v3",
        "macd",
        PANEL,
    ]
    with subprocess.Popen(
        args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as engine:
        for seed in [*OLD, *FRESH]:
            params = job(
                seed,
                population=scale["population"],
                mixed=True,
                allocation="diverse",
                shift=shift,
                acceptance={"five_waves": scale["doses"]},
            )
            engine.stdin.write(json.dumps(params) + "\n")
            engine.stdin.flush()
            line = engine.stdout.readline()
            if not line:
                raise RuntimeError(
                    f"{code} seed {seed}, simulator exited {engine.wait()}"
                )
            d = json.loads(line)
            old_path = (
                ROOT
                / "runs/retail-acceptance-1"
                / f"{code}-{scale['population']}-{seed}.json.gz"
            )
            previous = None
            if seed in OLD and old_path.is_file():
                with gzip.open(old_path) as f:
                    previous = json.load(f)
            check(d, previous)
            with gzip.open(
                folder / f"{code}-{seed}.json.gz",
                "wt",
                encoding="utf8",
                compresslevel=1,
            ) as f:
                f.write(line)
        engine.stdin.close()
        if engine.wait():
            raise RuntimeError(f"{code} simulator exited {engine.returncode}")
    print(code, flush=True)


if __name__ == "__main__":
    budget = build()
    folder = Path(sys.argv[1])
    folder.mkdir(parents=True)
    with ThreadPoolExecutor(min(budget, len(CODES))) as pool:
        list(pool.map(lambda c: product(c, folder), CODES))
