"""Check a completed dividend-lab-v2 run against its archived fingerprints."""

import argparse
import hashlib
import json
from pathlib import Path


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def summary_digest(summary):
    # CLI arguments include the output path. The manifest stores the command
    # separately. Wall-clock counters can vary even with identical fills.
    data = {
        k: v
        for k, v in summary.items()
        if k
        not in {
            "args",
            "engine_seconds",
            "through_match_seconds",
            "through_report_seconds",
        }
    }
    data["groups"] = {
        name: {k: v for k, v in row.items() if k != "over_budget"}
        for name, row in summary["groups"].items()
    }
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="Existing run directory")
    folder = parser.parse_args().output
    archive = Path(__file__).resolve().parent
    manifest = json.loads((archive / "manifest.json").read_bytes())
    summary = json.loads((folder / "summary.json").read_bytes())
    for run in manifest["runs"]:
        if all(summary[k] == run[k] for k in ("ticks", "seed", "accounts", "threads")):
            break
    else:
        raise SystemExit(
            "Unknown run. See manifest.json for participant counts, seed and ticks."
        )
    bad = []
    if digest(archive / manifest["scenario"]) != manifest["scenario_sha256"]:
        bad.append("archived scenario")
    for name, expected in run["economic_sha256"].items():
        path = folder / name
        if not path.is_file() or digest(path) != expected:
            bad.append(name)
    if summary_digest(summary) != run["summary_normalized_sha256"]:
        bad.append("summary.json (normalized)")
    if bad:
        raise SystemExit("Missing or changed: " + ", ".join(bad))
    print(
        f"OK {run['name']}: {summary['trades']:,} trades, "
        f"{len(run['economic_sha256'])} files and normalized summary match."
    )


if __name__ == "__main__":
    main()
