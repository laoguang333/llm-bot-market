"""Paired experiments on the private-dividend order book. No live trading."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path

from dividend_lab import (
    DEFAULT,
    ROOT,
    SCENARIO,
    batch_options,
    digest,
    legacy_env,
    validate,
)
from dividend_window_report import check_bars
from dividend_windows import read

SEEDS = tuple(range(85201, 85209))
HOLDOUT = tuple(range(86201, 86213))
# The first two sets of consecutive seeds differed substantially at +400.
# Freeze random.Random(20261222).sample(range(100000,100000000),32) here
# to make the independent fixed-payout replication version-independent.
REPLICATION = (
    66390014,
    25561005,
    12316567,
    69557733,
    28956378,
    64177878,
    69889319,
    73322157,
    20514272,
    86389214,
    51671969,
    12923632,
    89042604,
    22221252,
    45766396,
    81376305,
    21985075,
    88434655,
    64546728,
    31091351,
    93832937,
    12623854,
    6217672,
    57709695,
    13397140,
    30987963,
    82633332,
    23639555,
    15899076,
    98500666,
    21126733,
    88178226,
)
PAIR_FROM = {
    "forks": "feedback",
    "holdout-forks": "holdout",
    "replication-forks": "replication",
}
FILES = ("input.toml", "bars.json", "accounts.jsonl", "activity.json", "summary.json")
ECONOMIC = FILES[1:4]
EXITS = ("earner", "maker", "spread", "flow", "trend", "fade", "seats")


@dataclass(frozen=True)
class Run:
    seed: int
    case: str
    arm: str
    pct: int = 40
    trend: int = 50
    makers: int = 25
    profit: int = 150
    immediate: bool = False
    old: bool = False
    start: int = 0
    ticks: int = 2000
    threads: int = 1
    audit: bool = False
    flows: bool = True
    drawdown: bool = True

    @property
    def name(self):
        return f"{self.case}-{self.arm}-{self.seed}"

    @property
    def variant(self):
        # Chart-only removes information from both oracle seats as well.
        return (
            "chart-only"
            if self.case in ("step", "flat", "instant", "neutral")
            else self.case
        )

    def args(self):
        args = [
            "--seed",
            self.seed,
            "--threads",
            self.threads,
            "--variant",
            self.variant,
            "--population",
            "mixed" if self.old else "adaptive",
            "--trader-pct",
            self.pct,
            "--trend-share",
            self.trend,
        ]
        if not self.old:
            args += ["--maker-pct", self.makers, "--take-profit-bps", self.profit]
            if self.immediate:
                args.append("--immediate")
            if self.start:
                args += ["--take-profit-from", self.start]
        if self.flows:
            args.append("--attribution")
        if not self.drawdown:
            args.append("--no-drawdown")
        if self.audit:
            args.append("--audit")
        return list(map(str, args))

    def source(self):
        text = SCENARIO.read_text(encoding="utf-8")
        if text.count("ticks = 2000\n") != 1:
            raise ValueError("unexpected original horizon")
        text = text.replace("ticks = 2000\n", f"ticks = {self.ticks}\n")
        if self.variant == "chart-only":
            # At most one permanent improvement. The reference run has none.
            event = (
                '{stock="S3",tick=500,delta=20,lag=60,ramp=240}'
                if self.case == "step"
                else '{stock="S3",tick=500,delta=20}'
                if self.case == "instant"
                else ""
            )
            text, n = re.subn(r"(?ms)^shocks = \[.*?^\]", f"shocks = [{event}]", text)
            if n != 1 or text.count("noise = 240") != 2:
                raise ValueError("unexpected shock or noise specification")
            text = text.replace("noise = 240", "noise = 0").replace(
                "[dividend_lab]\n", "[dividend_lab]\nfreeze_personal = true\n"
            )
            if self.case == "neutral":
                if text.count(", -32,") != 1:
                    raise ValueError("unexpected negative S5 center")
                text = text.replace(", -32,", ", 26,")
        return text

    @property
    def files(self):
        return (
            FILES
            + (("flows.json",) if self.flows else ())
            + (("session.json", "learning.csv") if self.audit else ())
        )

    @property
    def adaptive(self):
        return {
            "patient": not self.immediate,
            "two_sided": self.makers > 0,
            "take_profit_bps": self.profit,
            "take_profit_from": self.start,
        }


def balanced(seed, case):
    ref = Run(seed, case, "main")
    yield replace(ref, arm="previous", old=True, makers=0, profit=0)
    yield replace(ref, arm="patient", makers=0, profit=0)
    yield replace(ref, arm="dealer", immediate=True, profit=0)
    yield replace(ref, arm="execution", profit=0)
    yield ref
    yield replace(ref, arm="allmaker", makers=100)


def vwap(series, index, width=4):
    """Trailing volume-weighted price in cents through a completed 5-tick bar."""
    if index + 1 < width:
        return None
    group = series[index - width + 1 : index + 1]
    v = sum(b["volume"] for b in group)
    return sum(b["turnover_cents"] for b in group) / v if v else None


def triggers(candles, *, threshold=0.03, level=0.03, horizon=400):
    """First qualifying rise per stock. No future prices or private data."""
    hits = []
    for stock, series in enumerate(candles):
        if stock == 4:
            # Same low-dividend exception as the previous nine-stock study.
            continue
        for i in range(39, len(series) - horizon // 5, 4):
            previous, now = vwap(series, i - 20), vwap(series, i)
            if (
                previous
                and now
                and now >= previous * (1 + threshold)
                and now >= 1200 * (1 + level)
            ):
                hits.append((i, stock))
                break
    return sorted(hits)


def validate_flows(folder, bars, m):
    series = read(folder / "flows.json")
    for stock, records in zip(bars, series, strict=True):
        for b, f in zip(stock, records, strict=True):
            filled = f["profit_filled"]
            if (
                f["volume"] != b["volume"]
                or f["trend_buy"] - f["trend_sell"] != b["net_slots"][4]
                or f["outsider_to_earner"] - f["earner_to_outsider"]
                != sum(b["net_slots"][:4])
                or sum(f["profit_to_" + key] for key in EXITS) != filled
                or f["profit_to_earner"] > f["trend_to_earner"]
                or not 0 <= filled <= min(f["profit_offered"], f["trend_sell"])
                or bool(f["profit_floor_cents"] > 0) != bool(filled)
                or (
                    f["profit_attempts"]
                    and (m.old or m.profit == 0 or b["end"] < m.start)
                )
            ):
                raise ValueError(
                    f"inconsistent executed flows in {folder} bar {b['end']}"
                )


def verify(folder, m):
    u = validate(folder, 4000 - 40 * m.pct, m.audit)
    if (
        u["seed"],
        u["ticks"],
        u["threads"],
        u["variant"],
        u["accounts"],
        u["args"][4:],
    ) != (m.seed, m.ticks, m.threads, m.variant, 4004, m.args()):
        raise ValueError(f"unexpected settings {folder}")
    if (folder / "input.toml").read_text(encoding="utf-8") != m.source():
        raise ValueError(f"scenario mismatch {folder}")
    if (
        u.get("attribution", False) != m.flows
        or (m.flows and u["archived_trades"])
        or (not m.audit and u["audited_account_ticks"])
    ):
        raise ValueError(f"incorrect audit or attribution mode {folder}")
    if (
        u["population"]["trend_share"] != m.trend
        or u["trading_only"] != 40 * m.pct
        or u["population"]["drawdown"] != m.drawdown
    ):
        raise ValueError("profile composition mismatch")
    if not m.old:
        cfg = u["population"]
        if cfg["maker_pct"] != m.makers or cfg["adaptive"] != m.adaptive:
            raise ValueError(f"invalid active parameters {folder}")

    def count(k):
        return u["groups"].get(k, {}).get("count", 0)

    def stratified(n, p):
        return sum((k * p + 50) // 100 for k in (n // 4, n // 2, n // 4))

    if (
        count("trend") != stratified(20 * m.pct, m.trend)
        or count("fade") + count("trend") != 20 * m.pct
        or count("flow") != 10 * m.pct
        or count("maker") + count("spread") != 10 * m.pct
        or count("maker") != stratified(10 * m.pct, m.makers)
        or count("oracle") != (0 if m.variant == "chart-only" else 2)
    ):
        raise ValueError(f"incorrect group counts {folder}")
    for style, g in u["groups"].items():
        if (
            g["bad_debt"]
            or g["liquidations"]
            or (m.threads == 1 and (g["skipped"] or g["rejects"]))
            or (
                style not in ("carry", "discount", "shield", "rotation")
                and (g["paid"] or g["passive_paid"])
            )
        ):
            raise ValueError(f"unexpected ledger item {folder} {style} {g}")
    bars = read(folder / "bars.json")["bars"]
    check_bars(bars, u)
    if m.flows:
        validate_flows(folder, bars, m)
    return u


def jobs(plan, *, audit=False):
    if plan == "checks":
        m = Run(83101, "base", "normal", flows=False)
        yield m
        yield replace(m, arm="flows", flows=True)
        if audit:
            yield replace(m, arm="audit", audit=True, flows=True)
            yield replace(m, arm="parallel", threads=4, audit=True, flows=True)
        yield replace(m, arm="previous", old=True, makers=0, profit=0)
        yield replace(m, arm="disabled", immediate=True, makers=0, profit=0)
    elif plan == "timing":
        for k, seed in enumerate(SEEDS[:3]):
            for threads in (1, 4):
                m = Run(seed, "base", f"new{threads}", threads=threads, flows=False)
                pair = [
                    replace(m, arm=f"old{threads}", old=True, makers=0, profit=0),
                    m,
                ]
                yield from pair[:: 1 if k % 2 == 0 else -1]
    elif plan == "execution":
        for seed in SEEDS:
            for case in ("base", "quiet"):
                yield from balanced(seed, case)
    elif plan == "feedback":
        for seed in SEEDS:
            for case in ("fixed", "static", "quiet"):
                for p, t in (
                    (40, 50),
                    (40, 65),
                    (40, 75),
                    (60, 50),
                    (60, 65),
                    (60, 75),
                ):
                    if case == "quiet" and (p, t) == (40, 50):
                        continue  # Already present in execution, including its no-profit control.
                    for profit in (0, 150):
                        yield Run(
                            seed,
                            case,
                            f"{p}t{t}" + ("on" if profit else "off"),
                            p,
                            t,
                            profit=profit,
                        )
    elif plan == "replication":
        for seed in REPLICATION:
            for profit in (0, 150):
                yield Run(
                    seed,
                    "fixed",
                    "60t65" + ("on" if profit else "off"),
                    60,
                    65,
                    profit=profit,
                )
    elif plan == "holdout":
        # Evaluate the selected configuration only on fresh histories.
        for seed in HOLDOUT:
            for case in ("fixed", "quiet"):
                for t, profit in ((50, 150), (65, 0), (65, 150)):
                    yield Run(
                        seed,
                        case,
                        f"60t{t}" + ("on" if profit else "off"),
                        60,
                        t,
                        profit=profit,
                    )
    elif plan == "robustness":
        # Secondary tests. Keep the same nine stocks in the denominator.
        for seed in SEEDS:
            for p, t in ((40, 65), (60, 65), (60, 75)):
                for case, risk in (
                    ("fixed", False),
                    ("neutral", True),
                    ("neutral", False),
                ):
                    for profit in (0, 150):
                        yield Run(
                            seed,
                            case,
                            f"{p}t{t}risk{int(risk)}tp{profit}",
                            p,
                            t,
                            profit=profit,
                            drawdown=risk,
                        )
            for p, profit in ((60, 75), (60, 300), (50, 0), (50, 150)):
                yield Run(seed, "fixed", f"{p}t65tp{profit}", p, 65, profit=profit)
    elif plan == "pricing":
        for seed in SEEDS:
            for case in ("step", "flat", "instant"):
                for p, t in ((40, 50), (40, 65), (60, 65)):
                    for profit in (0, 150):
                        yield Run(
                            seed,
                            case,
                            f"{p}t{t}" + ("on" if profit else "off"),
                            p,
                            t,
                            profit=profit,
                        )
    elif plan == "long":
        for seed in SEEDS[:3]:
            for case in ("fixed", "quiet", "base"):
                for p, t in ((40, 50), (40, 65), (60, 65)):
                    yield Run(seed, case, f"{p}t{t}on", p, t, ticks=6000)
    else:
        raise ValueError(plan)


def forks(root, binary, source_plan="feedback"):
    # On the first qualifying bar, resume with the same lot costs and activate
    # only the profit rule. Identical prefixes are verified in the report.
    base = root / source_plan
    source = read(base / "manifest.json")
    if source["binary"] != binary:
        raise ValueError("forks need the same executable as their controls")
    for m in jobs(source_plan):
        if m.profit or m.case not in ("fixed", "static", "quiet"):
            continue
        check_files(base, source, m)
        hits = triggers(read(base / m.name / "bars.json")["bars"])
        if hits:
            yield replace(
                m, arm=m.arm[:-3] + "fork", profit=150, start=(hits[0][0] + 1) * 5
            )


def check_files(folder, info, m):
    row = info["runs"][m.name]
    if row["hashes"] != {file: digest(folder / m.name / file) for file in m.files}:
        raise ValueError(f"changed outputs {m.name}")


def verify_checks(root, data):
    pairs = [("normal", "flows"), ("previous", "disabled")]
    audit = "base-audit-83101" in data
    if audit:
        pairs.append(("normal", "audit"))
    for a, b in pairs:
        for file in ECONOMIC:
            if (
                data[f"base-{a}-83101"]["hashes"][file]
                != data[f"base-{b}-83101"]["hashes"][file]
            ):
                raise ValueError(f"controls differ {file} {a} {b}")
    if audit and digest(root / "base-flows-83101" / "flows.json") != digest(
        root / "base-audit-83101" / "flows.json"
    ):
        raise ValueError("auditing changed counterparties")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out",
        required=True,
        type=Path,
        help="study root, each plan writes a fresh subdirectory",
    )
    parser.add_argument(
        "--plan",
        required=True,
        choices=(
            "checks",
            "timing",
            "execution",
            "feedback",
            "robustness",
            "holdout",
            "holdout-forks",
            "replication",
            "replication-forks",
            "pricing",
            "forks",
            "long",
        ),
    )
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--exe", type=Path, default=DEFAULT)
    args = batch_options(parser, ("checks",))
    exe = args.exe.resolve(strict=True)
    binary = digest(exe)
    study = args.out.resolve()
    plans = list(
        forks(study, binary, PAIR_FROM[args.plan])
        if args.plan in PAIR_FROM
        else jobs(args.plan, audit=args.audit)
    )
    batch(
        study,
        args.plan,
        plans,
        args.workers,
        exe,
        binary,
        verify,
        verify_checks,
        audit=args.audit,
    )


def batch(
    study,
    plan,
    plans,
    workers,
    exe,
    binary,
    validate_run,
    validate_checks,
    *,
    timeout=120,
    audit=False,
):
    """Run either generation of the dividend studies, with identical safety checks."""
    cores = os.cpu_count() or 1
    if os.name == "nt":
        cores = max(1, cores // 2)
    if (
        workers < 1
        or workers * max((m.threads for m in plans), default=1) > cores
        or (plan in ("checks", "timing") and workers != 1)
    ):
        raise ValueError("respect CPU budget and run timing and checks serially")
    if (audit and plan != "checks") or any(
        m.audit != ("--audit" in m.args()) or (m.audit and not audit) for m in plans
    ):
        raise ValueError("detailed audit requires --plan checks --audit")
    if len({m.name for m in plans}) != len(plans):
        raise ValueError("duplicate run")
    out = study / plan
    out.mkdir(parents=True, exist_ok=False)
    files = {}
    for m in plans:
        path = out / (m.case + ".toml")
        if m.case not in files:
            path.write_text(m.source(), encoding="utf8")
            files[m.case] = path
        elif path.read_text(encoding="utf8") != m.source():
            raise ValueError("different scenarios within case")
    requested = {
        "plan": plan,
        "audit_controls": audit,
        "workers": workers,
        "binary": binary,
        "original": digest(SCENARIO),
        "jobs": [m.name for m in plans],
    }
    (out / "requested.json").write_text(
        json.dumps(requested, indent=2), encoding="utf8"
    )

    def run(m):
        if digest(exe) != binary or digest(SCENARIO) != requested["original"]:
            raise ValueError("source changed during run")
        folder = out / m.name
        cmd = [
            str(exe),
            "--scenario",
            str(files[m.case]),
            "--out",
            str(folder),
            *m.args(),
        ]
        start_ns = time.time_ns()
        start = time.perf_counter()
        subprocess.run(
            cmd, env=legacy_env(), cwd=ROOT, check=True, timeout=timeout, stdout=subprocess.DEVNULL
        )
        elapsed = time.perf_counter() - start
        end_ns = time.time_ns()
        info = validate_run(folder, m)
        print(m.name, info["trades"], round(elapsed, 2), flush=True)
        return m.name, {
            "started_ns": start_ns,
            "finished_ns": end_ns,
            "seconds": elapsed,
            "hashes": {n: digest(folder / n) for n in m.files},
        }

    with ThreadPoolExecutor(workers) as pool:
        rows = dict(pool.map(run, plans))
    if plan == "checks":
        validate_checks(out, rows)
    (out / "manifest.json").write_text(
        json.dumps(dict(requested, runs=rows), indent=2), encoding="utf8"
    )


if __name__ == "__main__":
    main()
