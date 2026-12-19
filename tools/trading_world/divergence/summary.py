"""Summarize the recorded paths. Inputs are the unmodified study directory
and, optionally, its separate same-state trials. No price is fed back."""

import argparse
import json
from pathlib import Path

import numpy as np

from ..scenario import CODES
from .events import HORIZONS
from .stats import means as grouped_means
from .stats import overlap, overview
from .trials import paired


def detail(x, sel):
    y = {k: v[sel] for k, v in x.items()}
    if not sel.any():
        return {}
    n = len(y["at"])
    totals = {
        key: int(values.sum())
        for key, values in y.items()
        if (
            key != "first_half"
            and key.startswith(
                ("first_", "last_", "next_", "minute_", "three_", "own_", "sold")
            )
        )
        or key == "held"
    }
    counts = {
        "no_ready": int((y["last_ready"] == 0).sum()),
        "cover": int((y["last_stop_buy"] > 0).sum()),
        "net_background_buy": int((y["last_background"] > 0).sum()),
        "cover_or_background_buy": int(
            ((y["last_stop_buy"] > 0) | (y["last_background"] > 0)).sum()
        ),
        "no_trigger": int((y["last_hot"] == 0).sum()),
        "no_sale": int((y["sold60"] == 0).sum()),
        "no_stop": int((y["own_stop60"] == 0).sum()),
        "stopped_half": int(
            ((y["held"] > 0) & (2 * y["own_stop60"] >= y["held"])).sum()
        ),
        "no_margin_or_stop": int(
            (y["minute_stop_sell"] + y["minute_margin_sell"] == 0).sum()
        ),
        "no_chase_or_stop": int(
            (y["minute_stop_sell"] + y["minute_chase_sell"] == 0).sum()
        ),
        "buy_returns30": int(y["return30"].sum()),
        "buy_returns60": int(y["return60"].sum()),
        "no_mid60": int(np.isnan(y["mid60"]).sum()),
        "under_both": int(y["under_both"].sum()),
        "half_both": int(y["half_both"].sum()),
        "fall3": int((y["change60"] <= -3).sum()),
        "rise3": int((y["change60"] >= 3).sum()),
    }
    crossed = y["first_half"] <= 6
    cross = y["first_half"][crossed]
    order = {"n": int(crossed.sum())}
    for k in ("stop_sell", "chase_sell"):
        sale = y["onset_" + k][crossed]
        order[k] = [
            int(f.sum())
            for f in (
                sale < cross,
                sale == cross,
                (sale > cross) & (sale <= 6),
                sale > 6,
            )
        ]
    means = {
        k: float(np.nanmean(y[k]))
        for k in (
            "early",
            "late",
            "last10",
            "vol",
            "previous",
            "prior_range",
            "spread",
            "bounce",
            "ask_depth",
            "bid_depth",
            "change60",
            "change180",
        )
    }
    return {"n": n, "sums": totals, "means": means, "counts": counts, "onset": order}


def outcomes(x, sel):
    if not sel.any():
        return {"n": 0, "rows": []}
    rows = []
    for bar in HORIZONS:
        h = bar * 10
        rows.append(
            {
                k: float(x[f"{k}{h}"][sel].mean())
                for k in ("down", "flat", "half", "full", "change")
            }
        )
    return {"n": int(sel.sum()), "rows": rows}


def later(x, zero):
    # If the presence of new chasing is assessed over an additional 30 s,
    # start a fresh return there. Never call the confirmation move a forecast.
    result = {}
    for tag, mask in {
        "no_chase": zero & ~x["return30"],
        "chase": zero & x["return30"],
        "no_chase_high": zero & ~x["return30"] & (x["change30"] >= 0),
        "chase_high": zero & x["return30"] & (x["change30"] >= 0),
    }.items():
        path = x["path"][mask]
        change = path[:, 15] - path[:, 9]  # +90 s minus +30 s
        result[tag] = {
            "n": len(path),
            "metrics": grouped_means(
                x["seed"][mask], {"change": change, "down": change < 0}
            ),
        }
    return result


def summarize(folder):
    x = dict(np.load(folder / "main.npz"))
    zero, strong = x["kind"] == 0, x["kind"] == 3
    info = {"n": len(zero), "seeds": np.unique(x["seed"]).tolist()}
    with np.load(folder / "session.npz") as flows:
        info["totals"] = {k: int(v.sum()) for k, v in flows.items()}
    keys = [
        "under_both",
        "half_both",
        "mid60",
        "mid180",
        "return10",
        "return30",
        "return60",
    ]
    info["groups"] = [overview(x, x["kind"] == i, keys) for i in range(4)]
    info["detail"] = {
        k: detail(x, mask)
        for k, mask in {
            "zero": zero,
            "strong": strong,
            "half": zero & x["half60"],
            "fall20": zero & (x["change60"] <= -20),
            "up": zero & (x["change60"] > 0),
            "back": zero & x["return30"],
            "absent": zero & ~x["return30"],
            "hold": zero & ~x["return60"],
        }.items()
    }
    info["paths"] = [
        {
            k: v[x["kind"] == group].mean(axis=0).tolist()
            for k, v in x.items()
            if k.startswith("path") and (x["kind"] == group).any()
        }
        for group in (0, 3)
    ]
    info["product"] = {
        code: [outcomes(x, m & (x["code"] == i)) for m in (zero, strong)]
        for i, code in enumerate(CODES)
        if i in x["code"]
    }
    info["phase"] = [
        [outcomes(x, m & (x["at"] % 6 == i)) for m in (zero, strong)] for i in range(6)
    ]
    info["overlap"] = overlap(x)
    info["activity"] = overlap(x, True)
    info["exact"] = overlap(x, exact=True)
    info["later"] = later(x, zero)
    info["variants"] = {}
    for label, select in {
        "filled": x["fill_kind"] == 0,
        "unfilled": (x["fill_kind"] == 0) & ~zero,
        "no_trigger": zero & (x["last_hot"] == 0),
        "many_ready": zero & (x["last_ready"] >= 20),
        "before_return": zero & ~x["return30"],
        "after_return": zero & x["return30"],
        "away_close": zero & (x["at"] % 30 > 0) & (x["at"] % 30 <= 24),
        "on_minute": zero & (x["at"] % 6 == 0),
        "off_minute": zero & (x["at"] % 6 != 0),
        "large": zero & (x["early"] + x["late"] >= 12),
        "prior_up": zero & (x["previous"] > 0),
    }.items():
        info["variants"][label] = overview(x, select)
    for name in ("rise", "trade", "settled", "long", "all", "first_zero", "second"):
        y = dict(np.load(folder / f"{name}.npz"))
        info["variants"][name] = overview(y, y["kind"] == 0)
        if name == "second":
            info["variants"]["second_strong"] = overview(y, y["kind"] == 3)
    return info


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="output from divergence.measure")
    parser.add_argument("--paired", nargs=2, type=Path, metavar=("NATURAL", "FORKS"))
    args = parser.parse_args()
    info = summarize(args.folder)
    if args.paired:
        info["paired"] = paired(*args.paired)
    (args.folder / "summary.json").write_text(
        json.dumps(info, ensure_ascii=False, allow_nan=False, indent=1) + "\n", "utf8"
    )


if __name__ == "__main__":
    main()
