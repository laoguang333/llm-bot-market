"""Isolated S2 intervention study. The original Rust workspace is never patched.

The replay uses the current single-thread dividend-lab and a throwaway copy
of its crates under runs/. A no-op replay must equal the original market.
All treatments are S2-only. Never launch these builds as the ordinary lab.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from dividend_lab import DEFAULT, ROOT, digest
from dividend_pressure import jobs
from dividend_pressure_inspect import Inspection, check_timeline
from dividend_windows import read

SEED = 37200006
MARKET = next(m for m in jobs("horizon") if m.seed == SEED)
TARGET = Inspection(**(vars(MARKET) | {"selected": 1}))
CONTROL = (
    "unchanged",
    "no_trend_bid",
    "no_chase",
    "no_new_chase",
    "ioc",
    "rotate",
    "no_profit",
    "freeze",
)
PULSE = ("private_fast", "group_fast", "private_slow", "group_slow")
BALANCED = ("paired_slow", "opposed_slow")
LATE = {
    "unchanged": 15000,
    "freeze_late": 13180,
    "no_profit_at_peak": 13250,
    "capacity": 13240,
    "capacity_at_peak": 13250,
    "rotate_early": 13180,
}
START = {
    "unchanged": 15000,
    "no_trend_bid": 13000,
    "no_chase": 13000,
    "no_new_chase": 13180,
    "ioc": 13180,
    "rotate": 13250,
    "no_profit": 13180,
    "freeze": 13000,
}
SAME = ("bars.json", "pressure.json", "flows.json", "activity.json", "accounts.jsonl")


def require(ok, why):
    if not ok:
        raise RuntimeError(why)


def replace_in_copy(folder, name, pairs):
    f = folder / "crates" / name
    text = f.read_text(encoding="utf8")
    for source, new in pairs:
        require(text.count(source) == 1, "unexpected source: " + source)
        text = text.replace(source, new)
    f.write_text(text, encoding="utf8")


def prepare(root, late=False, balanced=False):
    build = root / "isolated"
    build.mkdir(parents=True, exist_ok=False)
    paths = (
        subprocess.check_output(
            ["git", "ls-files", "-z", "--", "Cargo.toml", "Cargo.lock", "crates"],
            cwd=ROOT,
        )
        .decode()
        .split("\0")
    )
    for path in filter(None, paths):
        dst = build / path
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / path, dst)
    # No new observations, changes in allocation of bot clocks, or random draws in the original strategies.
    replace_in_copy(
        build,
        "bots/src/dividend_lab/styles.rs",
        [
            (
                "use Style::*;",
                """use Style::*;
