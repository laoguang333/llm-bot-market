"""五股私人分红市场的快速体验与回归。完整参数见 dividend-lab --help。"""

import argparse
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from script import PROJECT_ROOT


def jobs():
    available = getattr(os, "process_cpu_count", os.cpu_count)() or 1
    if os.name == "nt":
        available = max(1, available // 2)
    return min(4, available)


def run(*command, **settings):
    env = os.environ.copy()
    env.pop("DIVIDEND_LAB_OUTPUT", None)
    env.update(settings)
    print("+", subprocess.list2cmdline(command), flush=True)
    subprocess.run(command, check=True, env=env, cwd=PROJECT_ROOT)


def demo(out, seed, board=False):
    if out is None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        out = Path("runs/dividend-lab") / f"demo-{stamp}"
    if (PROJECT_ROOT / out).exists():
        raise FileExistsError(f"请给本局使用新目录，已有 {out}")
    print("演示局用 800 个普通账户、2 个交易日。日线策略尚未预热。", flush=True)
    run(
        "cargo",
        "run",
        "--release",
        "--locked",
        "-j",
        str(jobs()),
        "--",
        "--five-world",
        "--learners",
        "800",
        "--ticks",
        "2400",
        "--seed",
        str(seed),
        "--threads",
        "1",
        "--out",
        str(out),
    )
    print("本局摘要", PROJECT_ROOT / out / "summary.json")
    if board:
        run(sys.executable, "-B", "-m", "script", "board", str(out))


def check(full):
    # Build and test serially. Do not run separate Cargo commands in parallel on Windows.
    flags = ["--workspace", "--locked", "-j", str(jobs())]
    run("cargo", "test", *flags, RUST_TEST_THREADS="1")
    test_env = dict.fromkeys(
        (
            "OPENBLAS_NUM_THREADS",
            "MKL_NUM_THREADS",
            "OMP_NUM_THREADS",
            "RAYON_NUM_THREADS",
        ),
        "1",
    )
    if full:
        run("cargo", "test", *flags, "--all-features", RUST_TEST_THREADS="1")
        target = Path(os.environ.get("CARGO_TARGET_DIR", "target"))
        run(
            "cargo",
            "build",
            "--release",
            "--locked",
            "-j",
            str(jobs()),
            "--bin",
            "dividend-lab",
            "--target-dir",
            str(target),
        )
        binary = "dividend-lab.exe" if os.name == "nt" else "dividend-lab"
        test_env["DIVIDEND_TEST_EXE"] = str(
            (PROJECT_ROOT / target / "release" / binary).resolve(strict=True)
        )
        run(
            sys.executable,
            "-B",
            "-c",
            "import duckdb, pyarrow, numpy, matplotlib",
            **test_env,
        )
    run(
        sys.executable,
        "-B",
        "-m",
        "unittest",
        "discover",
        "-s",
        "script/tests",
        "-t",
        ".",
        PYTHONUTF8="1",
        **test_env,
    )
    run("node", "script/tests/test_dividend_fund_candles.js")
    run("node", "script/tests/test_dividend_workbench.js")
    if full:
        for report in ("index.html", "long/index.html"):
            run(
                "node",
                "script/tests/test_dividend_wave.js",
                f"docs/dividend/research/wave/{report}",
            )
        run(
            "node",
            "script/tests/test_dividend_trend.js",
            "docs/dividend/research/wave/trend/index.html",
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    short = commands.add_parser("demo", help="构建 release 并运行两日演示局")
    short.add_argument(
        "--out", type=Path, help="新目录，默认使用 runs/dividend-lab 下的独立目录"
    )
    short.add_argument("--seed", type=int, default=569999045)
    short.add_argument("--board", action="store_true", help="结算后额外生成离线复盘看板")
    board = commands.add_parser("board", help="从已结算局或只读索引导出多周期复盘看板")
    if sys.argv[1:2] == ["board"]:
        # Keep the stand-alone demo free of analysis dependencies.
        from script.dividend.replay import workbench

        workbench.add_arguments(board)
    tests = commands.add_parser("check", help="依次验证 Rust、Python 和离线回放")
    tests.add_argument(
        "--full", action="store_true", help="另测全部审计特性和 release 存储接口"
    )
    args = parser.parse_args()
    try:
        if args.action == "demo":
            demo(args.out, args.seed, args.board)
        elif args.action == "board":
            workbench.export(args)
        else:
            check(args.full)
    except subprocess.CalledProcessError as error:
        return error.returncode
    except (OSError, ValueError) as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    sys.exit(main())
