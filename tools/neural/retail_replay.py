"""Project a compact, offline full-model comparison from the recorded branches."""

import json
import sys
from pathlib import Path

from retail_report import read
from retail_run import PLAN, ROOT, build, os, simulate, windows_build_budget


def compact(bar):
    return (
        [bar[k] for k in ("o", "h", "l", "c", "v", "whale")]
        + bar["open"]
        + bar["close"]
        + bar["loss"]
        + bar["stop"]
        + [bar["oi"]]
    )


def export(folder, dest):
    data = {}
    for code, mode, seed, d in read(folder):
        if mode != "full":
            continue
        data.setdefault(code, {})[seed] = {
            "pre": list(map(compact, d["pre"])),
            **{k: list(map(compact, v)) for k, v in d["runs"]},
        }
    assert all(len(data[c]) == 32 for c in PLAN["products"])
    html = Path(__file__).with_suffix(".html").read_text("utf8")
    dest.write_text(
        html.replace("/*RECORDS*/", json.dumps(data, separators=(",", ":"))), "utf8"
    )


if __name__ == "__main__":
    if os.name == "nt":
        windows_build_budget()
    folder = Path(sys.argv[1])
    if folder.is_dir():
        export(folder, ROOT / "docs/retail-v2/replay.html")
    else:
        build()
        code = sys.argv[1]
        variant = sys.argv[2]
        seed = int(sys.argv[3])
        dest = Path(sys.argv[4])
        d = json.loads(
            simulate(
                code,
                [
                    {
                        "variant": variant,
                        "seed": seed,
                        "protection": int(sys.argv[5]) if len(sys.argv) > 5 else 0,
                    }
                ],
            )[0]
        )
        with dest.open("x", encoding="utf8") as f:
            json.dump(d, f, separators=(",", ":"))
        print(dest)
