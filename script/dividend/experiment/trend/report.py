"""Verify recorded forks, compare the registered arms and export the three-panel workbench."""

import argparse
import csv
import hashlib
import itertools
import json
import re
from pathlib import Path

from ..wave.board import Board
from ..wave.measure import measure, write
from ..wave.run import ROOT
from ..wave.summary import groups
from ..wave.viewer import replay_assets
from .analysis import (
    KEY,
    PATH,
    POINT,
    aligned,
    contrasts,
    describe,
    enriched,
    joint,
    primary,
)
from .plan import DAYS, KINDS, QUOTA, RUN, SEEDS, WAIT, arms, identity, opportunities

DEST = Path("docs/dividend/research/wave/trend")
EXPECTED = set(
    itertools.product(("against", "with"), ("small", "large"), ("pause", "fixed"))
)
FIELDS = [
    "n",
    "seed",
    "stock",
    "at",
    "price",
    "kind",
    "horizon",
    "trend",
    "ret",
    "recent",
    "along120",
    "tail",
    "phase",
    "volume",
    "recent_flow",
    "pressure",
    "peers",
    "side",
    "direction",
    "cap",
    "size",
    "slope",
    "pace",
    "qty60",
    "mid60",
    "base_mid60",
    "effort",
    *PATH,
    "orders",
    "fills",
    "entry",
    "exit",
    "exit_qty",
    "start_mark",
    "mark",
    "inventory",
    "slippage",
    "against_funds",
    "active_same",
    "active_other",
    "base_half",
    "native",
    "close",
    "drawdown",
    "eff",
]
CASE = (
    "n",
    "seed",
    "stock",
    "at",
    "price",
    "kind",
    "trend",
    "ret",
    "recent",
    "tail",
    "volume",
)
RESULT = (
    "qty",
    "qty60",
    "mid60",
    "smooth",
    "steps",
    "native_smooth",
    "stop",
    "early",
    "late",
    "delta_late",
    "half",
    "both",
    "continuous600",
    "carry",
    "turn",
    "natural_half",
    "net",
    "fees",
    "exit_qty",
    "cash",
    "absolute",
    "excess",
    "flow",
    "base_flow",
)


def check(base, n, seed):
    identity(base, n)
    info = json.loads((base / RUN[n] / "verified.json").read_text())
    trial = json.loads((base / RUN[n] / "plan.json").read_text())["experiment"]
    if (
        info["seed"],
        info["accounts"],
        info["through"],
        trial["arms"],
        trial["wait"],
    ) != (seed, n + 7, DAYS[n] * 1200 - 121, arms(n), WAIT):
        raise ValueError("Wrong trial identity or treatments")
    _, chosen = opportunities(n, seed)
    with (base / (RUN[n] + ".csv")).open(encoding="utf8", newline="") as f:
        saved = list(csv.DictReader(f))
    if saved != [{k: str(v) for k, v in r.items()} for r in chosen]:
        raise ValueError(f"Trend labels or selected opportunities changed for {seed}")
    last = {}
    for at, stock, _ in trial["cases"]:
        clock = at // 1200 * 1080 + at % 1200
        if at < 12000 or clock - last.get(stock, 0) < 300 + WAIT:
            raise ValueError("Overlapping, or too early")
        last[stock] = clock
    return info


def read_seed(n, seed, board):
    base = ROOT / str(n) / str(seed)
    info = check(base, n, seed)
    rows = []
    for r in measure(base, RUN[n], board, midpoint=True):
        for k in ("history", "path", "base_path"):
            del r[k]
        rows.append(enriched(r))
    aligned(rows, EXPECTED)
    if len(rows) != 8 * info["cases"] or any(
        sum(r["kind"] == k for r in rows) > 8 * QUOTA[n] for k in KINDS
    ):
        raise ValueError("Unexpected opportunity count")
    return rows


def prior():
    with (DEST.parent / "paired.csv").open(encoding="utf-8-sig") as f:
        rows = [enriched(r) for r in csv.DictReader(f) if r["kind"] in KINDS]
    for (n,), sub in groups(rows, ["n"]).items():
        plans = [("large", "pause")] + ([("small", "fixed")] if n == 800 else [])
        aligned(sub, {(side, *p) for side in ("against", "with") for p in plans})
    return [r for r in rows if primary(r)]


