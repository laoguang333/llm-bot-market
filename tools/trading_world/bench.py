"""Sequential release benchmark and exact protocol comparison for the trading world."""

import argparse
import hashlib
import json
import os
import platform
import subprocess
import tempfile
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from statistics import median
from time import perf_counter

from tools.build_release import windows_build_budget

from .scenario import BIN, BOOK, CODES, MODELS, MODES, ROOT, Scenario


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
        jobs = [Scenario(scene.code, scene.seed, mode).job() for mode in MODES]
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
    if reference["sha256"] != trial["sha256"]:
        changed = [
            name
            for name, value in trial["sha256"].items()
            if reference["sha256"].get(name) != value
        ]
        raise ValueError(f"protocol output changed in {changed}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=BIN)
    parser.add_argument("--baseline", type=Path, help="Second release build to compare")
    parser.add_argument("--codes", nargs="+", choices=CODES, default=["p"])
    parser.add_argument("--mode", choices=MODES, default=Scenario.mode)
    parser.add_argument("--seed", type=int, default=Scenario.seed)
    parser.add_argument("--suite", choices=["desk", "batch", "both"], default="both")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    if args.repeat < 1 or len(set(args.codes)) != len(args.codes):
        parser.error("need a positive repeat count and distinct products")
    if os.name == "nt":
        windows_build_budget()
    builds = {"candidate": args.binary.resolve()}
    if args.baseline:
        builds = {"baseline": args.baseline.resolve(), **builds}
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
        scene = Scenario(code, args.seed, args.mode)
        reference = None
        runs = []
        for i in range(args.repeat):
            order = list(builds.items())
            if i % 2:
                order.reverse()
            for name, binary in order:
                sample = measure(binary, scene, args.suite)
                if reference is None:
                    reference = sample
                compare(reference, sample)
                metrics = {k: round(v, 4) for k, v in sample["seconds"].items()}
                print(code, i + 1, name, metrics, sample["peak_mib"], flush=True)
                runs.append({"build": name, **sample})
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
            {"scene": asdict(scene), "runs": runs, "median": stats}
        )
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
