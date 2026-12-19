"""Held-out plan scores. Integrate over all eligible continuations, never over prices."""

import argparse
import os
from pathlib import Path

os.environ["OPENBLAS_NUM_THREADS"] = "1"
import numpy as np
from historical_report import write
from horizon_run import SCALE
from ladder_score import METRICS, paired_days, variables
from retrieval_book import (
    CODES,
    DATA,
    SPLIT,
    K,
    digest,
    keys,
    project,
    search,
    windows_build_budget,
)
from retrieval_score import exact_energy, summary
from trajectory_book import (
    CACHE,
    LIBRARY,
    MAX_CHAIN,
    OUT,
    WIDTH,
    rerank,
    signatures,
    successors,
)

try:
    from orjson import loads
except ImportError:
    from json import loads

MODES = ("retrieval", "curve", "chain", "follow")


def d2(a, b):
    d = a.astype("i4") - b
    return np.einsum("ij,ij->i", d, d)


def follow_distribution(
    head, test, source, ranks, cost, atr20, q, bank, query, curves, mode
):
    """Exact probability of a new draw or an older surviving chain at each close.

    Each fresh draw has K equiprobable candidates. A survivor is deterministic
    until the next restart. Discard a chain at every break in the test tape.
    """
    n = len(test)
    seq = successors(test, head["seconds"] // 10)
    ok = seq >= 0
    assert (seq[ok] == np.flatnonzero(ok) + 1).all()
    links = np.array([-1 if i is None else i for i in head["next"]])
    alive = np.full((n, MAX_CHAIN, K), -1, "i4")
    alive[:, 0] = ranks
    for age in range(1, MAX_CHAIN):
        t, j = np.nonzero((alive[:, age - 1] >= 0) & ok[:, None])
        prev = alive[t, age - 1, j]
        new = links[prev]
        a, b, c, d, v = test[t, 3:8].T
        o, h, l, close, vol = source[prev, 3:8].T
        keep = (
            (new >= 0)
            & (40 * abs((d - a) - (close - o)) <= 40 + atr20[t])
            & (20 * abs((b - c) - (h - l)) <= 20 + atr20[t])
            & (np.maximum(v, vol) + 1 <= 2 * (np.minimum(v, vol) + 1))
        )
        t, j, new = t[keep] + 1, j[keep], new[keep]
        score = d2(q[t], bank[new])
        if mode == "follow":
            score += d2(query[t], curves[new]) // 8
        keep = score <= cost[t, -1] * 2
        alive[t[keep], age, j[keep]] = new[keep]
    valid = alive >= 0
    # A path starting at t-age survives here with that origin's unconditional
    # restart mass divided by K. Different last restart times are disjoint.
    fraction = valid.mean(2)
    fresh = np.ones(n)
    for t in range(1, n):
        fresh[t] -= sum(
            fraction[t, a] * fresh[t - a] for a in range(1, min(t + 1, MAX_CHAIN))
        )
    assert (fresh >= 0).all()
    prob = (
        np.stack([np.roll(fresh, a) for a in range(MAX_CHAIN)], 1)[:, :, None]
        * valid
        / K
    )
    assert np.allclose(prob.sum((1, 2)), 1)
    return alive.reshape(n, -1), prob.reshape(n, -1)


def energy(y, options, weights):
    """Exact energy score, including repeated outcomes and unequal weights."""

    def norm(v):
        return np.sqrt((v * v).mean(-1))

    delta = (norm(options - y[:, None]) * weights).sum(1)
    j, k = np.tril_indices(weights.shape[1], k=-1)
    products = weights[:, j] * weights[:, k]
    ix, pair = np.nonzero(products)
    adjustment = products[ix, pair] * norm(options[ix, j[pair]] - options[ix, k[pair]])
    return delta - np.bincount(ix, weights=adjustment, minlength=len(y))


def pulse_scale(volume, spot):
    """Rust Participation::Pulse on the historical 10-second close clock."""
    if (spot < 14).any() or (spot >= len(volume)).any():
        raise ValueError("missing closed volume")
    sums = np.r_[0, np.asarray(volume, dtype="i8").cumsum()]
    end = spot + 1
    recent = sums[end] - sums[end - 3]
    older = sums[end - 3] - sums[end - 15]
    r = (recent + 1) * 4.0 / (older + 4)
    return np.floor(10_000 * np.clip(r * np.sqrt(r), 0.4, 2.5) + 0.5).astype("i8")


def relative_scale(q, neighbors, beta):
    """Same past volumes yield exactly 1.0 irrespective of the direction."""
    diff = q[..., :3] - neighbors[..., :3]
    factor = np.exp(np.sum(diff * np.asarray(beta), axis=-1))
    return np.floor(10000 * factor.clip(0.5, 2.0) + 0.5).astype("i8")


def private_share(code, seconds):
    """Same fixed-share target for all methods. Never scale the outcome."""
    population = SCALE[code]["population"]
    retail = 4000 * max(1, round(population / 16000))
    available = round(10000 * (1 - retail / population))
    bps = [(available * weight + 40) // 80 for weight in (20, 25, 20)]
    bps.append(available - sum(bps))
    return bps[(10, 60, 300, 1800).index(seconds)]


def allocation_scores(amounts, hold, rows, choices, weights, share, factor):
    """Lot-rounded four-budget forecasts against the same share of observed L1."""
    effective = (share * factor + 5000) // 10000
    if effective.ndim == 1:
        effective = effective[:, None]
    target = np.log1p((amounts * share + 5000) // 10000)
    sigma = np.maximum(target[~hold].std(0), 1e-5)
    observed = target[hold] / sigma
    forecast = amounts[rows]
    result = []
    for start in range(0, len(weights), 1024):
        sl = slice(start, start + 1024)
        qty = (forecast[choices[sl]] * effective[sl, :, None] + 5000) // 10000
        result.append(energy(observed[sl], np.log1p(qty) / sigma, weights[sl]))
    return np.concatenate(result)


def evaluate(head, data, raw, curves, code, volume):
    bank = np.asarray(head["keys"], dtype="i4")
    rows = np.asarray([z["row"] for z in head["cases"]])
    labels = np.asarray(head["labels"])
    n = len(labels)
    source = raw["rows"]
    step = head["seconds"] // 10
    hold = data["day"] >= SPLIT
    assert (source[rows, 0] < SPLIT).all() and data["aligned"][hold].all()
    test = source[hold]
    days = test[:, 0]
    q = keys(
        project(data["x"][hold]),
        np.asarray(head["center"]),
        np.asarray(head["multiplier"]),
    )
    query = signatures(raw["lines"], test[:, 8], step)
    ids, base = search(
        q, bank[:n], source[rows[:n], 0], np.asarray(head["centers"]), labels, WIDTH
    )
    fresh, cost = [], []
    for start in range(0, len(q), 1024):
        sl = slice(start, start + 1024)
        best, ranked, _, _ = rerank(query[sl], curves, ids[sl], base[sl])
        fresh.append(best)
        cost.append(ranked)
    best, ranked = np.concatenate(fresh), np.concatenate(cost)
    atr20 = np.rint(20 * data["atr"][hold]).astype("i8")
    z = []
    outcomes = variables(data["p"].astype("i8"))
    share = private_share(code, head["seconds"])
    factor = pulse_scale(volume, test[:, 8])
    for p in outcomes:
        log = np.log1p(p)
        scale = np.maximum(log[~hold].std(0), 1e-5)
        z.append((log[hold] / scale, log[rows] / scale))
    record = {
        "code": code,
        "seconds": head["seconds"],
        "n": len(test),
        "roots": n,
        "cases": len(rows),
        "scores": {},
        "daily": {},
        "matches": {},
        "private_budget": {},
        "private_daily": {},
        "share_bps": share,
        "turnover": head["turnover"],
    }
    for mode in MODES:
        choices, values = (
            (best, ranked) if mode in ("curve", "follow") else (ids[:, :K], base[:, :K])
        )
        if mode in ("chain", "follow"):
            choices, weights = follow_distribution(
                head,
                test,
                source[rows],
                choices,
                values,
                atr20,
                q,
                bank,
                query,
                curves,
                mode,
            )
        else:
            weights = np.full(choices.shape, 1 / K)
        t, j = np.nonzero(weights)
        selected = choices[t, j]
        mass = weights[t, j] / len(test)
        record["matches"][mode] = {
            "mean_curve2": float(mass @ d2(curves[selected], query[t])),
            "mean_compact2": float(mass @ d2(bank[selected], q[t])),
            "follow_rate": float(weights[:, K:].sum() / len(test)),
        }
        if mode in ("retrieval", "follow"):
            scales = {mode: np.full_like(factor, 10000)}
            if mode == "follow":
                scales["market"] = factor
                scales["relative"] = relative_scale(
                    q[:, None], bank[choices], head["turnover"]
                )
            for name, adjust in scales.items():
                a = allocation_scores(
                    outcomes[0], hold, rows, choices, weights, share, adjust
                )
                record["private_budget"][name] = float(a.mean())
                record["private_daily"][name] = {
                    str(day): [int((days == day).sum()), float(a[days == day].sum())]
                    for day in np.unique(days)
                }
        scores = []
        for start in range(0, len(test), 1024):
            sl = slice(start, start + 1024)
            score = [
                energy(actual[sl], points[choices[sl]], weights[sl])
                for actual, points in z
            ]
            if start == 0 and mode in ("retrieval", "curve"):
                assert np.allclose(
                    score[0], exact_energy(z[0][0][sl], z[0][1][choices[sl]])
                )
            scores.append(np.column_stack(score))
        scores = np.concatenate(scores)
        record["scores"][mode] = dict(
            zip(METRICS, scores.mean(0).tolist(), strict=True)
        )
        record["daily"][mode] = {
            str(day): [int((days == day).sum()), *scores[days == day].sum(0).tolist()]
            for day in np.unique(days)
        }
    return record


def stats(rows):
    return {
        "n": sum(r["n"] for r in rows),
        "scores": summary(rows),
        "private_budget": {
            name: float(np.mean([r["private_budget"][name] for r in rows]))
            for name in rows[0]["private_budget"]
        },
        "matches": {
            mode: {
                k: float(np.mean([r["matches"][mode][k] for r in rows]))
                for k in rows[0]["matches"][mode]
            }
            for mode in MODES
        },
        "private_minus_retrieval_95": {
            name: paired_days(
                [{"daily": r["private_daily"]} for r in rows],
                "retrieval",
                name,
                ("budget",),
            )["budget"]
            for name in ("follow", "market", "relative")
        },
        "minus_retrieval_95": {
            mode: paired_days(rows, "retrieval", mode) for mode in MODES[1:]
        },
    }


def main():
    if os.name == "nt":
        windows_build_budget()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codes", nargs="+", choices=CODES, default=CODES)
    parser.add_argument("--cases", type=Path, default=LIBRARY)
    parser.add_argument("--data", type=Path, default=DATA)
    parser.add_argument("--cache", type=Path, default=CACHE)
    parser.add_argument("--out", type=Path, default=OUT / "plan-scores.json")
    args = parser.parse_args()
    records = []
    hashes = {}
    for code in args.codes:
        hashes[code] = loads((args.cases / f"{code}.hashes.json").read_bytes())
        assert all(
            digest(args.cases / k) == v
            for k, v in hashes[code].items()
            if k != "original"
        )
        model = loads((args.cases / f"{code}.json").read_bytes())
        volume = np.load(args.cache / f"{code}-blocks.npy")[:, 4].copy()
        for head in model["heads"]:
            s = head["seconds"]
            curves = np.fromfile(args.cases / f"{code}-{s}.curves", dtype="u1").reshape(
                -1, 360
            )
            fname = f"{code}-{s * 2}.npz"
            with (
                np.load(args.cache / fname) as raw,
                np.load(args.data / fname) as table,
            ):
                row = evaluate(head, table, raw, curves, code, volume)
            records.append(row)
            print(
                code,
                s,
                row["n"],
                [round(v["budget"], 5) for v in row["scores"].values()],
                "following",
                round(row["matches"]["follow"]["follow_rate"], 3),
                flush=True,
            )
        del model, head
    out = {
        "sha256": hashes,
        "summary": stats(records),
        "clocks": {
            str(s): stats([r for r in records if r["seconds"] == s])
            for s in (10, 60, 300, 1800)
        },
        "rows": records,
    }
    args.out.parent.mkdir(exist_ok=True, parents=True)
    write(args.out, out)
    print(out["summary"]["scores"])


if __name__ == "__main__":
    main()