def export(rows, dest):
    dest.mkdir(exist_ok=True, parents=True)
    main = [r for r in rows if primary(r)]
    long = [r for r in main if r["horizon"] == "long"]
    short = [r for r in main if r["horizon"] == "short"]
    reports = {
        "group": describe(rows, KEY),
        "overall": describe(rows, ["n", "direction", "size", "pace"]),
        "horizons": describe(rows, ["n", "horizon", "direction", "size", "pace"]),
        "timing": describe(long, ["n", "kind", "tail", "direction"]),
        "phases": describe(long, ["n", "kind", "phase", "direction"]),
        "pressure": describe(short, ["n", "kind", "pressure", "direction"]),
        "midpoint": describe(main, ["n", "horizon", "effort", "direction"]),
        "seeds": describe(main, ["n", "seed", "kind", "direction"]),
        "pilot": describe(prior(), KEY),
        "contrasts": contrasts(rows),
        "joint": joint(rows),
        "paired": ({k: r[k] for k in FIELDS} for r in rows),
    }
    for name, records in reports.items():
        write(dest / (name + ".csv"), list(records))


def provenance(n, seed):
    base = ROOT / str(n) / str(seed)
    (source, binary), scenario = identity(base, n)
    folder = base / RUN[n]
    status = json.loads((folder / "verified.json").read_text())
    with (folder / "paths.jsonl").open("rb") as f:
        fingerprint = hashlib.file_digest(f, "sha256").hexdigest()
    return {
        "n": n,
        "seed": seed,
        "prefix_days": DAYS[n],
        "starts": status["cases"],
        "run": RUN[n],
        "source_binary": source,
        "trial_binary": binary,
        "scenario": scenario,
        "plan": hashlib.sha256((folder / "plan.json").read_bytes()).hexdigest(),
        "paths": fingerprint,
    }


def pack(rows):
    cases = []
    for _, sub in sorted(groups(rows, POINT).items()):
        first = sub[0]
        case = {
            k: (
                first[k]
                if k in ("kind", "tail")
                else float(first[k])
                if k in ("ret", "recent")
                else int(first[k])
            )
            for k in CASE
        }
        case["pressure"] = first["pressure"]
        case["phase"] = first["phase"]
        case["middle"] = round(first["side"] * float(first["base_mid60"]), 5)
        case["prior_buy"] = (1 + float(first["recent_flow"])) / 2
        case["base"] = [
            round(first["side"] * float(first["base_" + key]), 5)
            for key in ("stop", "early", "late")
        ]
        case["results"] = {}
        for r in sub:
            key = r["size"] + "-" + r["pace"]
            row = case["results"].setdefault(key, {})
            row[r["direction"]] = {k: round(float(r[k]), 5) for k in RESULT}
        cases.append(case)
    return cases


def render(rows, chunks, dest):
    base = Path(__file__).parent
    parts = {
        **replay_assets(chunks),
        "DATA": json.dumps(
            pack(rows), ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).replace("<", "\\u003c"),
        "APP": (base / "view.js").read_text(encoding="utf8"),
    }
    page = re.sub(
        r"%%([A-Z]+)%%",
        lambda m: parts[m[1]],
        (base / "view.html").read_text(encoding="utf8"),
    )
    dest.mkdir(exist_ok=True, parents=True)
    (dest / "index.html").write_text(page, encoding="utf8", newline="\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dest", type=Path, default=DEST)
    parser.add_argument("--tables-only", action="store_true")
    args = parser.parse_args()
    board = None if args.tables_only else Board()
    records = []
    inputs = []
    for n, seeds in SEEDS.items():
        ids = set()
        for s in seeds:
            ids.add(identity(ROOT / str(n) / str(s), n))
            records.extend(read_seed(n, s, board))
            inputs.append(provenance(n, s))
            print(n, s, len(records), flush=True)
        if len(ids) != 1:
            raise ValueError("Mixed simulation versions within one population")
    export(records, args.dest)
    write(args.dest / "inputs.csv", inputs)
    if board:
        render(records, board.chunks, args.dest)
