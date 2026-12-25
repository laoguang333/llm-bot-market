"""Read and verify all five books of a finished dividend experiment. No market reruns."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
from dividend_five_check import require
from dividend_five_report import VIEW

NAMES = ["S1", "S2", "S3", "S4", "S5"]
WAVES = (
    "waves",
    "swing",
    "draw",
    "selection",
    "inflow",
    "withdraw90",
    "refund100",
    "both90",
)
FIELDS = (
    "open",
    "high",
    "low",
    "close",
    "volume",
    "turnover_cents",
    "trades",
    "mean_center",
    "net_public",
    "net_trend",
    "positive_fraction",
)
O, H, L, C, V, A, N, D, P, T, F = range(len(FIELDS))


def sha(f):
    with f.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def load(f):
    return json.loads(f.read_bytes())


def original(root):
    tab = load(VIEW / "cycle" / "batches.json")
    refs = load(VIEW / "cycle" / "checksums.json")
    for name, b in tab.items():
        for key, args in b["commands"].items():
            pol, m, seed = key.split("-")
            ident = {
                "ticks": int(args[args.index("--ticks") + 1]),
                "seed": int(seed),
                "learners": int(args[args.index("--learners") + 1]),
                "policy": pol,
                "multiple": int(m[:-1]),
            }
            (ref,) = [r for r in refs if r["ident"] == ident]
            yield key, root / name / key, ref


def people(p):
    with (p / "accounts.jsonl").open(encoding="utf8") as f:
        return [json.loads(s) for s in f]


def account_summary(p, j):
    accounts = people(p)
    assert len(accounts) == j["accounts"] == j["earners"] + j["trading_only"] + 4
    eligible = [v for v in accounts if v["eligible"]]
    public = [v for v in accounts if not v["eligible"] and "policy" in v]
    require(
        len(eligible) == j["earners"] and len(public) == j["trading_only"],
        "payment roles",
    )
    for r in accounts:
        require(
            r["eligible"]
            or (
                r["stock_dividends"]
                == r["combo_dividends"]
                == r["passive_dividends"]
                == 0
                and not any(r.get("dividends_by_stock", []))
            ),
            "nonrecipient paid",
        )
        if "dividends_by_stock" in r:
            require(
                sum(r["dividends_by_stock"]) == r["stock_dividends"],
                "stock income mismatch",
            )

    def positions(rows, which):
        return [sum(r[which + "_shares"][i] for r in rows) for i in range(5)]

    return {
        "earners": len(eligible),
        "public": len(public),
        "research": len(accounts) - len(eligible) - len(public),
        "open_public": positions(public, "opening"),
        "end_public": positions(public, "closing"),
        "eligible_held": positions(eligible, "closing"),
        "ineligible_held": positions(
            [r for r in accounts if not r["eligible"]], "closing"
        ),
        "stock_income": [
            sum(r["dividends_by_stock"][s] for r in eligible) for s in range(5)
        ]
        if "dividends_by_stock" in accounts[0]
        else None,
        "cash": sum(r["cash"] for r in accounts),
        "initial_cash": sum(r["initial_cash"] for r in accounts),
    }


def read_ohlc(p, j):
    raw = load(p / "bars.json")
    require(
        raw["width"] == 5 and raw["stocks"] == NAMES and len(raw["bars"]) == 5,
        "stock layout",
    )
    n = j["ticks"] // 5
    out = np.empty((5, len(FIELDS), n), dtype=np.int64)
    for i, series in enumerate(raw["bars"]):
        require(
            len(series) == n
            and all(r["end"] == k * 5 + 4 for k, r in enumerate(series)),
            "tick alignment",
        )
        for k, field in enumerate(FIELDS):
            if k == T:
                col = (r["net_slots"][4] for r in series)
            elif k in (D, F):
                col = (round(r[field] * 100_000) for r in series)
            else:
                col = (r[field] for r in series)
            out[i, k] = np.fromiter(col, dtype=np.int64, count=n)
        a = out[i]
        require(
            (
                (a[V] > 0)
                & (a[N] > 0)
                & (a[L] > 0)
                & (a[L] <= np.minimum(a[O], a[C]))
                & (a[H] >= np.maximum(a[O], a[C]))
                & (a[A] >= a[L] * a[V])
                & (a[A] <= a[H] * a[V])
            ).all(),
            "ohlc and turnover",
        )
        require(
            int(a[N].sum()) == j["stocks"][i]["trades"]
            and j["stocks"][i]["stock"] == NAMES[i],
            "trade count",
        )
    require(out[:, N].sum() == j["trades"], "market volume")
    return out


def mark20(series):
    """Scenario valuation uses the final 20 ticks' VWAP, truncated to cents."""
    qty = int(series[V, -4:].sum())
    if not qty:
        return int(series[C, -1])
    return int(series[A, -4:].sum()) // qty


