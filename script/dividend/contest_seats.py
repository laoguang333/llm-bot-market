"""Swap two contest builders in an isolated HEAD archive. Run only the variant.

The raw summary labels remain seat labels. In comparison.csv, each row follows
the same algorithm across the official game and the swapped game. Account IDs,
including any ID-based strategy parameters, stay with the seat.
"""
import argparse
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import statistics
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from zipfile import ZipFile


TICKS = 36_000
PROFILE = {"CARGO_PROFILE_RELEASE_LTO": "off", "CARGO_PROFILE_RELEASE_CODEGEN_UNITS": "32",
           "CARGO_PROFILE_RELEASE_DEBUG": "0", "CARGO_PROFILE_RELEASE_INCREMENTAL": "true"}


def archive(source, revision, table):
    files = ["Cargo.toml", "Cargo.lock", "crates", "scenarios", "script/dividend/contest.py", table]
    blob = subprocess.check_output(["git", "archive", "--format=zip", revision, *files])
    with ZipFile(io.BytesIO(blob)) as snapshot:
        snapshot.extractall(source)


def swap_builders(source, left, right):
    path = source / "crates/bots/src/dividend_lab/contest.rs"
    lines = path.read_bytes().splitlines(keepends=True)
    slots = []
    for group in (left, right):
        marker = f"Some(a{group}::build),".encode()
        hits = [i for i, line in enumerate(lines) if line.strip() == marker]
        if len(hits) != 1:
            raise ValueError(f"Expected exactly one builder for A{group} in HEAD")
        slots.append(hits[0])
    i, j = slots
    lines[i], lines[j] = lines[j], lines[i]
    path.write_bytes(b"".join(lines))


def official(table, round_no):
    records = {}
    with table.open(encoding="utf8", newline="") as f:
        for row in csv.DictReader(f):
            seed, group_round = row["run"].split("-r")
            if int(group_round) != round_no:
                continue  # the table also includes the previous round
            sample = records.setdefault(int(seed), {})
            if row["group"] in sample:
                raise ValueError(f"Duplicate official group in {row['run']}")
            sample[row["group"]] = row
    expected = {"D", *(f"A{i}" for i in range(1, round_no + 1))}
    if not records or any(set(groups) != expected for groups in records.values()):
        raise ValueError(f"Incomplete official sample in {table}")
    return records


def build(source, jobs, out):
    env = dict(os.environ, **PROFILE)
    if os.name == "nt":
        tools = [Path.home() / ".cargo/bin", Path.home() / "AppData/Local/Programs/w64devkit/bin"]
        env["PATH"] = os.pathsep.join([env["PATH"], *(str(t) for t in tools if t.is_dir())])
    target = source / "target"
    cargo = shutil.which("cargo", path=env["PATH"]) or "cargo"
    rustc = shutil.which("rustc", path=env["PATH"]) or "rustc"
    cmd = [cargo, "build", "--locked", "--release", "--bin", "dividend-lab",
           "--jobs", str(jobs), "--target-dir", str(target)]
    with (out / "build.log").open("xb") as log:
        for tool in (cargo, rustc):
            subprocess.run([tool, "--version"], cwd=source, env=env, stdout=log, check=True)
        subprocess.run(cmd, cwd=source, env=env, stdout=log, stderr=subprocess.STDOUT, check=True)
    return target / "release" / ("dividend-lab.exe" if os.name == "nt" else "dividend-lab")


