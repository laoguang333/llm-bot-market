"""Strict retests. Report the two main, eight additional and ten pooled validation worlds."""

import csv

import numpy as np

from script.dividend.experiment.buy.inputs import amount_bars, prices_for_windows
from script.dividend.experiment.buy.match import comparison
from script.dividend.experiment.buy.plan import MAIN
from script.dividend.experiment.buy.results import avg, diff, key, load_rows, paired_effects, values
from script.dividend.experiment.buy.runs import DEST, ORIGINAL, SEEDS, folder
from script.dividend.experiment.buy.source import check
from script.dividend.experiment.buy.strict import EXTRA
from script.dividend.experiment.center.study import SESSION, regime, scales
from script.dividend.analysis.liquidity import require
from script.dividend.analysis.macd_tape import NAMES
from script.dividend.experiment.sell.results import digest, read, save_csv

METRICS = (
    "extra_end",
    "end",
    "continued",
    "base_continued",
    "delta_continue",
    "base_late",
    "late",
    "extra_late",
    "extra_follow",
    "high_flat",
    "helped_flat",
    "all_three",
)


def tag(event):
    return next((event[k] for k in ("held5", "held20", "held80") if k in event), None)


def parse(seed):
    # Rebuild the few matching variables from the same compact tapes as the
    # main study. The extra worlds never need private assessments or role tags.
    base = folder(seed)
    check(seed)
    tape = np.load(base / "tape.npy", mmap_mode="r")
    marked = prices_for_windows(tape)
    signals = {key(r): r for r in read(base / "events.json")}
    with (base / "held-measures.csv").open(encoding="utf8") as f:
        q = list(csv.DictReader(f))
    require(
        len(q) == len(signals) and set(map(key, q)) == signals.keys(),
        "unpaired retests",
    )
    for i, s in enumerate(NAMES):
        amounts = amount_bars(seed, s)
        levels = scales(tape[i])
        for row in q:
            if key(row)[0] != i:
                continue
            ev = signals[key(row)]
            t = ev["t"]
            r = {k: float(v) if v else None for k, v in row.items()}
            require(
                r["budget"] == MAIN and ev["price"] == r["start"], "retest treatment"
            )
            window = marked[i, t - 15 : t + 1]
            r.update(
                seed=seed,
                stock=i,
                day=t // SESSION + 1,
                state=regime(levels, t + 1),
                event=ev,
                turnover=amounts[t - 15 : t + 1].sum() / 100,
                range80=100 * (window[:, 1].max() - window[:, 2].min()) / r["start"],
            )
            paired_effects(r)
            yield r


def worlds(x, y, fields):
    gaps = []
    for seed in sorted({r["seed"] for r in x + y}):
        a = [r for r in x if r["seed"] == seed]
        b = [r for r in y if r["seed"] == seed]
        if a and b:
            gaps.append([avg(a, k) - avg(b, k) for k in fields])
    if not gaps:
        return {k: (0, None, None, None, None) for k in fields}
    v = np.array(gaps)
    n = len(gaps)
    index = np.random.default_rng(4511).integers(0, n, size=(4000, n))
    lo, hi = np.quantile(v[index].mean(axis=1), [0.025, 0.975], axis=0)
    return {
        k: (
            n,
            int((v[:, i] > 0).sum()),
            round(float(v[:, i].mean()), 5),
            round(float(lo[i]), 5) if n >= 5 else None,
            round(float(hi[i]), 5) if n >= 5 else None,
        )
        for i, k in enumerate(fields)
    }


def compare(split, q, side, results, matches):
    def select(weak):
        return [
            r
            for r in q
            if tag(r["event"])["side"] == side and tag(r["event"])["weak"] == weak
        ]

    x, y = select(1), select(0)
    require(x and y, "missing side or strength")
    summary = worlds(x, y, METRICS)
    for k, (gap, lo, hi) in diff(x, y, METRICS).items():
        n, positive, equal, left, right = summary[k]
        results.append(
            {
                "split": split,
                "side": side,
                "n_weak": len(x),
                "n_other": len(y),
                "n_no_area": len(select(-1)),
                "metric": k,
                "weak": round(avg(x, k), 5),
                "other": round(avg(y, k), 5),
                "gap": gap,
                "low": lo,
                "high": hi,
                "n_seeds": n,
                "n_positive": positive,
                "equal_seed_gap": equal,
                "seed_low": left,
                "seed_high": right,
            }
        )
    if split in ("validation", "additional"):
        matches.extend(comparison(split, "held_" + str(side), "1", "0", x, y))


def publish(destination=DEST):
    dev = [
        r
        for seed in SEEDS
        for r in load_rows(seed)
        if r["budget"] == MAIN and tag(r["event"])
    ]
    main = [r for r in dev if r["seed"] != ORIGINAL]
    original = [r for r in dev if r["seed"] == ORIGINAL]
    extra = []
    audit = []
    for seed in EXTRA:
        base = folder(seed)
        q = list(parse(seed))
        extra.extend(q)
        meta = read(base / "held/verified.json")
        require(
            meta["trials"] == len(q) + meta["controls"]
            and meta["seed"] == seed
            and meta["audits"] > 0,
            "held metadata",
        )
        audit.append(
            {
                "seed": seed,
                "trades": read(base / "source-summary.json")["trades"],
                "cases": len(q),
                "trials": meta["trials"],
                "controls": meta["controls"],
                "audits": meta["audits"],
                "paid_fraction": round(float(values(q, "fill").mean()), 6),
                "n_full": sum(r["fill"] >= 0.98 for r in q),
                "bars_sha256": read(base / "ready.json")["bars"],
                "plan_sha256": digest(base / "held.json"),
                "trial_binary": read(base / "held.manifest.json")["binary"],
            }
        )
    results = []
    matches = []
    validation = main + extra
    for label, q in (
        ("development", original),
        ("main", main),
        ("additional", extra),
        ("validation", validation),
    ):
        for side in (-1, 1):
            compare(label, q, side, results, matches)
    for seed in SEEDS[1:] + EXTRA:
        subset = [r for r in validation if r["seed"] == seed]
        for side in (-1, 1):
            if {0, 1} <= {
                tag(r["event"])["weak"]
                for r in subset
                if tag(r["event"])["side"] == side
            }:
                compare(str(seed), subset, side, results, matches)
    save_csv(destination / "strict.csv", results)
    save_csv(destination / "strict-matched.csv", matches)
    save_csv(destination / "strict-audit.csv", audit)


if __name__ == "__main__":
    publish()
