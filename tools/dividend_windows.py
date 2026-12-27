"""Paired session experiments for dividend-lab. New directories only. Never builds or runs live trading."""

from __future__ import annotations

import argparse
import itertools
import json
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path

from dividend_lab import (
    DEFAULT,
    HOLDOUT,
    ROOT,
    SCENARIO,
    SEEDS,
    batch_options,
    digest,
    legacy_env,
    validate,
)

STUDY = (*SEEDS, *HOLDOUT)
CHECK = tuple(range(81201, 81209))
# Separate timing from the policy used inside the session.
MODES = {
    "fixed": ("fixed", "rotate"),
    "solo": ("independent", "rotate"),
    "group": ("clustered", "rotate"),
    "solo-follow": ("independent", "follow"),
    "group-follow": ("clustered", "follow"),
}
EXTRA = {
    "solo-seats": ("solo", "--continuous-seats"),
    "group-seats": ("group", "--continuous-seats"),
    "follow-seats": ("group-follow", "--continuous-seats"),
    "two-clusters": ("group-follow", "--clusters", "2"),
    "many-clusters": ("group-follow", "--clusters", "32"),
    "short": ("group-follow", "--window-min", "5", "--window-max", "20"),
    "long": ("group-follow", "--window-min", "60", "--window-max", "180"),
}


@dataclass(frozen=True)
class Job:
    seed: int
    variant: str
    mode: str
    audit: bool = False
    clock_seed: int | None = None
    threads: int = 1
    mark_window: int = 20

    def name(self):
        name = f"{self.variant}-{self.mode}-{self.seed}"
        if self.clock_seed is not None:
            name += f"-time{self.clock_seed}"
        if self.threads != 1:
            name += f"-t{self.threads}"
        if self.mark_window != 20:
            name += f"-mark{self.mark_window}"
        return ("audit-" if self.audit else "") + name

    def args(self):
        base, *options = EXTRA.get(self.mode, (self.mode,))
        mode, execution = MODES[base]
        flags = ["--activity", mode, "--execution", execution, *options]
        if self.audit:
            flags.append("--audit")
        if self.clock_seed is not None:
            flags += ["--activity-seed", str(self.clock_seed)]
        return [
            "--seed",
            str(self.seed),
            "--threads",
            str(self.threads),
            "--variant",
            self.variant,
            *flags,
            "--population",
            "classic",
        ]


