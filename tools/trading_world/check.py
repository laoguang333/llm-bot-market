"""Run the futures tests. Use --audit for release replay against local archives."""

import argparse
import os
import subprocess
import sys

from tools.build_release import windows_build_budget

from .scenario import ROOT


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--audit",
        action="store_true",
        help="Also check all five products with account and queue audits (requires local data)",
    )
    parser.add_argument(
        "--research",
        action="store_true",
        help="Also run feature, execution and scoring tests (requires research dependencies)",
    )
    args = parser.parse_args(argv)
    jobs = windows_build_budget() if os.name == "nt" else os.cpu_count() or 1
    env = {**os.environ, "RUSTC_WRAPPER": "", "RUST_TEST_THREADS": str(jobs)}
    env.pop("RETAIL_PLAYER_AUDIT", None)

    def run(*cmd):
        print(">", *cmd, flush=True)
        subprocess.run(cmd, cwd=ROOT, check=True, env=env)

    rust = ["--locked", "-j", str(jobs), "-p", "market"]
    run("cargo", "test", *rust, "--lib", "--bin", "retail-lab")
    run("node", "--test", "tools/player/chart.test.js")
    if args.audit:
        run("cargo", "build", "--release", *rust, "--bin", "retail-lab")
        env["RETAIL_PLAYER_AUDIT"] = "1"
    run(
        sys.executable,
        "-B",
        "-m",
        "unittest",
        "tools.trading_world.test_player",
        "tools.trading_world.test_bench",
        "tools.trading_world.test_behavior",
    )
    if args.research:
        run("node", "--test", "tools/trading_world/liquidity/curves.test.js")
        run("node", "--test", "docs/retail-behavior/report.test.js")
        run("node", "--test", "docs/retail-divergence/study.test.js")
        for key in ["OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"]:
            env[key] = "1"
        env["PYTHONPATH"] = os.pathsep.join(
            filter(None, (str(ROOT / "tools/neural"), env.get("PYTHONPATH")))
        )
        run(
            sys.executable,
            "-B",
            "-m",
            "unittest",
            "tools.trading_world.liquidity.test_liquidity",
            "tools.trading_world.divergence.test_divergence",
            *(
                f"tools/neural/test_{suite}.py"
                for suite in ("horizons", "ladder", "retrieval", "trajectory", "cohort")
            ),
        )