def compare(baseline, games, mapping):
    rows = []
    for algorithm in next(iter(baseline.values())):
        seat = mapping.get(algorithm, algorithm)
        paired = []
        for seed, groups in baseline.items():
            before = groups[algorithm]
            after = games[seed]["groups"][seat]
            for name in ("count", "start", "initial_cash", "opening_shares", "passive_dividends"):
                if json.loads(before[name]) != after[name]:
                    raise ValueError((seed, algorithm, name))
            if json.loads(before["swaps"]) != games[seed]["rights"]["swaps"]:
                raise ValueError((seed, "rights calendar differs"))
            delta = after["return"] - float(before["return"])
            item = {"official_return": float(before["return"]), "swapped_return": after["return"],
                    "change_pp": 100 * delta, "official_weighted": float(before["weighted"]),
                    "swapped_weighted": after["weighted"], "official_market": float(before["market"]),
                    "swapped_market": games[seed]["market"]["return"]}
            paired.append(item)
            rows.append(dict(seed=seed, algorithm=algorithm, official_seat=algorithm,
                             swapped_seat=seat, **item))
        means = {k: statistics.mean(v[k] for v in paired) for k in paired[0]}
        rows.append(dict(seed="mean", algorithm=algorithm, official_seat=algorithm,
                         swapped_seat=seat, **means))
    return rows


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--round", type=int, choices=range(2, 21), required=True)
    p.add_argument("--swap", type=int, nargs=2, required=True)
    p.add_argument("--jobs", type=int, default=1)
    p.add_argument("--out", type=Path)
    args = p.parse_args()
    left, right = args.swap
    if (left <= 10) != (right <= 10):
        p.error("Only compare equal-size groups")
    if not (1 <= left <= args.round and 1 <= right <= args.round and left != right):
        p.error("choose two distinct A groups in this round")
    limit = os.cpu_count() or 1
    if args.jobs < 1 or (os.name == "nt" and args.jobs > limit):
        p.error(f"choose positive jobs within the Windows limit of {limit}" if os.name == "nt"
                else "choose positive jobs")
    out = (args.out or Path(f"runs/aris-seats-r{args.round}-a{left}-a{right}")).resolve()
    if not out.is_relative_to(Path("runs").resolve()):
        p.error("choose a fresh directory under runs/")
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    table = f"docs/dividend/research/aris-r{args.round}.csv"
    a, b = f"A{left}", f"A{right}"
    mapping = {a: b, b: a}
    out.mkdir(parents=True)
    with tempfile.TemporaryDirectory(dir="runs", prefix="seats-") as folder:
        source = Path(folder).resolve()
        archive(source, revision, table)
        baseline = official(source / table, args.round)
        swap_builders(source, left, right)
        evaluator = runpy.run_path(str(source / "script/dividend/contest.py"))
        meta = dict(revision=revision, official=table, round=args.round, seeds=list(baseline),
                    ticks=TICKS, jobs=args.jobs, threads=1, profile=PROFILE,
                    swapped_seat_to_algorithm=mapping, other_seats="unchanged")
        print(json.dumps(meta), flush=True)
        start = time.monotonic()
        exe = build(source, args.jobs, out)
        meta["build_seconds"] = time.monotonic() - start
        meta["binary_sha256"] = hashlib.sha256(exe.read_bytes()).hexdigest()
        (out / "manifest.json").write_text(json.dumps(meta, indent=2), encoding="utf8")

        def run(seed):
            path = out / f"{seed}-r{args.round}"
            cmd = [str(exe), "--contest-round", str(args.round), "--ticks", str(TICKS),
                   "--seed", str(seed), "--threads", "1", "--output", "summary", "--out", str(path)]
            with path.with_suffix(".log").open("xb") as log:
                subprocess.run(cmd, cwd=source, check=True, stdout=log, stderr=subprocess.STDOUT)
            return evaluator["read_game"](path, args.round, seed, TICKS)

        print("Running swapped seats only", flush=True)
        start = time.monotonic()
        with ThreadPoolExecutor(args.jobs) as pool:
            games = dict(zip(baseline, pool.map(run, baseline), strict=True))
        meta["game_seconds"] = time.monotonic() - start
        evaluator["export"]({"games": {f"{s}-r{args.round}": g for s, g in games.items()}},
                            out / "swapped-seats.csv")
        comparison = compare(baseline, games, mapping)
    with (out / "comparison.csv").open("x", encoding="utf8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(comparison[0]))
        writer.writeheader()
        writer.writerows(comparison)
    (out / "report.json").write_text(json.dumps(dict(meta, comparison=comparison), indent=2),
                                     encoding="utf8")
    for row in comparison:
        if row["algorithm"] in mapping or row["seed"] == "mean":
            print(f"{row['seed']} algorithm {row['algorithm']} seats {row['official_seat']} -> "
                  f"{row['swapped_seat']}  {row['official_return']:.4%} -> "
                  f"{row['swapped_return']:.4%}  {row['change_pp']:+.4f} pp")


if __name__ == "__main__":
    main()
