"""Lossless in-place archival for *completed* NTFS experiments, outside the engine.

Paths and bytes stay readable by existing programs. Never process the whole
workspace, delete files or change the compression policy on a directory.
"""

import argparse
import ctypes
import hashlib
import json
import os
import stat
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SUFFIXES = {
    ".json",
    ".jsonl",
    ".csv",
    ".tsv",
    ".html",
    ".js",
    ".svg",
    ".log",
    ".bin",
    ".npz",
    ".npy",
    ".rows",
    ".curves",
}
EXCLUDE = {"target", ".git", ".venv", "__pycache__", "vendor", "node_modules", "frozen", "archive"}


def allocated(stream):
    """A directory listing may report zero for Windows overlay compressed files."""
    if os.name != "nt":
        return os.fstat(stream.fileno()).st_blocks * 512
    import msvcrt

    info = (ctypes.c_longlong * 3)()
    handle = ctypes.c_void_p(msvcrt.get_osfhandle(stream.fileno()))
    if not ctypes.windll.kernel32.GetFileInformationByHandleEx(
        handle, 1, ctypes.byref(info), ctypes.sizeof(info)
    ):
        raise ctypes.WinError()
    return info[0]


def checked_path(root, name):
    rel = Path(name)
    if (
        not rel.parts
        or rel.anchor
        or ".." in rel.parts
        or any(c in str(name) for c in "*?:")
        or {p.casefold() for p in rel.parts} & EXCLUDE
    ):
        raise ValueError(f"Invalid run-relative path {name!r}")
    p = root / rel
    if p.resolve(strict=True) != p or not p.is_relative_to(root):
        raise ValueError(f"Linked path {p}")
    return p


def candidates(root, batches, minimum, completed_only=False):
    paths = [checked_path(root, name) for name in batches]
    if any(not p.is_dir() or sum(p.is_relative_to(q) for q in paths) != 1 for p in paths):
        raise ValueError("Specify distinct, non-overlapping experiment directories")

    def fail(err):
        raise err

    for batch in paths:
        for folder, dirs, names in os.walk(batch, onerror=fail):
            base = Path(folder)
            dirs[:] = sorted(
                d
                for d in dirs
                if d.casefold() not in EXCLUDE
                and not (base / d).is_symlink()
                and not getattr(os.path, "isjunction", lambda _: False)(base / d)
            )
            if completed_only and "summary.json" not in names:
                continue
            for name in sorted(names):
                path = base / name
                if path.suffix.lower() not in SUFFIXES or path.is_symlink():
                    continue
                s = path.stat()
                if (
                    s.st_size < minimum
                    or not stat.S_ISREG(s.st_mode)
                    or s.st_nlink != 1
                    or not s.st_mode & stat.S_IWRITE
                ):
                    continue
                with path.open("rb") as stream:
                    size = allocated(stream)
                if size < s.st_size:
                    continue
                yield {
                    "path": path.relative_to(root).as_posix(),
                    "batch": batch.relative_to(root).as_posix(),
                    "bytes": s.st_size,
                    "mtime_ns": s.st_mtime_ns,
                    "before": size,
                }


def inspect_file(root, row):
    p = checked_path(root, row["path"])
    with p.open("rb") as fp:
        s = os.fstat(fp.fileno())
        if (
            s.st_size != row["bytes"]
            or s.st_mtime_ns != row["mtime_ns"]
            or s.st_nlink != 1
            or not stat.S_ISREG(s.st_mode)
        ):
            raise ValueError(f"Changed or linked file {p}")
        sha = hashlib.file_digest(fp, "sha256").hexdigest()
        size = allocated(fp)
    if row.get("sha256", sha) != sha:
        raise ValueError(f"SHA-256 mismatch {p}")
    return sha, size


def chunks(rows):
    group, size, chars = [], 0, 0
    for row in rows:
        if size >= 64_000_000 or len(group) >= 24 or chars > 8000:
            yield group
            group, size, chars = [], 0, 0
        group.append(row)
        size += row["bytes"]
        chars += len(row["path"])
    if group:
        yield group


def process(root, batch, action, log):
    if action == "pack":
        for row in batch:
            row["sha256"], row["before"] = inspect_file(root, row)
        log("before", batch)
    elif action == "restore":
        for row in batch:
            inspect_file(root, row)
    if action != "check":
        exe = Path(os.environ["SystemRoot"]) / "System32/compact.exe"
        flags = ["/C", "/EXE:LZX"] if action == "pack" else ["/U", "/EXE"]
        cmd = [exe, "/Q", *flags, *(checked_path(root, r["path"]) for r in batch)]
        result = subprocess.run(cmd, capture_output=True, check=False)
    for row in batch:
        _, row["after"] = inspect_file(root, row)
    if action != "check" and result.returncode:
        raise RuntimeError(
            f"compact failed on {batch[0]['path']}: {(result.stdout + result.stderr)[-1000:]!r}"
        )
    log("verified", batch)


