"""Embed the full summary and the first two seeds, independently of outcome."""

import base64
import gzip
import json
import sys
from pathlib import Path

from period_run import ROOT, verify


def generate(root, dest):
    report = json.loads((root / "results.json").read_text("utf8"))
    info = report["manifest"]
    tracks = {}
    for code in info["codes"]:
        for seed in info["seeds"][:2]:
            with gzip.open(root / f"{code}-{seed}.json.gz") as f:
                d = json.load(f)
            verify(d, seed)
            paths = {}
            for m in d["modes"]:
                for shock, rows in m["trials"]:
                    paths[m["regime"] + ("_whale" if shock else "")] = {
                        r["rule"]: r["path"] for r in rows
                    }
            tracks[f"{code}-{seed}"] = paths
    template = Path(__file__).with_suffix(".html").read_text("utf8")
    data = json.dumps(
        {"stats": report["strategies"], "tracks": tracks}, separators=(",", ":")
    ).encode()
    payload = base64.b64encode(gzip.compress(data, mtime=0)).decode()
    dest.parent.mkdir(exist_ok=True, parents=True)
    dest.write_text(template.replace("__DATA__", payload), "utf8")


if __name__ == "__main__":
    generate(Path(sys.argv[1]), ROOT / "docs/retail-v4/replay.html")
