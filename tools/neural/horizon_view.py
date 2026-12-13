"""Export a local, network-free chart for every recorded trial path."""

import argparse
import gzip
import json
import shutil
from pathlib import Path

from horizon_report import exposure
from horizon_run import ROOT
from plan_stats import controls, inventory


def decisions(w):
    live = w["live"]
    first = inventory(live)[0]
    state = [None] * 4
    result = []
    for t, r in enumerate(live):
        for i, slot, anchor, *plan in r["plans"]["starts"]:
            if slot == 0:
                state[i] = [t + 1, anchor, *plan[4:]]
        result.append(
            [
                part + remaining
                for part, remaining in zip(state, first[t].tolist(), strict=True)
            ]
        )
    return {"before": result, "skip": [[b[3] for b in group] for group in controls(w)]}


def export(folder: Path):
    cfg = json.loads((folder / "run.json").read_text("utf8"))
    if cfg["idle_only"]:
        raise ValueError("replay needs the intervention branches")
    view = folder / "view"
    view.mkdir(exist_ok=True)
    data = view / "data"
    data.mkdir(exist_ok=True)
    assets = ROOT / "tools/debugger/vendor"
    for filename in ["echarts-5.6.0.min.js", "ECHARTS-LICENSE", "ECHARTS-NOTICE"]:
        shutil.copyfile(assets / filename, view / filename)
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
                    name = f"{code}-{arm}-{seed}-{side}"
                    (data / f"{name}.js").write_text(
                        "show("
                        + json.dumps(name)
                        + ","
                        + json.dumps(package, separators=(",", ":"))
                        + ");",
                        "utf8",
                    )
    public = {k: cfg[k] for k in ("seed", "count", "codes", "arms", "side", "warm")}
    public["plans"] = cfg.get("plans", False)
    public["frontload"] = cfg.get("frontload", False)
    public["dose"] = cfg.get("dose", 1)
    html = Path(__file__).with_suffix(".html").read_text("utf8")
    (view / "index.html").write_text(
        html.replace("/*SETTINGS*/", json.dumps(public)), "utf8"
    )
    print(view / "index.html")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    export(p.parse_args().folder)
