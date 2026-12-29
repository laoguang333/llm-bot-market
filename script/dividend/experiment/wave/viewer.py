"""Offline paired path explorer. Aggregates retain every attempted wave."""

import json
import re
from pathlib import Path

from script.dividend.replay.workbench import chart_assets


def replay_assets(chunks):
    """Use the same timeline and clock for two- and three-branch experiments."""
    base = Path(__file__).parent
    return {
        **chart_assets(),
        "PANELSTYLE": (base / "paired.css").read_text(encoding="utf8").rstrip(),
        "TIMELINE": (base / "timeline.html").read_text(encoding="utf8").rstrip(),
        "PAIRED": Path(__file__).with_name("paired.js").read_text(encoding="utf8"),
        "CHUNKS": "\n".join(
            f'<script type="application/octet-stream" id="bars-{key}">{payload}</script>'
            for key, payload in chunks.items()
        ),
    }


def render(rows, dest, chunks, *, long=False):
    from .summary import LABELS

    wait = 2160 if long else 600
    fields = [
        "seed",
        "at",
        "stock",
        "price",
        "kind",
        "edge",
        "pivot",
        "ret",
        "recent",
        "volume",
        "qty",
        "smooth",
        "native_smooth",
        "steps",
        "stop",
        "early",
        "late",
        "base_late",
        "delta_late",
        "reverse1",
        "carry",
        "half",
        f"continuous{wait}",
        "fees",
        "net",
        "cash",
        "absolute",
        "excess",
        "flow",
        "base_flow",
        "exit_qty",
    ]
    arms = {}
    for r in rows:
        key = (r["accounts"], r["cap"], r["slope"], r["side"])
        group = arms.setdefault(key, [])
        obj = {k: r[k] if k == "kind" else round(float(r[k]), 5) for k in fields}
        for k in ("history", "path", "base_path"):
            obj[k] = [round(float(v), 3) for v in r[k].split()]
        group.append(obj)
    # Per-trial cards need scalars only. Retain just one mean path per group.
    data = [
        {"n": n - 7, "q": q, "s": s, "d": d, "rows": arms[n, q, s, d]}
        for n, q, s, d in sorted(arms, key=lambda k: (-k[0], -k[2], -k[3]))
    ]
    for arm in data:
        arm["means"] = {}
        for kind in sorted({r["kind"] for r in arm["rows"]}):
            group = [r for r in arm["rows"] if r["kind"] == kind]
            arm["means"][kind] = {
                field: [
                    round(sum(col) / len(group), 6)
                    for col in zip(*(r.pop(field) for r in group), strict=True)
                ]
                for field in ("history", "path", "base_path")
            }
    kinds = {r["kind"] for r in rows}
    js = json.dumps(
        {"labels": {k: v for k, v in LABELS.items() if k in kinds}, "arms": data},
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )
    template = Path(__file__).with_name("view.html").read_text(encoding="utf8")
    parts = {
        **replay_assets(chunks),
        "WAIT": str(wait),
        "LATE": f"{wait - 119}～{wait}",
        "STUDY": "两日复验" if long else "同局分叉实验",
        "LINK": "../index.html" if long else "long/index.html",
        "OTHER": "返回主实验" if long else "两日复验",
    }
    template = template.replace("/*DATA*/", js)
    page = re.sub(r"%%([A-Z]+)%%", lambda m: parts[m[1]], template)
    (dest / "index.html").write_text(page, encoding="utf8", newline="\n")