def run(args):
    if os.name != "nt" and args.action in ("pack", "restore"):
        raise ValueError("Windows NTFS required")
    if args.action != "plan" and args.out.exists():
        raise FileExistsError(args.out)
    root = args.root.resolve(strict=True)
    if args.action in ("pack", "plan"):
        rows = list(candidates(root, args.batches, args.min_bytes, args.completed_only))
    else:
        with (args.manifest / "before.jsonl").open(encoding="utf8") as f:
            rows = [json.loads(line) for line in f if line.strip()]
        complete = args.manifest / "complete.json"
        if complete.exists():
            info = json.loads(complete.read_text(encoding="utf8"))
            if (
                info["action"] != "pack"
                or info["files"] != len(rows)
                or info["verified"] != len(rows)
            ):
                raise ValueError("Incomplete pack manifest")
        elif args.action == "restore":
            raise ValueError("Restoration needs a completed pack manifest")
        if len({Path(r["path"]) for r in rows}) != len(rows):
            raise ValueError("Duplicate manifest path")
        for r in rows:
            path = checked_path(root, r["path"])
            if (
                not path.is_relative_to(checked_path(root, r["batch"]))
                or path.suffix.casefold() not in SUFFIXES
            ):
                raise ValueError(f"Unexpected data path {path}")
            if not r.get("sha256"):
                raise ValueError("Missing original checksum")
    if not rows:
        raise ValueError("No eligible files")
    total = sum(r["before"] for r in rows)
    print(f"{len(rows):,} files, {total:,} allocated bytes under {root}", flush=True)
    if args.action == "plan":
        return
    if args.out.resolve().is_relative_to(root):
        raise ValueError("Keep the manifest outside the experiment root")
    args.out.mkdir(parents=True, exist_ok=False)
    lock = threading.Lock()
    start = time.monotonic()
    state = {
        "action": args.action,
        "root": str(root),
        "files": len(rows),
        "planned": total,
        "verified": 0,
        "before": 0,
        "after": 0,
        "groups": {},
    }

    def log(kind, group):
        with lock:
            with (args.out / f"{kind}.jsonl").open("a", encoding="utf8", newline="\n") as f:
                for row in group:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
                f.flush()
                if kind == "before":
                    os.fsync(f.fileno())
            if kind == "verified":
                for row in group:
                    stats = state["groups"].setdefault(
                        row["batch"], {"verified": 0, "before": 0, "after": 0}
                    )
                    for obj in (state, stats):
                        obj["verified"] += 1
                        for name in ("before", "after"):
                            obj[name] += row[name]
            state["seconds"] = round(time.monotonic() - start, 2)
            progress = args.out / "progress.tmp"
            progress.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf8")
            # A monitoring reader can hold the old file briefly on Windows.
            # A stale progress snapshot is harmless. The manifest is durable.
            for _ in range(4):
                try:
                    progress.replace(args.out / "progress.json")
                    break
                except PermissionError:
                    time.sleep(0.05)

    limit = max(1, (os.cpu_count() or 1) // 2)
    with ThreadPoolExecutor(max_workers=min(limit, args.jobs)) as pool:
        results = pool.map(lambda part: process(root, part, args.action, log), chunks(rows))
        for _ in results:
            pass
    if state["verified"] != len(rows):
        raise ValueError("Incomplete verification")
    (args.out / "complete.json").write_text(
        json.dumps(state, ensure_ascii=False, indent=2), encoding="utf8"
    )
    print(json.dumps(state, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("runs"))
    parser.add_argument("--jobs", type=int, default=3)
    sub = parser.add_subparsers(dest="action", required=True)
    for action in ("plan", "pack", "check", "restore"):
        cmd = sub.add_parser(action)
        if action in ("plan", "pack"):
            cmd.add_argument("batches", nargs="+")
            cmd.add_argument("--min-bytes", type=int, default=262144)
            cmd.add_argument(
                "--completed-only",
                action="store_true",
                help="Only include files alongside a finished summary.json",
            )
        else:
            cmd.add_argument("manifest", type=Path, help="Directory written by pack")
        if action != "plan":
            cmd.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.jobs < 1 or getattr(args, "min_bytes", 1) < 1:
        parser.error("jobs and minimum size must be positive")
    run(args)


if __name__ == "__main__":
    main()
