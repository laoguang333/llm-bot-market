"""Reconcile the V4 control tapes and collect spillovers after each isolated order."""

import argparse
import csv
import json

import numpy as np

from script.dividend.experiment.buy.inputs import prices_for_windows
from script.dividend.experiment.buy.measure import verify
from script.dividend.experiment.buy.plan import BAR, LONG, MAIN, SESSION, SHORT, START, STOP, WINDOW
from script.dividend.experiment.buy.ranges import BINARY, EXTRA, JOBS, cohort, selected
from script.dividend.experiment.buy.results import JOBS as OLD_JOBS
from script.dividend.experiment.buy.results import key, paired_effects
from script.dividend.experiment.buy.runs import SEEDS, folder, reference
from script.dividend.experiment.buy.source import check
from script.dividend.experiment.center.study import regime, scales
from script.dividend.analysis.liquidity import require
from script.dividend.analysis.macd_tape import DAY, NAMES
from script.dividend.experiment.sell.results import closes, digest, read, save_csv


def stocks(s):
    """Index groups contain no part of the focal instrument."""
    if s == 4:
        return {"peers": (0, 1, 2, 3), "s12": (0, 1), "s34": (2, 3)}
    mate = s ^ 1
    cross = (2, 3) if s < 2 else (0, 1)
    return {
        "peers": tuple(i for i in range(5) if i != s),
        "mate": (mate,),
        "other": cross,
        "s5": (4,),
        "outside": (*cross, 4),
        "without_s5": (mate, *cross),
    }