fn s2_arm() -> &'static str {
    static ARM: std::sync::OnceLock<String> = std::sync::OnceLock::new();
    ARM.get_or_init(|| std::env::var("S2_REPLAY").expect("isolated replay"))
}""",
            )
        ],
    )
    replace_in_copy(
        build,
        "bots/src/dividend_lab/styles/rush.rs",
        [
            (
                "if !can_enter || (breakout && p < w.high) {",
                """if s == 1 && o.tick >= 13000 && (super::s2_arm() == "no_chase" ||
                    (o.tick >= 13180 && super::s2_arm() == "no_new_chase")) {
                continue;
            }
            if !can_enter || (breakout && p < w.high) {""",
            ),
            (
                "if self.settings.fast_exit && t >= self.settings.fast_exit_from {",
                """if self.settings.fast_exit && t >= self.settings.fast_exit_from
                && !(s == 1 && t >= 13250 && super::s2_arm() == "rotate") {""",
            ),
            (
                "&& !self.settings.ioc;",
                """&& !self.settings.ioc
            && !(s == 1 && t >= 13180 && super::s2_arm() == "ioc");""",
            ),
        ],
    )
    replace_in_copy(
        build,
        "bots/src/dividend_lab/styles/quotes.rs",
        [
            (
                "if !self.longs.is_empty() {",
                """if !self.longs.is_empty() && !(s == 1 && o.tick >= 13180 && s2_arm() == "no_profit") {""",
            ),
            (
                "let diff = target - q;",
                """let diff = target - q;
        if self.style == Trend && s == 1 && diff > 0 && o.tick >= 13000 && s2_arm() == "no_trend_bid" {
            return Proposal::Wait;
        }""",
            ),
        ],
    )
    # Freeze the current mean only. In the other interventions apply the
    # same signed extra value to the mean and payment, preserving original noise.
    replace_in_copy(
        build,
        "market/src/dividend_lab.rs",
        [
            (
                "let rotation = self\n            .rotation",
                """static ARM: std::sync::OnceLock<String> = std::sync::OnceLock::new();
        static PULSE: std::sync::OnceLock<Vec<u8>> = std::sync::OnceLock::new();
        let arm = ARM.get_or_init(|| std::env::var("S2_REPLAY").expect("isolated replay"));
        let pulse = if (12000..13000).contains(&t) && (arm.starts_with("private_") || arm.starts_with("group_")) {
            Some(PULSE.get_or_init(|| std::fs::read(std::env::var_os("S2_PULSE").unwrap()).unwrap()))
        } else { None };
        let rotation = self
            .rotation""",
            ),
            (
                "*cell = self.sample(contract, t, path[stock]);",
                """*cell = self.sample(contract, t, path[stock]);
                if stock == 1 {
                    let mut delta = 0;
                    if t >= 13000 && arm == "freeze" {
                        delta = self.sample(contract, 12999, path[stock]).center - cell.center;
                    } else if let Some(seq) = pulse {
                        if contract.cohort != RESILIENT {
                            let index = if contract.cohort == EARLY && arm.starts_with("group_") { self.roles.len() } else { a };
                            delta = if seq[1000 * index + (t as usize - 12000)] == 1 {20} else {-20};
                        }
                    }
                    cell.center += delta;
                    cell.realized += delta;
                }""",
            ),
        ],
    )
    # Retain just the trades around the run-up in matching order for print attribution.
    replace_in_copy(
        build,
        "cli/src/bin/dividend_lab/inspection.rs",
        [
            (
                "let mut ranges = vec!",
                """let mut prints = Vec::new();
        let mut ranges = vec!""",
            ),
            (
                "let (low, high) = &mut ranges[f.tick as usize];",
                """if (12950..13360).contains(&f.tick) {
                prints.push((f.tick, f.qty, record(f, &passive, &takers, slots)));
            }
            let (low, high) = &mut ranges[f.tick as usize];""",
            ),
            (
                "sales.sort_by_key(|r| (r.tick, r.id));",
                """std::fs::write(dir.join("s2_prints.json"), serde_json::to_vec(&prints)?)?;
        sales.sort_by_key(|r| (r.tick, r.id));""",
            ),
        ],
    )
    replace_in_copy(
        build,
        "cli/src/bin/dividend_lab/flows.rs",
        [
            (
                "let mut keys = HashMap::new();",
                """let mut profit_flags = Vec::new();
        let mut keys = HashMap::new();""",
            ),
            (
                "b.trade(buyer, seller, buy_taker, trade.qty);",
                """if s == 1 && (12950..13360).contains(&trade.tick) {
                    profit_flags.push(!buy_taker && seller == 4 && keys.contains_key(&(trade.taker, trade.tick, s)));
                }
                b.trade(buyer, seller, buy_taker, trade.qty);""",
            ),
            (
                'std::fs::write(dir.join("flows.json"),',
                """std::fs::write(dir.join("s2_profit_flags.json"), serde_json::to_vec(&profit_flags)?)?;
        std::fs::write(dir.join("flows.json"),""",
            ),
        ],
    )
    if late:
        replace_in_copy(
            build,
            "market/src/dividend_lab.rs",
            [
                ('t >= 13000 && arm == "freeze"', 't >= 13180 && arm == "freeze_late"'),
                (
                    "self.sample(contract, 12999, path[stock])",
                    "self.sample(contract, 13179, path[stock])",
                ),
            ],
        )
        replace_in_copy(
            build,
            "bots/src/dividend_lab/styles/quotes.rs",
            [
                (
                    'o.tick >= 13180 && s2_arm() == "no_profit"',
                    'o.tick >= 13250 && s2_arm() == "no_profit_at_peak"',
                )
            ],
        )
        replace_in_copy(
            build,
            "bots/src/dividend_lab/styles/rush.rs",
            [
                (
                    't >= 13250 && super::s2_arm() == "rotate"',
                    't >= 13180 && super::s2_arm() == "rotate_early"',
                ),
                (
                    "let b = &o.books[s];\n        let added",
                    """let b = &o.books[s];
        // Enlarge the round target only. Cash, risk, inventory and lot caps remain unchanged.
        let expand = s == 1 && ((t >= 13240 && super::s2_arm() == "capacity")
            || (t >= 13250 && super::s2_arm() == "capacity_at_peak"));
        let capacity = self.watch[s].capacity * if expand { 2 } else { 1 };
        let added""",
                ),
                ("added >= self.watch[s].capacity", "added >= capacity"),
                ("self.watch[s].capacity - added", "capacity - added"),
            ],
        )
    if balanced:
        # Assign every non-protected earner an opposite partner for S2.
        # 480 early vs 480 late, then 240 pairs within the remaining late group.
        # Sort by the contract key to avoid a hand-picked clock/strategy stratum.
        replace_in_copy(
            build,
            "market/src/dividend_lab.rs",
            [
                (
                    '(arm.starts_with("private_") || arm.starts_with("group_"))',
                    '(arm == "paired_slow" || arm == "opposed_slow")',
                ),
                (
                    "let rotation = self\n            .rotation",
                    """static PAIRS: std::sync::OnceLock<Vec<(usize, i32)>> = std::sync::OnceLock::new();
        let pairs = pulse.map(|_| PAIRS.get_or_init(|| {
            let ordered = |kind| {
                let mut selected = (0..self.roles.len()).filter(|&i| {
                    self.roles[i] == Role::Earner && self.contracts[i * self.width + 1].cohort == kind
                }).collect::<Vec<_>>();
                selected.sort_unstable_by_key(|&i| self.contracts[i * self.width + 1].key);
                selected
            };
            let first = ordered(EARLY);
            let rest = ordered(LATE);
            assert_eq!((first.len(), rest.len(), self.earners), (480, 960, 1600));
            let mut map = vec![(0, 0); self.roles.len()];
            for k in 0..720 {
                let a = if k < 480 { first[k] } else { rest[k] };
                let b = if k < 480 { rest[k] } else { rest[k+240] };
                let row = if k < 480 && arm == "opposed_slow" { self.roles.len() } else { a };
                map[a] = (row, 1);
                map[b] = (row, -1);
            }
            map
        }));
        let mut net = 0;
        let rotation = self
            .rotation""",
                ),
                (
                    """let index = if contract.cohort == EARLY && arm.starts_with("group_") { self.roles.len() } else { a };
                            delta = if seq[1000 * index + (t as usize - 12000)] == 1 {20} else {-20};""",
                    """let (index, sign) = pairs.unwrap()[a];
                            assert_ne!(sign, 0);
                            delta = sign * if seq[1000 * index + (t as usize - 12000)] == 1 {20} else {-20};
                            net += delta;""",
                ),
                ("f.tick = t;", "assert_eq!(net, 0);\n        f.tick = t;"),
            ],
        )
    subprocess.run(
        [
            "cargo",
            "build",
            "--locked",
            "--offline",
            "--release",
            "-j",
            "3" if late else "5",
            "-p",
            "cli",
            "--bin",
            "dividend-lab",
        ],
        cwd=build,
        check=True,
        env=dict(os.environ, CARGO_TARGET_DIR=str(build / "target")),
    )
    print(
        "Isolated release", digest(build / "target/release" / DEFAULT.name), flush=True
    )


def run_args(executable, source, dest):
    return [
        str(executable),
        "--scenario",
        str(source.parent / "quiet.toml"),
        "--out",
        str(dest),
        *TARGET.args(),
    ]


def paired_input(src):
    manifest = read(src.parent / "manifest.json")
    require(
        src.name == MARKET.name and manifest["plan"] == "horizon",
        "expected original S2 market",
    )
    for name, h in manifest["runs"][src.name]["hashes"].items():
        require(digest(src / name) == h, "changed baseline " + name)
    require(read(src / "summary.json")["args"][4:] == MARKET.args(), "different market")
    require(
        (src.parent / "quiet.toml").read_text(encoding="utf8") == MARKET.source(),
        "scenario changed",
    )
    return manifest["binary"]


def make_pulse(root, arm, rep):
    """Exactly 500 positive and 500 negative increments for each affected earner.
    Keep non-early rows identical across group and private arms. The final
    row replaces all early draws together only in the group condition.
    """
    length = 100 if arm.endswith("_slow") else 1
    n = 1000 // length
    rng = np.random.default_rng([SEED, rep, length])
    period = np.tile(np.arange(n, dtype=np.int32) % 2, (4005, 1))
    signal = rng.permuted(period, axis=1).repeat(length, axis=1).astype(np.uint8)
    require(
        signal.shape == (4005, 1000) and (signal.sum(axis=1) == 500).all(),
        "unbalanced perturbation",
    )
    path = root / (arm + "-" + str(rep) + ".bin")
    with path.open("xb") as f:
        f.write(signal.tobytes())
    return path


def launch(root, source, arm, rep=0, mask=0):
    exe = (
        DEFAULT
        if arm == "baseline"
        else root / "isolated" / "target/release" / DEFAULT.name
    )
    name = arm if arm not in PULSE + BALANCED else arm + "-" + str(rep)
    dest = root / name
    require(not dest.exists(), f"new directory required {dest}")
    env = dict(os.environ, S2_REPLAY=arm, DIVIDEND_LAB_OUTPUT="legacy")
    if arm in PULSE + BALANCED:
        env["S2_PULSE"] = str(make_pulse(root, arm, rep))
    started = time.perf_counter()
    print("Starting", name, flush=True)
    with subprocess.Popen(
        run_args(exe, source, dest), env=env, stdout=subprocess.DEVNULL
    ) as proc:
        try:
            if sys.platform == "win32" and mask:
                import ctypes

                fn = ctypes.WinDLL(
                    "kernel32", use_last_error=True
                ).SetProcessAffinityMask
                fn.argtypes = (ctypes.c_void_p, ctypes.c_size_t)
                fn.restype = ctypes.c_int
                if not fn(int(proc._handle), mask):
                    raise ctypes.WinError(ctypes.get_last_error())
            require(proc.wait(timeout=1500) == 0, "failed " + name)
        finally:
            if proc.poll() is None:
                proc.kill()
    elapsed = time.perf_counter() - started
    r = read(dest / "summary.json")
    require(
        r["audits"] == 1
        and r["audited_account_ticks"] == 0
        and r["threads"] == 1
        and r["ticks"] == 15000
        and r["seed"] == SEED,
        "unexpected audit or schedule",
    )
    require(
        not any(v["skipped"] or v["bad_debt"] for v in r["groups"].values()),
        "skips or bad debt",
    )
    if arm in ("unchanged", "baseline"):
        for f in SAME:
            require(digest(source / f) == digest(dest / f), "replay failed " + f)
    print(name, round(elapsed, 2), "s", r["trades"], "trades", flush=True)
    return {
        "name": name,
        "seconds": elapsed,
        "trades": r["trades"],
        "binary": digest(exe),
    }


def batch(root, source, names, workers, tag):
    n = os.cpu_count() or 1
    masks = [0] * workers
    if os.name == "nt":
        import ctypes

        process = ctypes.c_size_t()
        all_cpus = ctypes.c_size_t()
        f = ctypes.WinDLL("kernel32", use_last_error=True).GetProcessAffinityMask
        require(
            f(ctypes.c_void_p(-1), ctypes.byref(process), ctypes.byref(all_cpus)),
            "CPU affinity unavailable",
        )
        cpus = [1 << i for i in range(n) if (1 << i) & process.value]
        n = min(len(cpus), max(1, n // 2))
        masks = cpus[:workers]
    require(1 <= workers <= n and workers <= len(names), "worker count outside budget")
    require(not (root / (tag + ".json")).exists(), "batch exists")

    def one(items):
        mask, tasks = items
        return [launch(root, source, arm, rep, mask) for arm, rep in tasks]

    with ThreadPoolExecutor(workers) as pool:
        results = [
            a
            for part in pool.map(
                one, [(m, names[i::workers]) for i, m in enumerate(masks)]
            )
            for a in part
        ]
    (root / (tag + ".json")).write_text(json.dumps(results, indent=2), encoding="utf8")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--source",
        type=Path,
        required=True,
        help="ten-market study root containing horizon/",
    )
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument(
        "--part",
        choices=(
            "baseline",
            "prepare",
            "controls",
            "pulse",
            "late-build",
            "late",
            "balanced-build",
            "balanced",
        ),
        required=True,
    )
    cli.add_argument("--workers", type=int, default=1)
    cli.add_argument("--rep", type=int, default=0)
    opt = cli.parse_args()
    root = opt.out.resolve()
    source = opt.source.resolve() / "horizon" / MARKET.name
    original_exe = paired_input(source)
    if opt.part == "baseline":
        require(digest(DEFAULT) == original_exe, "original binary needed")
        root.mkdir(parents=True, exist_ok=False)
        launch(root, source, "baseline")
        d = root / "baseline"
        check_timeline(
            read(d / "bars.json")["bars"][1],
            read(d / "pressure.json")[1],
            read(d / "inspection.json")["timeline"],
        )
    elif opt.part == "prepare":
        prepare(root)
    elif opt.part == "controls":
        batch(root, source, [(k, 0) for k in CONTROL], opt.workers, "controls")
    elif opt.part == "late-build":
        prepare(root / "late", late=True)
    elif opt.part == "late":
        batch(root / "late", source, [(k, 0) for k in LATE], opt.workers, "late")
    elif opt.part == "balanced-build":
        prepare(root / "balanced", balanced=True)
    elif opt.part == "balanced":
        batch(
            root / "balanced",
            source,
            [("unchanged", 0)] + [(k, i) for i in range(5) for k in BALANCED],
            opt.workers,
            "balanced",
        )
    elif opt.part == "pulse":
        batch(
            root,
            source,
            [(k, opt.rep) for k in PULSE],
            opt.workers,
            "pulse-" + str(opt.rep),
        )


if __name__ == "__main__":
    main()
