"""Sequential release benchmark and exact protocol comparison for the trading world."""

import argparse
import hashlib
import json
import os
import platform
import subprocess
import tempfile
from contextlib import contextmanager
from dataclasses import asdict, replace
from pathlib import Path
from statistics import median
from time import perf_counter

from tools.build_release import windows_build_budget

from .scenario import BIN, BOOK, CODES, EXECUTIONS, MODELS, MODES, ROOT, Scenario


def peak_mib(proc):
    """Peak working set of this Rust worker only. No OS-wide tracing."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes.wintypes import DWORD, HANDLE

    class Counters(ctypes.Structure):
        _fields_ = [
            ("cb", DWORD),
            ("faults", DWORD),
            ("peak", ctypes.c_size_t),
            ("rest", ctypes.c_size_t * 7),
        ]

    counters = Counters()
    size = ctypes.sizeof(counters)
    api = ctypes.WinDLL("psapi", use_last_error=True)
    if not api.GetProcessMemoryInfo(
        HANDLE(int(proc._handle)), ctypes.byref(counters), size
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    return round(counters.peak / 2**20, 2)


@contextmanager
def worker(binary, operation, scene):
    """Pipe the production protocol. No HTTP server, browser, or user session."""
    with tempfile.TemporaryFile() as log:
        with subprocess.Popen(
            [binary, operation, MODELS, scene.code, BOOK],
            cwd=ROOT,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=log,
        ) as proc:

            def request(command, replies=1):
                proc.stdin.write(json.dumps(command).encode() + b"\n")
                proc.stdin.flush()
                result = []
                for _ in range(replies):
                    line = proc.stdout.readline()
                    if not line:
                        log.seek(0)
                        raise RuntimeError(log.read(2000).decode(errors="replace"))
                    result.append(line)
                return result

            try:
                yield proc, request
            finally:
                proc.stdin.close()
        if proc.returncode:
            log.seek(0)
            raise RuntimeError(log.read(2000).decode(errors="replace"))


def parse(reply):
    state = json.loads(reply)
    if "error" in state:
        raise ValueError(state["error"])
    return state


def measure_reuse(binary, scene, independent):
    """Compare production restart and grouping to independent warm-ups.

    Only the candidate needs to speak "restart" or accept mixed directions.
    The reference can be an older binary or the very same release build.
    """
    seconds, signatures = {}, {}
    mode = MODES[(MODES.index(scene.mode) + 1) % len(MODES)]
    other_seed = scene.seed % (2**31 - 1) + 1
    visits = [
        ("switch", replace(scene, mode=mode)),
        ("new_seed", replace(scene, seed=other_seed, mode=mode)),
        ("return", scene),
    ]
    with worker(binary, "player", scene) as (_, request):
        opening = request(scene.job())
        limit = parse(opening[0])["last"] + 50
        order = request({"op": "order", "signed": 500, "limit": limit, "rest": False})
        if not parse(order[0])["account"]["traded"]:
            raise ValueError("switch test did not open a position")

        def check_opening(name, start, reply, send):
            # Time the opening only. Hash its next 30 minutes as well to
            # catch stale policy or account state invisible at first quote.
            seconds[name] = perf_counter() - start
            if (reply == opening) != (name != "new_seed"):
                raise ValueError(f"unexpected opening after {name}")
            digest = hashlib.sha256(reply[0])
            for i in range(1, 4):
                line = send({"op": "advance", "steps": 1200})[0]
                if parse(line)["step"] != 1200 * i:
                    raise ValueError("invalid clock after restart")
                digest.update(line)
            signatures[name] = digest.hexdigest()

        for name, target in visits:
            start = perf_counter()
            if independent:
                with worker(binary, "player", target) as (_, fresh):
                    check_opening(name, start, fresh(target.job()), fresh)
            else:
                reply = request(
                    {"op": "restart", "seed": target.seed, "mode": target.mode}
                )
                check_opening(name, start, reply, request)

    jobs = [dict(scene.job(), shock=500, direction=side) for side in (1, -1)]
    start = perf_counter()
    with worker(binary, "plans", scene) as (_, request):
        rows = (
            [request(job)[0] for job in jobs]
            if independent
            else request(jobs, len(jobs))
        )
        directions = perf_counter() - start
        for job, row in zip(jobs, rows, strict=True):
            result = parse(row)
            if (
                result["job"] != job
                or len(result["idle"]) != 480
                or len(result["shock"]) != 120
            ):
                raise ValueError("incomplete impulse experiment")
    seconds["directions"] = directions
    signatures["directions"] = hashlib.sha256(b"".join(rows)).hexdigest()
    return {"seconds": seconds, "sha256": signatures, "peak_mib": None}


def measure(binary, scene, suite):
    seconds = {}
    signatures = {}

    def stop(name, start, replies):
        seconds[name] = perf_counter() - start
        # Hash after stopping the clock. All messages, not only the final mark.
        signatures[name] = hashlib.sha256(b"".join(replies)).hexdigest()

    if suite in ("desk", "both"):
        start = perf_counter()
        with worker(binary, "player", scene) as (proc, request):
            first = request(scene.job())
            stop("open", start, first)
            initial = parse(first[0])
            end = initial["end"]
            if len(initial["warm"]) != scene.job()["warm"] * 6 or end != 480 * 120:
                raise ValueError("incomplete warm-up or unexpected session length")

            def advance(steps):
                return request({"op": "advance", "steps": steps})

            start = perf_counter()
            replies = [advance(1200)[0] for _ in range(48)]
            stop("watch", start, replies)
            for i, reply in enumerate(replies, 1):
                state = parse(reply)
                if state["step"] != i * 1200 or state["live"] != state["idle"]:
                    raise ValueError("control diverged before the first order")

            start = perf_counter()
            reset = request({"op": "reset"})
            stop("reset", start, reset)
            if reset != first:
                raise ValueError("reset did not restore the identical opening")
            # Intervene inside an unfinished minute and candle. Exercise both
            # branches and the full live clock, including the 30m boundaries.
            start = perf_counter()
            replies = advance(73)
            limit = parse(replies[-1])["last"] + 50
            replies += request(
                {"op": "order", "signed": 500, "limit": limit, "rest": False}
            )
            replies += advance(1125)
            limit = max(1, parse(replies[-1])["last"] - 50)
            replies += request({"op": "close", "limit": limit})
            replies += [advance(1200)[0] for _ in range(47)]
            stop("trade", start, replies)
            for reply in replies:
                state = parse(reply)
            if state["step"] != end or not state["account"]["traded"]:
                raise ValueError("incomplete session or no executed trade")

            start = perf_counter()
            sync = request({"op": "state"})
            stop("sync", start, sync)
            if parse(sync[0])["step"] != end:
                raise ValueError("missing closing state")
            memory = peak_mib(proc)
    else:
        memory = None

    if suite in ("batch", "both"):
        jobs = [replace(scene, mode=mode).job() for mode in MODES]
        start = perf_counter()
        with worker(binary, "plans", scene) as (proc, request):
            rows = request(jobs, len(jobs))
            stop("matrix", start, rows)
            for job, line in zip(jobs, rows, strict=True):
                trial = parse(line)
                if trial["job"] != job or len(trial["idle"]) != 480:
                    raise ValueError("incomplete batch")
            if memory is None:
                memory = peak_mib(proc)
    return {"seconds": seconds, "sha256": signatures, "peak_mib": memory}


def compare(reference, trial):
    before, after = reference["sha256"], trial["sha256"]
    if before != after:
        changed = sorted(
            key
            for key in before.keys() | after.keys()
            if before.get(key) != after.get(key)
        )
        raise ValueError(f"protocol output changed in {changed}")


def saved_signatures(report, scene):
    """A reference may be a full --out report or just its per-scene digests."""
    for group in report["results"]:
        # Missing switches in archived reports always mean the original desk.
        if {
            "execution": "tasks",
            "crowd": False,
            "operator": "manual",
            **group["scene"],
        } == asdict(scene):
            return group["sha256"]
    raise ValueError(f"no reference for {scene}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=BIN)
    parser.add_argument("--baseline", type=Path, help="Second release build to compare")
    parser.add_argument("--codes", nargs="+", choices=CODES, default=["p"])
    parser.add_argument("--mode", choices=MODES, default=Scenario.mode)
    parser.add_argument("--execution", choices=EXECUTIONS, default=Scenario.execution)
    parser.add_argument("--seed", type=int, default=Scenario.seed)
    parser.add_argument(
        "--suite",
        choices=["desk", "batch", "both", "reuse"],
        default="both",
        help="both runs desk and batch. reuse compares fresh warm-ups (baseline) to restart and paired directions (candidate)",
    )
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--out", type=Path)
    parser.add_argument(
        "--reference",
        type=Path,
        help="Verify all requested responses against a saved report",
    )
    args = parser.parse_args(argv)
    if args.repeat < 1 or len(set(args.codes)) != len(args.codes):
        parser.error("need a positive repeat count and distinct products")
    if args.suite == "reuse" and args.baseline is None:
        args.baseline = args.binary
    if os.name == "nt":
        windows_build_budget()
    builds = {"candidate": args.binary.resolve()}
    if args.baseline:
        builds = {"baseline": args.baseline.resolve(), **builds}
    for path in builds.values():
        if not path.is_file():
            parser.error(
                f"missing release binary {path}. Build with cargo build --release -p market --bin retail-lab"
            )
    saved = None
    if args.reference:
        if args.out and args.out.resolve() == args.reference.resolve():
            parser.error("choose a different output path to preserve the reference")
        saved = json.loads(args.reference.read_text(encoding="utf8"))
    report = {
        "platform": platform.platform(),
        "cpu": platform.processor(),
        "suite": args.suite,
        "repeat": args.repeat,
        "workers": 1,
        "builds": {
            name: {
                "path": str(path),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
            for name, path in builds.items()
        },
        "results": [],
    }
    for code in args.codes:
        scene = Scenario(code, args.seed, args.mode, args.execution)
        reference = None
        expected = saved_signatures(saved, scene) if saved is not None else None
        runs = []
        for i in range(args.repeat):
            order = list(builds.items())
            if i % 2:
                order.reverse()
            for name, binary in order:
                sample = (
                    measure_reuse(binary, scene, independent=name == "baseline")
                    if args.suite == "reuse"
                    else measure(binary, scene, args.suite)
                )
                if reference is None:
                    reference = sample
                    if expected is not None:
                        # A full report can also verify a desk-only or batch-only run.
                        wanted = {k: expected.get(k) for k in sample["sha256"]}
                        compare({"sha256": wanted}, sample)
                compare(reference, sample)
                metrics = {k: round(v, 4) for k, v in sample["seconds"].items()}
                print(code, i + 1, name, metrics, sample["peak_mib"], flush=True)
                runs.append(
                    {
                        "build": name,
                        "seconds": sample["seconds"],
                        "peak_mib": sample["peak_mib"],
                    }
                )
        stats = {}
        for name in builds:
            group = [x for x in runs if x["build"] == name]
            stats[name] = {
                k: median(x["seconds"][k] for x in group) for k in group[0]["seconds"]
            }
            if group[0]["peak_mib"] is not None:
                stats[name]["peak_mib"] = median(x["peak_mib"] for x in group)
        print(code, "median", stats, flush=True)
        report["results"].append(
            {
                "scene": asdict(scene),
                "sha256": reference["sha256"],
                "runs": runs,
                "median": stats,
            }
        )
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
