"""Compare the first attempted departure with the one that lasted four closes."""

import csv
from collections import defaultdict

import numpy as np

from script.dividend.experiment.center.study import AHEAD, BAR, DEST, WORK
from script.dividend.analysis.liquidity import ROOT, require
from script.dividend.analysis.macd_tape import NAMES, read_tape, tick
from script.dividend.experiment.center.motive_models import fit, geometry, market, metadata, phase, rolling
from script.dividend.experiment.sell.results import save_csv


def attempt(x, t, low, high):
    # Do not use a subsequent successful attempt to label the first one.
    for j in range(t + 1, t + AHEAD - 2):
        d = int(x[j, 3] > high) - int(x[j, 3] < low)
        if d:
            edge = high if d == 1 else low
            return j, d, int(np.all(d * (x[j : j + 4, 3] - edge) > 0))
    return None


def measures(ledger, i, j, d):
    row = {}
    phase(row, ledger, i, j, d, "")
    return {
        "active": row["book_active"],
        "rotation": row["roles_rotationnet"],
        "passive": row["roles_rotationrest"],
        "flow": row["roles_flownet"],
        "funds": row["roles_fundsnet"],
        "gap": row["private_rotationgap"],
        "bias": row["private_rotationbias"],
        "momentum": row["private_rotationmomentum"],
        "flowgap": row["private_flowgap"],
    }


def study():
    with (WORK / "triples.csv").open(encoding="utf8") as f:
        centers = [r for r in csv.DictReader(f) if r["selected"] == "1"]
    data = np.load(WORK / "intent.npy", mmap_mode="r")
    tape = read_tape(ROOT / "official")
    samples = defaultdict(list)
    attempts = []
    forecasts = []
    for i, (stock, x) in enumerate(zip(NAMES, tape, strict=True)):
        ledger = (*market(stock, x), rolling(data[:, i]))
        for r in centers:
            if r["stock"] != stock:
                continue
            t, d = int(r["t"]), int(r["first"])
            lo, hi = int(r["low"]), int(r["high"])
            trial = attempt(x, t, lo, hi)
            if trial:
                j, s, yes = trial
                state = measures(ledger, j - 1, j, s)
                extension = int(s * (x[j, 3] - (hi if s == 1 else lo)))
                row = metadata(stock, j, "attempt", yes)
                row.update(geometry(x, j, s, lo, hi))
                row.update(
                    price_extension=np.log(extension),
                    price_state=s * int(r["state"]),
                    price_elapsed=j - t,
                    price_touch_volume=np.log(x[j, 4]),
                    price_change=s * (x[j, 3] - x[j - 1, 3]) / (hi - lo),
                    price_shape=s * int(r["side"]),
                    price_core=(int(r["hi"]) - int(r["lo"])) / (hi - lo),
                )
                phase(row, ledger, j - 1, j, s, "touch")
                forecasts.append(row)
                attempts.append(
                    dict(
                        stock=stock,
                        at=int(r["at"]),
                        day=int(r["day"]),
                        touch=tick(j),
                        side=s,
                        state=int(r["state"]),
                        extension=extension,
                        **state,
                        success=yes,
                    )
                )
                if yes:
                    require(
                        s == d and (j + 3 - t) * BAR == int(r["delay"]),
                        "first attempt moved",
                    )
            if not d or int(r["day"]) <= 330:
                continue
            require(trial is not None, "missing first attempt")
            end = t + int(r["delay"]) // BAR
            for name, a, b in (
                ("center", int(r["a"]), t),
                ("last", t - 4, t),
                ("pre", end - 8, end - 4),
                ("exit", end - 4, end),
                ("follow", end, end + 8),
            ):
                state = measures(ledger, a, b, d)
                if name in ("exit", "follow"):
                    for k in ("active", "rotation", "passive", "flow", "funds"):
                        require(
                            np.isclose(
                                state[k],
                                d * int(r[name + "_" + k]) / int(r[name + "_volume"]),
                            ),
                            "flow disagreement",
                        )
                for g in ("all", "side" + str(d), "state" + r["state"]):
                    samples[g, name].append(state)
    results = []
    for (g, name), rows in samples.items():
        summary = {"group": g, "window": name, "n": len(rows)}
        for k in rows[0]:
            values = np.array([r[k] for r in rows])
            summary[k] = round(float(values.mean()), 6)
            summary[k + "_positive"] = int((values > 1e-10).sum())
            summary[k + "_negative"] = int((values < -1e-10).sum())
        results.append(summary)
    require(
        sum(int(r["day"]) > 330 for r in centers) == 2168
        and len(samples["all", "exit"]) == 704,
        "cohort",
    )
    save_csv(DEST / "motive-phases.csv", results)
    save_csv(WORK / "attempts.csv", attempts)
    stats, _ = fit(forecasts, "attempt", True)
    save_csv(DEST / "motive-touch-models.csv", stats)
    tab = []
    for split in ("train", "test"):
        keep = [r for r in attempts if (r["day"] > 330) == (split == "test")]
        for group in ("all", "state1", "state0", "state-1", "side1", "side-1"):
            for rotation in (0, 1):
                for funds in (0, 1):
                    sample = [
                        r
                        for r in keep
                        if group
                        in ("all", "state" + str(r["state"]), "side" + str(r["side"]))
                        and (r["rotation"] > 0) == rotation
                        and (r["funds"] > 0) == funds
                    ]
                    tab.append(
                        {
                            "split": split,
                            "group": group,
                            "rotation": rotation,
                            "funds": funds,
                            "n": len(sample),
                            "success": sum(r["success"] for r in sample),
                        }
                    )
    save_csv(DEST / "motive-touch.csv", tab)
    attempts = [r for r in attempts if r["day"] > 330]
    print("first attempt", len(attempts), sum(r["success"] for r in attempts))
    for col in (
        "active",
        "rotation",
        "passive",
        "gap",
        "bias",
        "flow",
        "funds",
        "flowgap",
    ):
        for positive in (True, False):
            group = [r for r in attempts if (r[col] > 0) == positive]
            print(col, positive, len(group), sum(r["success"] for r in group))


if __name__ == "__main__":
    study()