def public_info(seed, item, prices):
    """Compute all descriptive and screening variables through the anchor only."""
    s, t, p = item["stock"], item["t"], item["price"]
    require(prices[s, t, 3] == p and t // SESSION in range(START, STOP), "anchor")
    z = {**item, "seed": seed, "day": t // SESSION + 1, "slot": t % SESSION, "start": p}
    for n in (4, 16, 48, 144):
        subset = prices[s, t + 1 - n : t + 1]
        lo, hi = int(subset[:, 2].min()), int(subset[:, 1].max())
        z["position" + str(n * BAR)] = (p - lo) / max(1, hi - lo)
        z["amplitude" + str(n * BAR)] = 100 * (hi - lo) / p
        z["r" + str(n * BAR)] = 100 * (p / prices[s, t - n, 3] - 1)
        z["volume" + str(n * BAR)] = int(subset[:, 4].sum())
    r = prices[:, t, 3] / prices[:, t - 16, 3] - 1
    for flag, ids in stocks(s).items():
        z[flag] = float(r[list(ids)].mean()) * 100
    # Duplicate the archived floating-point computation for the four-asset test.
    z["peers"] = float((r.sum() - r[s]) / 4) * 100
    z["count_positive"] = sum(int(r[i] > 0) for i in range(5) if i != s)
    z["all_positive"] = int(z["count_positive"] == 4)
    z["same_day"] = int(t % SESSION + SHORT // BAR < SESSION)
    z["prior_funds"] = int(prices[s, t - 15 : t + 1, 5:].sum())
    return z


def observe_natural(prices, s, t):
    """Future untreated outcomes, only for comparisons. Never used in selection."""
    col = prices[s, :, 3]
    p = col[t]
    end = float(np.median(col[t + 13 : t + 17]))
    early = float(np.median(col[t + 17 : t + 33]))
    late = float(np.median(col[t + 49 : t + 65]))
    return {
        "base_end": 100 * (end / p - 1),
        "base_early": 100 * (early / p - 1),
        "base_late": 100 * (late / p - 1),
        "base_continued": int(late > end > p),
        "base_step_up": int(end > p and early >= end and late > early),
        "base_fund_during": int(prices[s, t + 1 : t + 17, 5:].sum()),
        "base_fund_after": int(prices[s, t + 17 : t + 65, 5:].sum()),
    }


def ref_active(seed, tape):
    """The last field encodes the passive side, so negate it for aggressor flow."""
    result = np.zeros(tape.shape[:2], np.int64)
    for s, name in enumerate(NAMES):
        ledger = np.memmap(
            reference(seed) / (name + ".bin"), mode="r", dtype="<i4"
        ).reshape(-1, 5)
        per = DAY // BAR
        index = ledger[:, 0] // BAR
        signed = ledger[:, 4]

        def bars(w, index=index, per=per):
            b = np.bincount(index, w, minlength=500 * per).astype(np.int64)
            require(not b.reshape(500, -1)[:, SESSION:].any(), "closed print")
            return b.reshape(500, per)[:, :SESSION].ravel()

        require(np.array_equal(bars(abs(signed)), tape[s, :, 4]), "volume on tape")
        result[s] = bars(-signed)
    return result


def peer_stats(raw, t, tape, prices, active, levels, side_rows):
    focus = raw["case"]["stock"]
    a, b = raw["paths"][-2:]
    require(a["budget"] == MAIN and b["budget"] == 0, "expected one intervention")
    n = len(b["bars"])
    require(n in (SHORT // BAR, LONG // BAR), "horizon")
    fields = slice(t + 1, t + 1 + n)
    for r in raw["paths"]:
        require(
            len(r["peers"]) == len(NAMES) and r["peers"][focus] is None, "stray peer"
        )
    for s in range(len(NAMES)):
        if focus == s:
            continue
        baseline = np.asarray(b["peers"][s], dtype=np.int64)
        z = np.asarray(a["peers"][s], dtype=np.int64)
        anchor = prices[s, t, 3]
        require(z.shape == baseline.shape == (n, 4) and anchor > 0, "peer length")
        x = tape[s, fields]
        require(
            np.array_equal(
                baseline,
                np.column_stack((x[:, 3], x[:, 4], active[s, fields], x[:, 5:].sum(1))),
            ),
            "peer restore",
        )
        require(
            ((z[:, 0] == 0) == (z[:, 1] == 0)).all()
            and (z[:, :2] >= 0).all()
            and (abs(z[:, 2:]) <= z[:, 1, None]).all()
            and ((z[:, 1] + z[:, 2]) % 2 == 0).all(),
            "peer price or volume",
        )
        c = closes(z[:, [0, 0, 0, 0]], anchor)
        c0 = prices[s, fields, 3]
        u, v = (np.median(y[12:16]) for y in (c, c0))
        next_u, next_v = (np.median(y[28:32]) for y in (c, c0))
        later, prior = (np.median(y[48:64]) for y in (c, c0))
        entry = {
            "stock": focus,
            "at": raw["case"]["at"],
            "peer": s,
            "peer_state": regime(levels[s], t + 1),
            "extra_end": 100 * (u - v) / anchor,
            "extra_next80": 100 * ((next_u - u) - (next_v - v)) / anchor,
            "change_next80": 100 * (int(next_u > u) - int(next_v > v)),
            "extra_late": 100 * (later - prior) / anchor,
            "change_up": 100 * (int(u > anchor) - int(v > anchor)),
            "change_cont": 100 * (int(later > u > anchor) - int(prior > v > anchor)),
        }
        for i, k in enumerate(("volume", "active", "funds"), 1):
            shift = z[:, i] - baseline[:, i]
            entry[k + "_during"] = int(shift[:16].sum())
            entry[k + "_after"] = int(shift[16:64].sum())
        side_rows.append(entry)


def rim_path(path, p, ceiling):
    """Distinguish outside at a checkpoint from never having returned for four bars."""
    bars = np.asarray(path["bars"], dtype=np.int64)
    require(len(bars) == LONG // BAR and p <= ceiling, "near-ceiling horizon")
    close = closes(bars, p)
    # Require actual trades by other participants in each bar of this extra test.
    other = bars[: WINDOW // BAR, 11]
    require(((other > 0) == (bars[: WINDOW // BAR, 12] > 0)).all(), "other price")
    windows = np.lib.stride_tricks.sliding_window_view
    crosses = np.flatnonzero(windows(close[: WINDOW // BAR] > ceiling, 4).all(axis=1))
    result = {
        "others_break": 100 * int(windows(other > ceiling, 4).all(axis=1).any()),
        "cross_at": (int(crosses[0]) + 4) * BAR if crosses.size else 0,
        "back_at": 0,
    }
    if crosses.size:
        start = int(crosses[0]) + 4
        back = np.flatnonzero(windows(close[start:] <= ceiling, 4).all(axis=1))
        if back.size:
            result["back_at"] = (start + int(back[0]) + 4) * BAR
    return result


def measure(seed, job):
    base = folder(seed)
    check(seed)
    tape = np.load(base / "tape.npy", mmap_mode="r")
    prices = prices_for_windows(tape)
    signed = ref_active(seed, tape)
    levels = [scales(q) for q in tape]
    plan = read(base / (job + ".json"))
    inputs = read(base / "range-inputs.json")
    expected = [r for r in inputs if r["rim"] == (job == "rim") and selected(r)]

    def signature(r):
        return (r["stock"], r["at"], r["price"])

    require(
        plan["peer_audit"]
        and plan["horizon"] == (LONG if job == "rim" else SHORT)
        and list(map(signature, expected)) == list(map(signature, plan["cases"])),
        "wrong cases",
    )
    peers, retention = [], {}

    def hook(row, t):
        peer_stats(row, t, tape, prices, signed, levels, peers)
        if job == "rim":
            item = expected[len(retention)]
            require(signature(item) == signature(row["case"]), "different rim order")
            retention[key(item)] = {
                prefix + k: v
                for prefix, path in zip(("", "base_"), row["paths"][-2:], strict=True)
                for k, v in rim_path(path, item["price"], item["box3"][1]).items()
            }

    measured = list(verify(seed, job, tape, binary=BINARY, observe=hook))
    require(
        len(measured) == len(expected) and len(peers) == 4 * len(expected), "coverage"
    )
    for r in measured:
        if job == "rim":
            r.update(retention[key(r)])
        t = (r["at"] // DAY) * SESSION + r["at"] % DAY // BAR
        v = signed[r["stock"], t + 1 : t + 65]
        require(
            v[:16].sum() == r["base_active_during"]
            and v[16:].sum() == r["base_active_after"],
            "active",
        )
    save_csv(base / (job + "-measures.csv"), measured)
    save_csv(base / (job + "-peers.csv"), peers)
    audit = {
        name: digest(base / name)
        for name in [
            "range-inputs.json",
            job + ".json",
            job + "/results.jsonl",
            job + "/verified.json",
            job + "-measures.csv",
            job + "-peers.csv",
        ]
    }
    (base / (job + "-checked.json")).write_text(
        json.dumps(audit, indent=2), encoding="utf8"
    )
    print(seed, job, len(measured), "verified", len(peers), "other stocks", flush=True)


def csv_rows(path):
    with path.open(encoding="utf8") as f:
        yield from csv.DictReader(f)


def attach(seed, cases, jobs):
    out = []
    found = set()
    for job in jobs:
        base = folder(seed)
        if seed in EXTRA:
            stored = read(base / (job + "-checked.json"))
            require(
                all(digest(base / name) == value for name, value in stored.items()),
                "unverified table",
            )
        for r in csv_rows(base / (job + "-measures.csv")):
            idx = key(r)
            if idx not in cases or int(r["budget"]) != MAIN:
                continue
            require(idx not in found, "duplicate intervention")
            found.add(idx)
            z = {k: float(v) if v != "" else None for k, v in r.items()}
            z.update(stock=idx[0], at=idx[1])
            paired_effects(z)
            expected = cases[idx]
            for k in expected.keys() & z.keys():
                require(abs(expected[k] - z[k]) < 1e-8, "unaligned " + k)
            z.update(expected)
            if z["stable"]:
                z["unassisted_at_stable"] = z["stable_level"] - z["extra_at_stable"]
            z["post_net_share"] = 100 * z["active_after"] / max(1, z["volume_after"])
            z["base_post_net_share"] = (
                100 * z["base_active_after"] / max(1, z["base_volume_after"])
            )
            z["delta_post_net_share"] = z["post_net_share"] - z["base_post_net_share"]
            z["step_diff"] = 100 * (z["step_up"] - z["base_step_up"])
            out.append(z)
    require(len(out) == len(cases), "missing sample")
    return out


def data(seed, jobs=JOBS):
    base = folder(seed)
    tape = np.load(base / "tape.npy", mmap_mode="r")
    prices = prices_for_windows(tape)
    old = seed in SEEDS
    samples = (
        cohort(seed, tape, enrich=False) if old else read(base / "range-inputs.json")
    )
    cases = {}
    for r in samples:
        if not old and (not selected(r) or ("rim" if r["rim"] else "band") not in jobs):
            continue
        y = public_info(seed, r, prices)
        y.update(observe_natural(prices, r["stock"], r["t"]))
        cases[key(r)] = y
    rows = attach(seed, cases, OLD_JOBS if old else jobs)
    if old:
        z = {key(r): r for r in csv_rows(base / "features.csv") if key(r) in cases}
        for r in rows:
            original = z[key(r)]
            for a, b in [
                ("state", "state"),
                ("peers", "price_market80"),
                ("position240", "price_location240"),
            ]:
                require(
                    abs(r[a] - (100 if a == "peers" else 1) * float(original[b]))
                    < 1e-9,
                    "different legacy " + a,
                )
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", nargs="+", type=int, choices=EXTRA, default=EXTRA)
    parser.add_argument("--jobs", nargs="+", choices=JOBS, default=JOBS)
    args = parser.parse_args()
    for job in args.jobs:
        for seed in args.seeds:
            measure(seed, job)
