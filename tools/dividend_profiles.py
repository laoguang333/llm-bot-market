"""Reproducible paired markets for private dividend strategies. No live venues."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from dividend_lab import (
    DEFAULT,
    ROOT,
    SCENARIO,
    SEEDS,
    batch_options,
    digest,
    legacy_env,
    validate,
)
from dividend_windows import read

# Scenario seeds used in development stay separate from the new evaluation set.
EVALUATION = tuple(range(83101, 83109))
EARN = ("carry", "rotation", "discount", "shield")
PUBLIC = ("trend", "fade", "spread", "flow")
ARMS = {
    "control": ("control", 0),
    "memory": ("memory", 0),
    "control40": ("control", 40),
    "memory40": ("memory", 40),
    **{f"mix{p}": ("mixed", p) for p in range(0, 81, 20)},
    "common40": ("mixed", 40, "--common-prices"),
    "norisk40": ("mixed", 40, "--no-drawdown"),
}
FILES = ("input.toml", "summary.json", "bars.json", "accounts.jsonl", "activity.json")
CHECKS = ("session.json", "learning.csv")


@dataclass(frozen=True)
class Market:
    seed: int
    case: str
    arm: str
    threads: int = 1
    audit: bool = False

    def name(self):
        return (
            f"{self.case}-{self.arm}-{self.seed}"
            + (f"-t{self.threads}" if self.threads > 1 else "")
            + ("-audit" if self.audit else "")
        )

    @property
    def variant(self):
        return "quiet" if self.case == "quiet" else "base"

    @property
    def ticks(self):
        return 10000 if self.case == "long" else 2000

    def args(self):
        family, pct, *opts = ARMS[self.arm]
        return [
            "--seed",
            str(self.seed),
            "--threads",
            str(self.threads),
            "--variant",
            self.variant,
            "--population",
            family,
            "--trader-pct",
            str(pct),
            *opts,
            *(["--audit"] if self.audit else []),
        ]

    def source(self):
        # Hold all other shocks fixed. Do not use the global instant variant.
        base = SCENARIO.read_text(encoding="utf-8")
        s3 = '    { stock="S3", tick=800, delta=65, lag=60, ramp=240 },' + "\n"
        if base.count(s3) != 1 or base.count("ticks = 2000\n") != 1:
            raise ValueError("expected the original 2000-tick S3 path")
        if self.case == "absent":
            return base.replace(s3, "")
        if self.case == "instant":
            return base.replace(s3, s3.replace(", lag=60, ramp=240", ""))
        return base.replace("ticks = 2000\n", f"ticks = {self.ticks}\n")


def plan(name, *, audit=False):
    if name == "cost":
        # Repeat paired seeds serially. Rotate which strategy runs first.
        arms = ("control", "mix0", "mix40")
        for i, seed in enumerate(EVALUATION[:3]):
            for n in (1, 4):
                for arm in arms[i:] + arms[:i]:
                    yield Market(seed, "base", arm, n)
    elif name == "smoke":
        yield Market(SEEDS[0], "base", "mix40", 1)
        if audit:
            for n in (1, 4):
                yield Market(SEEDS[0], "base", "mix40", n, True)
    elif name == "long":
        for seed in EVALUATION[:3]:
            for arm in ("control", "mix0", "mix40", "mix60", "mix80"):
                yield Market(seed, "long", arm)
    elif name == "events":
        for seed in EVALUATION:
            for case in ("absent", "instant"):
                for arm in ("control", "mix0", "mix40", "mix60"):
                    yield Market(seed, case, arm)
    else:
        for seed in SEEDS if name == "development" else EVALUATION:
            for case in ("base", "quiet"):
                for arm in ARMS:
                    yield Market(seed, case, arm)


def verify(folder, m):
    family, pct, *opts = ARMS[m.arm]
    n = pct * 40
    u = validate(folder, 4000 - n, m.audit)
    if (
        u["seed"],
        u["ticks"],
        u["threads"],
        u["variant"],
        u["accounts"],
        u["trading_only"],
    ) != (m.seed, m.ticks, m.threads, m.variant, 4004, n):
        raise ValueError(f"incorrect account or scenario settings in {folder}")
    profile_seed = m.seed ^ 0x91D04E72CED14B23
    if (
        u["args"][4:] != m.args()
        or (folder / "input.toml").read_text(encoding="utf-8") != m.source()
        or u["population"]
        != {
            "name": family,
            "seed": profile_seed,
            "trader_pct": pct,
            "common_prices": "--common-prices" in opts,
            "drawdown": "--no-drawdown" not in opts,
        }
        or u["settings"]["pool"] != {"trader_pct": pct, "seed": profile_seed}
    ):
        raise ValueError(f"wrong active configuration in {folder}")
    if u["activity"]["settings"] != {
        "mode": "clustered",
        "execution": "follow",
        "min_active": 20,
        "max_active": 80,
        "clusters": 8,
        "seed": m.seed ^ 0xD18E4DD8EB01749B,
        "continuous_seats": False,
    }:
        raise ValueError(f"unexpected clocks in {folder}")
    counts = {"oracle": 2, "chart": 2}
    if n:
        counts.update(dict.fromkeys(PUBLIC, n // 4))
    if family == "mixed":
        counts.update(dict.fromkeys(EARN, (4000 - n) // 4))
    else:
        counts[family] = 4000 - n
    if {k: v["count"] for k, v in u["groups"].items()} != counts:
        raise ValueError(f"unbalanced roles in {folder}")
    if any(
        g["paid"] or g["passive_paid"] for k, g in u["groups"].items() if k in PUBLIC
    ):
        raise ValueError(f"payments to trading-only accounts in {folder}")
    if any(g["bad_debt"] or g["liquidations"] for g in u["groups"].values()):
        raise ValueError(f"unanticipated defaults or liquidations in {folder}")
    if m.threads == 1 and any(g["skipped"] for g in u["groups"].values()):
        raise ValueError(f"lost paired clock opportunities in {folder}")
    if m.audit:
        if u["audited_account_ticks"] != 4004 * m.ticks or u["archived_trades"]:
            raise ValueError(f"incomplete detailed audit in {folder}")
    elif u["audited_account_ticks"] or any((folder / f).exists() for f in CHECKS):
        raise ValueError("audit unexpectedly enabled")
    return u


def paths(m):
    return FILES + (CHECKS if m.audit else ())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--plan",
        choices=("smoke", "development", "evaluation", "events", "long", "cost"),
        required=True,
    )
    parser.add_argument("--exe", type=Path, default=DEFAULT)
    parser.add_argument("--workers", type=int, default=1)
    args = batch_options(parser, ("smoke",))
    cpu = os.cpu_count() or 1
    budget = max(1, cpu // 2) if os.name == "nt" else cpu
    if not 1 <= args.workers <= budget:
        parser.error(f"choose 1..{budget} workers")
    markets = list(plan(args.plan, audit=args.audit))
    if any(m.threads > 1 for m in markets) and args.workers != 1:
        parser.error("run multithreaded markets serially")
    exe = args.exe.resolve(strict=True)
    dest = args.out.resolve()
    dest.mkdir(parents=True, exist_ok=False)
    files = {}
    for m in markets:
        if m.case not in files:
            path = dest / (m.case + ".toml")
            path.write_text(m.source(), encoding="utf-8")
            files[m.case] = path
    binary = digest(exe)
    source = digest(SCENARIO)
    requested = {
        "plan": args.plan,
        "audit_controls": args.audit,
        "workers": args.workers,
        "executable_sha256": binary,
        "scenario_sha256": source,
        "jobs": [m.name() for m in markets],
    }
    (dest / "requested.json").write_text(
        json.dumps(requested, indent=2), encoding="utf-8"
    )

    def run(m):
        if digest(exe) != binary or digest(SCENARIO) != source:
            raise RuntimeError("inputs changed during study")
        folder = dest / m.name()
        cmd = [
            str(exe),
            "--scenario",
            str(files[m.case]),
            "--out",
            str(folder),
            *m.args(),
        ]
        start = time.perf_counter()
        subprocess.run(
            cmd, env=legacy_env(), cwd=ROOT, check=True, timeout=120, stdout=subprocess.DEVNULL
        )
        seconds = time.perf_counter() - start
        u = verify(folder, m)
        print(m.name(), u["trades"], round(seconds, 2), flush=True)
        return m.name(), {
            "seconds": seconds,
            "files": {n: digest(folder / n) for n in paths(m)},
        }

    with ThreadPoolExecutor(args.workers) as pool:
        results = dict(pool.map(run, markets))
    if args.plan == "smoke" and args.audit:
        for file in ("bars.json", "activity.json", "accounts.jsonl"):
            if (
                results[markets[0].name()]["files"][file]
                != results[markets[1].name()]["files"][file]
            ):
                raise ValueError(f"audit or tape compaction altered {file}")
    (dest / "manifest.json").write_text(
        json.dumps({**requested, "runs": results}, indent=2), encoding="utf-8"
    )


def checked_markets(root, plans):
    exe = None
    for name in plans:
        d = root / name
        manifest = read(d / "manifest.json")
        exe = exe or manifest["executable_sha256"]
        markets = list(plan(name, audit=manifest.get("audit_controls", True)))
        expected = [m.name() for m in markets]
        if (
            manifest["plan"] != name
            or manifest["jobs"] != expected
            or list(manifest["runs"]) != expected
            or manifest["scenario_sha256"] != digest(SCENARIO)
            or manifest["executable_sha256"] != exe
        ):
            raise ValueError(f"inconsistent plan or executable in {d}")
        for m in markets:
            folder = d / m.name()
            if manifest["runs"][m.name()]["files"] != {
                f: digest(folder / f) for f in paths(m)
            }:
                raise ValueError(f"file digest mismatch in {folder}")
            yield m, folder, verify(folder, m)


if __name__ == "__main__":
    main()