def jobs(plan, *, audit=False):
    if plan == "smoke":
        for threads in (1, 4):
            yield Job(73101, "base", "group-follow", audit, threads=threads)
    elif plan == "mark":
        # Diagnostic only. Reuse the original 20-tick runs from study as controls.
        for seed in SEEDS:
            for length in (10, 15, 30, 40):
                for mode in ("fixed", "group-follow"):
                    yield Job(seed, "quiet", mode, mark_window=length)
    elif plan == "clocks":
        for i in range(8):
            for variant in ("base", "quiet"):
                for mode in ("solo-follow", "group-follow"):
                    yield Job(73101, variant, mode, clock_seed=92101 + i)
    elif plan == "stress":
        for seed in SEEDS:
            for mode in ("fixed", "group", "group-follow"):
                yield Job(seed, "base", mode)
    else:
        seeds = STUDY if plan == "study" else CHECK
        for seed in seeds:
            for variant in ("base", "quiet"):
                for mode in EXTRA if plan == "sensitivity" else MODES:
                    yield Job(seed, variant, mode)
        if plan == "study" and audit:
            for mode in MODES:
                yield Job(73101, "base", mode, True)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def verify(folder, job, ticks):
    info = validate(folder, 4000, job.audit)
    if (info["seed"], info["variant"], info["ticks"], info["threads"]) != (
        job.seed,
        job.variant,
        ticks,
        job.threads,
    ):
        raise ValueError(f"wrong run {folder}")
    expected = job.args() if "population" in info else job.args()[:-2]
    if info["args"][4:] != expected:
        raise ValueError(f"unexpected command {folder}")
    expected_input = alternate_mark(job.mark_window).replace(
        "ticks = 2000\n", f"ticks = {ticks}\n"
    )
    if (folder / "input.toml").read_text(encoding="utf-8") != expected_input:
        raise ValueError(f"scenario differs from its declared changes {folder}")
    base, *flags = EXTRA.get(job.mode, (job.mode,))
    mode, execution = MODES[base]

    def numeric(option, default):
        return int(flags[flags.index(option) + 1]) if option in flags else default

    if info["activity"]["settings"] != {
        "mode": mode,
        "execution": execution,
        "seed": job.seed ^ 0xD18E4DD8EB01749B
        if job.clock_seed is None
        else job.clock_seed,
        "continuous_seats": mode == "fixed" or "--continuous-seats" in flags,
        "min_active": numeric("--window-min", 20),
        "max_active": numeric("--window-max", 80),
        "clusters": numeric("--clusters", 8),
    }:
        raise ValueError(f"effective timing differs from plan {folder}")
    activity = read(folder / "activity.json")
    if set(activity) != {"ordinary", "seats"}:
        raise ValueError(f"missing activity {folder}")
    for cohort, rows in activity.items():
        total = info["activity"][cohort]
        if len(rows) != ticks or any(
            sum(r[k] for r in rows) != total[k] for k in rows[0]
        ):
            raise ValueError(f"decision counts disagree {folder}")
        if any(
            r["active"] < max(r["entered"], r["actions"], r["rechecks"])
            or r["progressed"] + r["unfilled"] != r["rechecks"]
            or r["delayed_fills"] > r["progressed"]
            for r in rows
        ):
            raise ValueError(f"invalid activity {folder}")
        if job.threads == 1 and (
            total["skipped"] or total["planned"] != total["active"]
        ):
            raise ValueError(f"unmatched single-thread decision budget {folder}")
    if job.audit:
        trace = read(folder / "session.json")
        steps = trace["decisions"]
        if (
            not steps
            or trace["account"] != 2
            or (job.threads == 1 and len(steps) != ticks // 2)
        ):
            raise ValueError("expected audit of the first ordinary account")
        if any(
            not (r["window_start"] <= r["tick"] < r["tick"] + r["ticks_left"] <= ticks)
            for r in steps
        ):
            raise ValueError("invalid decision time")
        for prev, cur in itertools.pairwise(steps):
            if cur["tick"] <= prev["tick"] or cur["ticks_left"] < 1:
                raise ValueError("stale or empty window")
            if cur["window_start"] == prev["window_start"]:
                if cur["tick"] + cur["ticks_left"] != prev["tick"] + prev["ticks_left"]:
                    raise ValueError("extended budget")
            elif cur["continuing"]:
                raise ValueError("intent escaped the session")
    return info


def alternate_mark(length):
    original = SCENARIO.read_text(encoding="utf-8")
    if original.count("mark_window = 20\n") != 1:
        raise ValueError("expected mark_window = 20")
    return original.replace("mark_window = 20\n", f"mark_window = {length}\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--plan",
        choices=("smoke", "study", "check", "clocks", "sensitivity", "stress", "mark"),
        required=True,
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--exe", type=Path, default=DEFAULT)
    parser.add_argument(
        "--workers",
        type=int,
        default=1,
        help="Concurrent markets for economic comparisons only",
    )
    args = batch_options(parser, ("smoke", "study"))
    budget = (
        max(1, (os.cpu_count() or 1) // 2) if os.name == "nt" else os.cpu_count() or 1
    )
    if not 1 <= args.workers <= budget:
        parser.error(f"choose 1..{budget} workers")
    exe = args.exe.resolve(strict=True)
    dest = args.out.resolve()
    dest.mkdir(parents=True, exist_ok=False)
    source = SCENARIO
    ticks = 2000
    if args.plan == "stress":
        original = source.read_text(encoding="utf-8")
        if original.count("ticks = 2000\n") != 1:
            raise ValueError("expected 2,000 ticks")
        source = dest / "long.toml"
        ticks = 10000
        source.write_text(
            original.replace("ticks = 2000\n", "ticks = 10000\n"), encoding="utf-8"
        )
    sha, cfg_sha = digest(exe), digest(source)
    workers = 1 if args.plan == "smoke" else args.workers
    manifest = {
        "plan": args.plan,
        "audit_controls": args.audit,
        "ticks": ticks,
        "workers": workers,
        "executable": sha,
        "scenario": cfg_sha,
        "runs": [],
    }
    alternatives = {}
    if args.plan == "mark":
        for length in sorted({job.mark_window for job in jobs("mark")}):
            cfg = dest / f"mark-{length}.toml"
            cfg.write_text(alternate_mark(length), encoding="utf-8")
            alternatives[length] = (cfg, digest(cfg))

    def run(job):
        cfg, expected = alternatives.get(job.mark_window, (source, cfg_sha))
        if digest(exe) != sha or digest(cfg) != expected:
            raise ValueError("changed binary or scenario during batch")
        folder = dest / job.name()
        cmd = [str(exe), "--scenario", str(cfg), "--out", str(folder), *job.args()]
        started = time.perf_counter()
        subprocess.run(
            cmd, env=legacy_env(), cwd=ROOT, timeout=120, check=True, stdout=subprocess.DEVNULL
        )
        elapsed = time.perf_counter() - started
        info = verify(folder, job, ticks)
        files = ["summary.json", "accounts.jsonl", "activity.json", "bars.json"]
        if args.plan == "mark":
            files.append("input.toml")
        if job.audit:
            files += ["learning.csv", "session.json"]
        return {
            "job": asdict(job),
            "seconds": elapsed,
            "trades": info["trades"],
            "hashes": {f: digest(folder / f) for f in files},
        }

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for row in pool.map(run, jobs(args.plan, audit=args.audit)):
            job = Job(**row["job"])
            if job.audit and args.plan == "study":
                regular = dest / job.name().removeprefix("audit-")
                for file in ("bars.json", "accounts.jsonl", "activity.json"):
                    if row["hashes"][file] != digest(regular / file):
                        raise RuntimeError(f"audit changed {regular.name} {file}")
            manifest["runs"].append(row)
            (dest / "manifest.json").write_text(
                json.dumps(manifest, indent=1), encoding="utf-8"
            )
            print(f"{job.name()}  {row['trades']:,}  {row['seconds']:.2f}s", flush=True)


if __name__ == "__main__":
    main()
