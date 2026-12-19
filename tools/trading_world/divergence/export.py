"""Write the compact, entirely local evidence used by the interactive article."""

import argparse
import json
from pathlib import Path

import numpy as np

from ..scenario import CODES
from .events import HORIZONS, Tape, jobs, load, loads, path
from .recheck import follow
from .summary import outcomes

BEFORE = 18
AFTER = 30
FLOW = (
    "bid",
    "chase_buy",
    "chase_sell",
    "stop_sell",
    "bank_sell",
    "stop_buy",
    "background",
    "ordinary",
    "crowd",
)


def examples(directory, x):
    # Every signal from the first seed, plus every paired case in which
    # both the rise and the new buyers' remaining position halve via stops.
    lookup = {(code, job["seed"]): job for code, job in jobs(directory)}
    first_seed = min(seed for _, seed in lookup)
    marked = x["half60"] & (x["held"] > 0) & (2 * x["own_stop60"] >= x["held"])
    selected = np.flatnonzero((x["kind"] == 0) & ((x["seed"] == first_seed) | marked))
    by_market = {}
    for i in selected:
        key = CODES[x["code"][i]], int(x["seed"][i])
        if key in lookup:
            by_market.setdefault(key, []).append(i)
    cases = []
    for (code, seed), indices in by_market.items():
        job = lookup[code, seed]
        tape, arms = load(directory, code, job)
        for i in indices:
            at = int(x["at"][i])
            span = slice(at - BEFORE, at + AFTER)
            own = np.zeros(len(tape.bar), dtype=int)
            first, last, _, qty = tape.exits.T
            cohort = (first >= at - 6) & (first < at)
            np.add.at(own, last[cohort], qty[cohort])
            if own[at : at + 6].sum() != x["sold60"][i]:
                raise ValueError("wrong entry cohort in example")
            rows = np.column_stack(
                [tape.bar[span], *(tape.flow[k][span] for k in FLOW), own[span]]
            )
            alternatives = {
                trial["block"]: [row["bar"][3] for row in branch["rows"]]
                for trial, branch in arms
                if trial["at"] == at and trial["duration"] == 6
            }
            if len(alternatives) != 4:
                raise ValueError(
                    "expected four diagnostic continuations per observed divergence"
                )
            cases.append(
                {
                    "code": code,
                    "seed": seed,
                    "at": at,
                    "held": int(x["held"][i]),
                    "stopped": int(x["own_stop60"][i]),
                    "bars": rows.tolist(),
                    "forks": alternatives,
                }
            )
    return cases


def attach_reviews(directory, data):
    """Use the exact account histories from the rechecked, unmodified market."""
    report = json.loads((directory / "review.json").read_bytes())
    if (
        report["games"] != data["games"]
        or report["all"]["60"]["n"] != data["products"]["all"][0]["n"]
    ):
        raise ValueError("risk histories cover a different sample")
    data["risk"] = {k: report[k] for k in ("all", "half", "fall20") if k in report}
    lookup = {}
    for case in data["cases"]:
        key = case["code"], case["seed"]
        if key not in lookup:
            _, unit, raw, _ = loads(path(directory, *key).read_bytes())
            tape = Tape(unit, raw)
            observed = {}
            for at, group, age, totals in follow(
                tape, raw.get("reviews", []), raw.get("stops", [])
            ):
                if group == "all":
                    observed.setdefault(at, {})[str(age * 10)] = totals
            lookup[key] = observed
        r = lookup[key][case["at"]]
        if r["0"]["held"] != case["held"] or r["60"]["stop_filled"] != case["stopped"]:
            raise ValueError("different buyer cohort in replay")
        case["risk"] = r


def export(folder, diagnostic, out, reviews=None):
    info = json.loads((folder / "summary.json").read_bytes())
    x = dict(np.load(folder / "main.npz"))
    products = info["product"]
    products["all"] = [outcomes(x, x["kind"] == group) for group in (0, 3)]
    first = next(jobs(diagnostic))[1]["seed"]
    if first != info["seeds"][0]:
        raise ValueError("examples must begin with the first validation seed")
    cases = examples(diagnostic, x)
    selected = (x["kind"] == 0) & (x["seed"] == first)
    expected = {
        (CODES[int(i)], int(t)) for i, t in zip(x["code"][selected], x["at"][selected])
    }
    if {(r["code"], r["at"]) for r in cases if r["seed"] == first} != expected:
        raise ValueError("example population differs from the idle study")
    trials = {}
    for name, value in info["paired"].items():
        if name != "games":
            h = 30 if name == "early" else 60
            trials[name] = {
                "n": value["n"],
                "h": h,
                **{
                    key: value["metrics"][key]
                    for key in ("removed", f"diff{h}", f"down{h}", "diff180")
                },
            }
    data = {
        "games": len(info["seeds"]) * (len(products) - 1),
        "signals": info["n"],
        "seconds": [h * 10 for h in HORIZONS],
        "products": products,
        "matched": info["overlap"],
        "activity": info["activity"],
        "trials": trials,
        "pairedGames": info["paired"]["games"],
        "cases": cases,
        "before": BEFORE,
    }
    if reviews:
        attach_reviews(reviews, data)
    out.parent.mkdir(exist_ok=True, parents=True)
    # A script can be read from file:// without a fetch or a local server.
    payload = json.dumps(
        data, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )
    out.write_text("const study = " + payload + ";\n", encoding="utf8", newline="\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("diagnostic", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--reviews", type=Path)
    export(**vars(p.parse_args()))
