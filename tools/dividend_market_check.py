"""Small deterministic checks for the five-stock rights and profit diagnostics."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from dividend_lab import legacy_env
from dividend_market_tapes import load, people, read_ohlc, require


def verify_rights(p):
    j = load(p / "summary.json")
    ticks = j["ticks"]
    accounts = people(p)
    plan = load(p / "rights.json")
    opening = np.array(plan["initial"], dtype=int)
    flags = 1 << np.arange(5)
    rights = (opening[:, None] & flags) != 0
    n = plan["recipients"]
    require(
        (rights.sum(axis=0) == n).all()
        and n == (j["earners"] * j["settings"]["five"]["rights"]["pct"] + 50) // 100,
        "bad quotas",
    )
    priv = np.array([r["eligible"] for r in accounts])
    require(not rights[~priv].any(), "initial grant to a trading-only account")
    pairs = load(p / "regimes.json")["pairs"]
    pair_legs = np.array([[v["a"], v["b"]] for v in pairs], dtype=int).reshape((-1, 2))
    duration = np.zeros((len(accounts), 5), dtype=np.int64)
    pair_periods = np.zeros((len(accounts), len(pairs)), dtype=np.int64)
    when = np.ones(len(accounts), dtype=np.int64)
    last = 0
    changes = np.zeros_like(duration)

    def add(i, t):
        delta = int(t - when[i])
        duration[i] += rights[i] * delta
        for l, rule in enumerate(pairs):
            if rights[i, rule["a"]] and rights[i, rule["b"]]:
                pair_periods[i, l] += delta
        when[i] = t

    for t, s, lost, new in plan["swaps"]:
        require(
            t >= last
            and 1 <= t < ticks
            and priv[lost]
            and priv[new]
            and rights[lost, s]
            and not rights[new, s],
            "invalid switch",
        )
        last = t
        for i in (lost, new):
            add(i, t)
            changes[i, s] += 1
            rights[i, s] = not rights[i, s]
    for i, row in enumerate(accounts):
        add(i, ticks)
        require(
            row["rights_open"] == opening[i]
            and row["rights_close"] == int(rights[i] @ flags),
            "mask mismatch",
        )
        require(
            np.array_equal(row["eligible_ticks"], duration[i]),
            "eligible period mismatch",
        )
        if row.get("dividends_by_stock") is not None:
            require(
                sum(row["dividends_by_stock"]) == row["stock_dividends"]
                and all(
                    d == 0 or duration[i, s] > 0
                    for s, d in enumerate(row["dividends_by_stock"])
                ),
                "ineligible payment",
            )
        if row["eligible"]:
            for k, (a, b) in enumerate(pair_legs):
                qty = min(row["opening_shares"][a], row["opening_shares"][b])
                require(
                    row["passive_pairs"][k]["set_ticks"] == qty * pair_periods[i, k],
                    "wrong passive exposure",
                )
        else:
            require(row["dividends"] == row["passive_dividends"] == 0, "public payment")
    require(
        (duration.sum(axis=0) == n * (ticks - 1)).all()
        and (rights.sum(axis=0) == n).all(),
        "payment capacity changed",
    )
    return {
        "switches": len(plan["swaps"]),
        "recipients": int(n),
        "ever": np.count_nonzero(duration, axis=0).tolist(),
        "regained": np.count_nonzero(
            (changes >= 2) & ((opening[:, None] & flags) != 0) | (changes >= 3), axis=0
        ).tolist(),
        "held": (np.array([r["closing_shares"] for r in accounts]) * rights)
        .sum(axis=0)
        .tolist(),
    }


def verify_receipts(p):
    detailed = load(p / "flows.json")
    profit = load(p / "profit-bars.json")
    for aa, bb in zip(profit, detailed, strict=True):
        for row, trace in zip(aa, bb, strict=True):
            for key, other in [
                ("attempts", "profit_attempts"),
                ("offered", "profit_offered"),
                ("taken", "profit_filled"),
                ("net_floor_cents", "profit_floor_cents"),
                ("trend_asks", "trend_sell"),
                ("sold", "volume"),
            ]:
                require(row[key] == trace[other], f"tape differs at {key}")


def order_filter(exe, root):
    """A strategy filter must preserve all five earlier tapes and all unrelated intents."""
    from dividend_cycle_replay import same_history
    from dividend_market_study import roll

    path = root / "trailing"
    prof = load(path / "profit-bars.json")[4]
    quantities = np.array([v["taken"] for v in prof])
    peak = roll(quantities)[1:]
    start = int(np.argmax(peak[40:-50])) + 40
    left = start * 5 + 5
    right = left + 29
    require(peak[start] > 0, "need a filled order for the filter test")
    original = load(path / "bars.json")["bars"]
    baseline = None
    for name in ["replay", "remove"]:
        folder = root / ("book-" + name)
        opts = [
            exe,
            "--five",
            "--threads",
            "1",
            "--ticks",
            "6500",
            "--learners",
            "400",
            "--seed",
            "601501",
            "--growth",
            "S5=10",
            "--rights",
            "60:400",
            "--trail-pct",
            "40",
            "--audit",
            "--profit-study",
            "--book-study",
            f"S5:{left - 60}:{right + 200}",
        ]
        if name == "remove":
            opts += ["--intervene", f"no-profit:all:{left}:{right}"]
        subprocess.run([*opts, "--out", folder], env=legacy_env(), check=True, stdout=subprocess.DEVNULL)
        book = load(folder / "book.json")
        observed = load(folder / "bars.json")["bars"]
        tape = load(folder / "profit-bars.json")[4]
        require(
            (folder / "rights.json").read_bytes()
            == (path / "rights.json").read_bytes(),
            "observer changed rights",
        )
        cutoff = len(tape) if name == "replay" else left // 5
        for old, new in zip(original, observed, strict=True):
            for a, b in zip(old[:cutoff], new[:cutoff], strict=True):
                require(all(a[k] == v for k, v in b.items()), "unmatched prefix")
        if name == "replay":
            baseline = book
            require(
                all(b["taken"] == a["taken"] for a, b in zip(prof, tape, strict=True)),
                "tagged volume changed",
            )
        else:
            require(
                book["plan"]["changed"] > 0
                and not any(b["attempts"] for b in tape[left // 5 : right // 5 + 1]),
                "filter ineffective",
            )
            require(
                baseline["points"][:60] == book["points"][:60],
                "book changed before filter",
            )
            same_history(
                load(root / "book-replay" / "bars.json")["bars"], observed, left
            )
    print(
        "Book filter verified",
        left,
        right,
        peak[start],
        "tagged shares in original window",
    )


def parallel_market(exe, root, n):
    """Non-deterministic scheduling only has to preserve the ledger and the external draws."""
    from dividend_market_study import ledger

    folder = root / f"threads-{n}"
    args = [
        exe,
        "--five",
        "--threads",
        str(n),
        "--ticks",
        "6500",
        "--learners",
        "400",
        "--seed",
        "601501",
        "--growth",
        "S5=10",
        "--rights",
        "60:400",
        "--trail-pct",
        "40",
        "--audit",
        "--entry-cash",
        "3000",
        "--succession",
        "merit",
        "--out",
        folder,
    ]
    subprocess.run(args, env=legacy_env(), check=True, stdout=subprocess.DEVNULL)
    j = load(folder / "summary.json")
    require(
        j["threads"] == n and j["audited_account_ticks"] == j["accounts"] * j["ticks"],
        "incomplete threaded audit",
    )
    require(
        (folder / "rights.json").read_bytes()
        == (root / "ordinary" / "rights.json").read_bytes(),
        "scheduler or funding changed the rights map",
    )
    stats = ledger(folder, j)
    print(
        n,
        "threads",
        j["trades"],
        "trades",
        stats["deposited"],
        "cents deposited",
        stats["switches"],
        "switches",
    )


def check(exe, root, threads=0):
    defaults = [
        exe,
        "--five",
        "--threads",
        "1",
        "--ticks",
        "6500",
        "--learners",
        "400",
        "--seed",
        "601501",
        "--growth",
        "S5=10",
        "--balances",
        "--cycle",
    ]
    study = ["--profit-study", "--rights-window", "400"]
    for name, extra in [
        ("ordinary", ["--rights", "60:400"]),
        ("observed", ["--rights", "60:400", *study]),
        ("audit", ["--rights", "60:400", *study, "--audit", "--attribution"]),
        ("static", ["--rights", "60:0", *study]),
        (
            "waves",
            [
                "--rights",
                "60:400",
                *study,
                "--growth-waves",
                "--audit",
                "--attribution",
            ],
        ),
        (
            "trailing",
            [
                "--rights",
                "60:400",
                *study,
                "--trail-pct",
                "40",
                "--audit",
                "--attribution",
            ],
        ),
        ("disabled", ["--rights", "60:400", *study, "--trail-pct", "0"]),
        ("legacy", ["--profit-study", "--audit", "--attribution"]),
    ]:
        p = root / name
        subprocess.run(
            [*defaults, "--out", p, *extra], env=legacy_env(), check=True, stdout=subprocess.DEVNULL
        )
        j = load(p / "summary.json")
        if name in ("audit", "legacy", "trailing", "waves"):
            require(
                j["audited_account_ticks"] == j["accounts"] * j["ticks"],
                "incomplete account audit",
            )
            verify_receipts(p)
        if name == "legacy":
            require(
                not (p / "rights.json").exists() and j["trades"] == 287935,
                "original market changed",
            )
            continue
        stats = verify_rights(p)
        if name == "trailing":
            records = load(p / "profit-bars.json")
            require(
                sum(v["trailing"] for row in records for v in row) > 0,
                "no profitable trail executions",
            )
            require(
                (p / "rights.json").read_bytes()
                == (root / "ordinary" / "rights.json").read_bytes(),
                "bot choices altered entitlement calendar",
            )
            require(
                (p / "regimes.json").read_bytes()
                == (root / "ordinary" / "regimes.json").read_bytes(),
                "bot choices altered regimes",
            )
        elif name == "waves":
            from dividend_market_results import verify_waves

            settings = j["settings"]["five"]
            require(
                settings["growth_waves"]
                and (p / "rights.json").read_bytes()
                == (root / "ordinary" / "rights.json").read_bytes(),
                "long wave changed the schedule",
            )
            m = {
                "calendar": j["ticks"],
                "earners": j["earners"],
                "rights": settings["rights"],
                "multiple": settings["growth"]["multiple"],
            }
            base = root / "ordinary"
            verify_waves(
                m, read_ohlc(base, load(base / "summary.json")), read_ohlc(p, j)
            )
        elif name == "static":
            require(
                stats["switches"] == 0 and stats["ever"] == [120] * 5,
                "frozen calendar changed",
            )
        else:
            require(min(stats["regained"]) > 0, "never re-enters")
            for f in [
                "bars.json",
                "activity.json",
                "regimes.json",
                "accounts.jsonl",
                "rights.json",
            ]:
                require(
                    (p / f).read_bytes() == (root / "ordinary" / f).read_bytes(),
                    f"observer altered {f}",
                )
        if name != "ordinary":
            for s, series in enumerate(load(p / "profit-bars.json")):
                require(
                    series[-1]["rights_held"] == stats["held"][s],
                    "last eligible inventory",
                )
            if name in ("audit", "disabled"):
                for f in [
                    "profit-bars.json",
                    "profit-orders.jsonl",
                    "rights-flow.jsonl",
                ]:
                    require(
                        (p / f).read_bytes() == (root / "observed" / f).read_bytes(),
                        "audit mismatch",
                    )
        print(name, j["trades"], stats)

    def events(p):
        with (root / p / "rights-flow.jsonl").open(encoding="utf8") as f:
            return [
                (e["tick"], e["account"], e["stock"], e["grant"])
                for e in map(json.loads, f)
            ]

    actual = events("observed")
    require(
        actual == events("static")
        and len(actual) == 2 * len(load(root / "observed" / "rights.json")["swaps"]),
        "incorrect comparison calendar",
    )
    for k in ["100:10", "50:1", "0:300", "60:abc"]:
        require(
            subprocess.run(
                [*defaults, "--out", root / "reject", "--rights", k],
                env=legacy_env(),
                capture_output=True,
                check=False,
            ).returncode
            != 0,
            "bad rights accepted",
        )
    order_filter(exe, root)
    if threads:
        parallel_market(exe, root, threads)
    print(
        "Ordinary mode, trace, full audit, frozen rights, trailing, waves and legacy receipts verified."
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--exe", type=Path, required=True)
    p.add_argument("--keep", type=Path)
    p.add_argument(
        "--parallel-check",
        type=int,
        default=0,
        choices=(0, 2, 4),
        help="also audit one threaded market with cash entry and merit succession",
    )
    a = p.parse_args()
    if a.parallel_check:
        import os

        require(
            os.name != "nt" or a.parallel_check <= max(1, (os.cpu_count() or 1) // 2),
            "worker budget",
        )
    if a.keep:
        a.keep.mkdir(exist_ok=False, parents=True)
        check(a.exe, a.keep, a.parallel_check)
    else:
        with TemporaryDirectory() as folder:
            check(a.exe, Path(folder), a.parallel_check)


if __name__ == "__main__":
    main()
