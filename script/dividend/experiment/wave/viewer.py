"""Offline paired path explorer. Aggregates retain every attempted wave."""

import json
from pathlib import Path


def render(rows, dest):
    from .summary import LABELS

    fields = [
        "seed",
        "at",
        "stock",
        "price",
        "kind",
        "edge",
        "extreme",
        "pivot",
        "ret",
        "recent",
        "volume",
        "qty",
        "smooth",
        "native_smooth",
        "steps",
        "drawdown",
        "stop",
        "early",
        "late",
        "base_stop",
        "base_early",
        "base_late",
        "delta_stop",
        "delta_late",
        "reverse1",
        "carry",
        "half",
        "continuous600",
        "fees",
        "net",
        "cash",
        "absolute",
        "excess",
        "flow",
        "base_flow",
        "funds",
        "base_funds",
        "value",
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
    data = [
        {"n": n - 7, "q": q, "s": s, "d": d, "rows": arms[n, q, s, d]}
        for n, q, s, d in sorted(arms, key=lambda k: (-k[0], -k[2], -k[3]))
    ]
    js = json.dumps(
        {"labels": LABELS, "arms": data},
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )
    template = Path(__file__).with_name("view.html").read_text(encoding="utf8")
    (dest / "index.html").write_text(template.replace("/*DATA*/", js), encoding="utf8")
