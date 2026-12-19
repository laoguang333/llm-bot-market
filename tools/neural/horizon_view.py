"""Export a local, network-free chart for every recorded trial path."""

import argparse
import gzip
import json
import shutil
from pathlib import Path

from horizon_report import exposure
from horizon_run import ROOT
from ladder_replay import reconstruct
from plan_stats import controls, inventory


def decisions(w):
    live = w["live"]
    first = inventory(live)[0]
    state = [None] * 4
    result = []
    current = [None] * 4
    signals = []
    estimates = [None] * 4
    trend = []
    for t, r in enumerate(live):
        for j, (i, slot, anchor, *plan) in enumerate(r["plans"]["starts"]):
            if slot == 0:
                state[i] = [t + 1, anchor, *plan[4:]]
                if "signals" in r["plans"]:
                    current[i] = r["plans"]["signals"][j]
                if "trend" in r["plans"]:
                    estimates[i] = r["plans"]["trend"][j]
        if estimates[0] is not None:
            trend.append(estimates.copy())
        if current[0] is not None:
            signals.append(current.copy())
        result.append(
            [
                part + remaining
                for part, remaining in zip(state, first[t].tolist(), strict=True)
            ]
        )
    out = {"before": result, "skip": [[b[3] for b in group] for group in controls(w)]}
    if w["job"].get("plan_detail"):
        out["ladder"] = {
            key: reconstruct(w[key] if key != "adaptive" else w[key]["bars"])
            for key in ("live", "idle", "adaptive")
        }
    if signals:
        assert len(signals) == len(live)
        out["signals"] = signals
        if trend:
            assert len(trend) == len(signals)
            out["trend"] = trend
        for name, rows in (("idle", w["idle"]), ("adaptive", w["adaptive"]["bars"])):
            # Both chart intervals use actual pre-decision values, including warmup.
            out[name + "Signal"] = {
                str(period): [r["plans"]["signals"][i][:3] for r in rows[::period]]
                for period, i in ((1, 1), (5, 2))
            }
            if trend:
                out[name + "Trend"] = {
                    str(period): [r["plans"]["trend"][i] for r in rows[::period]]
                    for period, i in ((1, 1), (5, 2))
                }
        out["single"] = [[r["bar"][3] for r in live[60:110]]] + [
            [bar[3] for bar, _ in path] for path in w["isolated"]
        ]
    return out


def export(folder: Path, view=None, compare=()):
    cfg = json.loads((folder / "run.json").read_text("utf8"))
    if cfg["idle_only"]:
        raise ValueError("replay needs the intervention branches")
    view = view or folder / "view"
    view.mkdir(exist_ok=True, parents=True)
    data = view / "data"
    data.mkdir(exist_ok=True)
    assets = ROOT / "tools/debugger/vendor"
    for filename in ["echarts-5.6.0.min.js", "ECHARTS-LICENSE", "ECHARTS-NOTICE"]:
        shutil.copyfile(assets / filename, view / filename)
    public = {k: cfg[k] for k in ("seed", "count", "codes", "arms", "side", "warm")}
    public["plans"] = cfg.get("plans", False)
    public["frontload"] = cfg.get("frontload", False)
    public["dose"] = cfg.get("dose", 1)
    if cfg.get("policy"):
        public["policies"] = {}
    elif compare:
        raise ValueError("comparison requires memory policies")
    for base in (folder, *compare):
        run = json.loads((base / "run.json").read_text("utf8"))
        if not all(
            cfg.get(k) == run.get(k)
            for k in (
                "seed",
                "count",
                "codes",
                "side",
                "warm",
                "plans",
                "frontload",
                "dose",
                "funding",
                "idle_only",
            )
        ):
            raise ValueError("experiment settings differ")
        prefix = ""
        if "policies" in public:
            name = run["policy"]
            if name in public["policies"]:
                raise ValueError("repeated policy")
            public["policies"][name] = run["arms"]
            if run.get("history"):
                public["history"] = run["history"]
            prefix = name + "-"
        export_paths(base, run, data, prefix)
    html = Path(__file__).with_suffix(".html").read_text("utf8")
    (view / "index.html").write_text(
        html.replace("/*SETTINGS*/", json.dumps(public)), "utf8"
    )
    print(view / "index.html")


def export_paths(folder, cfg, data, prefix):
    for arm in cfg["arms"]:
        for code in cfg["codes"]:
            for seed in range(cfg["seed"], cfg["seed"] + cfg["count"]):
                for side in cfg["side"]:
                    with gzip.open(
                        folder / f"{code}-{arm}-{seed}-{side:+d}.json.gz"
                    ) as f:
                        w = json.load(f)
                    package = {"dose": w["job"]["dose"], "exposure": exposure(w)}
                    if cfg.get("plans"):
                        package.update(decisions(w))
                    for key in [
                        "idle",
                        "frozen",
                        "relative",
                        "live",
                        "without_fifth",
                        "even",
                        "adaptive",
                    ]:
                        z = w[key]
                        if key in ("even", "adaptive"):
                            package[key + "Desk"] = z["desk"]
                            z = z["bars"]
                        package[key] = [r["bar"] + [r["whale"]] for r in z]
                    name = f"{prefix}{code}-{arm}-{seed}-{side}"
                    (data / f"{name}.js").write_text(
                        "show("
                        + json.dumps(name)
                        + ","
                        + json.dumps(package, separators=(",", ":"))
                        + ");",
                        "utf8",
                    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--view", type=Path)
    p.add_argument("--compare", type=Path, nargs="+", default=[])
    a = p.parse_args()
    export(a.folder, a.view, a.compare)