def cache_market(p, key, cache, ref=None):
    cache.mkdir(exist_ok=True, parents=True)
    target = cache / f"{key}.npz"
    digest = {f: sha(p / f) for f in ["summary.json", "accounts.jsonl", "bars.json"]}
    if ref:
        require(
            all(v == ref["files"][k] for k, v in digest.items()),
            f"{key} input has changed",
        )
    if target.exists():
        with np.load(target) as saved:
            if json.loads(str(saved["meta"]))["digests"] == digest:
                return
    j = load(p / "summary.json")
    facts = account_summary(p, j)
    a = read_ohlc(p, j)
    require(
        [mark20(series) for series in a] == [row["mark"] for row in j["stocks"]],
        "invalid five-stock end marks",
    )
    require(
        np.array_equal(facts["open_public"] + a[:, P].sum(axis=1), facts["end_public"]),
        "unpaid traders' holdings",
    )
    five = j["settings"]["five"]
    g = five["growth"]
    require(
        bool(five.get("growth_waves")) == (key.split("-")[0] in WAVES),
        "wrong long growth path",
    )
    require(
        g["stock"] == 4
        and np.all(
            a[4, D, (five.get("growth_ticks", j["ticks"]) * 19 // 20) // 5 :]
            == 25 * 100_000 * g["multiple"]
        ),
        "S5 terminal center",
    )
    meta = dict(
        key=key,
        ticks=j["ticks"],
        seed=j["seed"],
        policy=key.split("-")[0],
        multiple=g["multiple"],
        capital=five.get("capital"),
        rights=five.get("rights"),
        calendar=five.get("growth_ticks", j["ticks"]),
        float=[v["initial_shares"] for v in j["stocks"]],
        digests=digest,
        **facts,
    )
    tmp = target.with_suffix(".partial.npz")
    np.savez(tmp, values=a, meta=json.dumps(meta))
    tmp.replace(target)


def take(cache, key):
    with np.load(cache / f"{key}.npz") as x:
        return json.loads(str(x["meta"])), x["values"]


def control_key(key):
    return (
        key.replace("waves-", "rolling-")
        .replace("swing-", "trailing-")
        .replace("-10x-", "-1x-")
    )


def verify_pairs(cache, keys):
    for key in keys:
        if "-10x-" not in key:
            continue
        j, x = take(cache, key)
        k, y = take(cache, control_key(key))
        require(
            j["seed"] == k["seed"] and j["calendar"] == k["calendar"], "wrong match"
        )
        require(
            np.array_equal(x[:4, D], y[:4, D])
            and np.array_equal(
                x[:, :, : j["calendar"] // 50], y[:, :, : j["calendar"] // 50]
            ),
            "different background or pre-lift",
        )
        require((y[4, D, -1], x[4, D, -1]) == (2_500_000, 25_000_000), "unpaired end")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", type=Path, required=True)
    p.add_argument("--cache", type=Path, required=True)
    args = p.parse_args()
    studies = list(original(args.source))
    for i, (key, path, ref) in enumerate(studies):
        cache_market(path, key, args.cache, ref)
        if i % 5 == 0:
            print(i + 1, key, flush=True)
    verify_pairs(args.cache, [row[0] for row in studies])
    print("Checked", len(studies), "five-stock markets.")


if __name__ == "__main__":
    main()
