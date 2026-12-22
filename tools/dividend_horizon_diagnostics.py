"""Post-hoc checks on the fixed ten-market output. No additional simulation."""

import argparse
import base64
import gzip
import json
from collections import Counter
from pathlib import Path
from statistics import mean, median

import numpy as np
from dividend_horizon_metrics import STAGE
from dividend_lab import digest
from dividend_pressure import HORIZON_SEEDS
from dividend_pressure_metrics import BROAD, MAIN, UNIVERSE, confirm, prices
from dividend_reversal_report import grouped, write_csv
from dividend_turn_metrics import require
from dividend_windows import read


def package(folder):
    text = (folder / "data.js").read_text(encoding="utf8").strip()
    payload = json.loads(text.removeprefix("window.horizonPack=").removesuffix(";"))
    require(payload["meta"] == read(folder / "summary.json"), "package mismatch")
    return payload


def unpack(package, seed, stock):
    return json.loads(
        gzip.decompress(base64.b64decode(package["data"][f"{seed}-{stock}"]))
    )


def candles(rows, period):
    """Aggregate nonempty five-tick candles from this study. Prices in yuan."""
    n = period // 5
    require(
        period in (5, 20, 50, 100, 250, 500)
        and len(rows) % n == 0
        and all(r[4] for r in rows),
        "incomplete data",
    )
    data = np.asarray(rows, dtype=float).reshape(-1, n, len(rows[0]))
    out = np.column_stack(
        [
            data[:, 0, 0],
            data[:, -1, 1],
            data[:, :, 2].min(axis=1),
            data[:, :, 3].max(axis=1),
            data[:, :, 4].sum(axis=1),
            data[:, :, 16].sum(axis=1),
            data[:, :, 17].sum(axis=1),
            data[:, -1, 18],
            data[:, :, 8].sum(axis=1),
            data[:, -1, 7],
        ]
    )
    out[:, :4] /= 100
    return out


def ema(series, span):
    y = np.empty(len(series), dtype=float)
    y[0] = series[0]
    for j in range(1, len(y)):
        y[j] = y[j - 1] + (series[j] - y[j - 1]) * 2 / (span + 1)
    return y


def macd(close):
    d = ema(close, 12) - ema(close, 26)
    e = ema(d, 9)
    return np.column_stack((d, e, 2 * (d - e)))


def counts(p, rule):
    n = Counter()
    last = -1000
    for i in range(12, len(p) - rule.horizon):
        if i - last >= 12 and confirm(p, i, rule) is not None:
            n[i // STAGE + 1] += 1
            last = i
    return n


HORIZONS = (20, 40, 100, 200, 300, 500, 1000)


def follow_path(p, tick):
    """Measure past extension and future returns independently at a completed bar."""
    i = tick // 20
    require(tick % 20 == 19 and 0 <= i < len(p), "invalid trigger close")
    row = {"above500": 100 * (p[i] / mean(p[i - 25 : i]) - 1) if i >= 25 else None}
    for t in HORIZONS:
        j = i + t // 20
        row[f"ret{t}"] = 100 * (p[j] / p[i] - 1) if j < len(p) else None
        row[f"min{t}"] = (
            100 * (min(p[i + 1 : j + 1]) / p[i] - 1) if j < len(p) else None
        )
    return row


def follow_summary(shots):
    """Use the same observations at every horizon. No right-censored cases."""
    for high in (0, 1):
        subset = [
            s for s in shots if (s["share"] >= 25) == high and s["ret1000"] is not None
        ]
        if not subset:
            continue
        for t in HORIZONS:
            returns = [s[f"ret{t}"] for s in subset]
            yield {
                "high": high,
                "ticks": t,
                "n": len(subset),
                "seeds": len({s["seed"] for s in subset}),
                "median": median(returns),
                "mean": mean(returns),
                "drop_at_end": sum(r <= -6 for r in returns),
                "ever_dropped": sum(s[f"min{t}"] <= -6 for s in subset),
            }


def match(shots, control_level=False):
    """Greedy nearest matches within market and 5,000-tick third, no reuse."""
    if control_level:
        shots = [s for s in shots if s["above500"] is not None]
    for key, group in grouped(shots, ["seed", "stage"]):
        choices = []
        for i, h in enumerate(group):
            if h["share"] < 25:
                continue
            for j, l in enumerate(group):
                if l["share"] >= 25:
                    continue
                gap = abs(h["surge"] - l["surge"])
                distance = abs(h["above500"] - l["above500"]) if control_level else 0
                if gap <= 0.5 and distance <= 1:
                    choices.append((gap / 0.5 + distance, i, j))
        seen = set()
        for _, i, j in sorted(choices):
            if i in seen or j in seen:
                continue
            seen.update([i, j])
            row = dict(key, gap=abs(group[i]["surge"] - group[j]["surge"]))
            for prefix, n in [("high", i), ("low", j)]:
                for field in (
                    "stock",
                    "tick",
                    "share",
                    "surge",
                    "above500",
                    "ret40",
                    "ret100",
                    "drop",
                ):
                    row[f"{prefix}_{field}"] = group[n][field]
            yield row


def contrasts(shots):
    for population in ("all", "first5", "last5", "stage1", "stage2", "stage3", "trim"):
        rows = [
            r
            for r in shots
            if population == "all"
            or population == ("first5" if r["seed"] <= HORIZON_SEEDS[4] else "last5")
            or population == f"stage{r['stage']}"
            or (population == "trim" and 1000 <= r["tick"] < 14779)
        ]
        for threshold in (20, 25, 30):
            for lo, hi in ((4, None), (4, 6), (6, 8), (8, 12), (12, None)):
                if (threshold != 25 or population != "all") and (
                    lo != 4 or hi is not None
                ):
                    continue
                for high in (0, 1):
                    values = [
                        r
                        for r in rows
                        if r["surge"] >= lo - 1e-7
                        and (hi is None or r["surge"] < hi)
                        and (r["share"] >= threshold) == high
                    ]
                    if not values:
                        continue
                    yield {
                        "population": population,
                        "threshold": threshold,
                        "lo": lo,
                        "hi": hi,
                        "high": high,
                        "seeds": len({r["seed"] for r in values}),
                        "n": len(values),
                        "mean_surge": mean(r["surge"] for r in values),
                        "drop": sum(r["drop"] for r in values),
                        "drop_pct": 100 * mean(r["drop"] for r in values),
                        "continued": sum(r["continued"] for r in values),
                        "mean100": mean(r["ret100"] for r in values),
                        "median100": median(r["ret100"] for r in values),
                    }


def compare_rank(rows, feature):
    """Within-market descriptive concordance. No model tuning or trading."""
    yes = [r[feature] for r in rows if r["drop"]]
    no = [r[feature] for r in rows if not r["drop"]]
    if not yes or not no:
        return None
    return mean((a > b) + 0.5 * (a == b) for a in yes for b in no)


def persistence(close, period, shift):
    """Sign agreement of successive completed close changes, after tick 4999.

    Flat changes separate runs. Compute the shuffled baseline separately for
    each stock, conditional on both adjacent changes being nonzero.
    """
    x = np.asarray(close)[999 + shift // 5 :: period // 5]
    signs = np.sign(np.diff(x))
    pairs = signs[:-1] * signs[1:]
    up, down = int((signs > 0).sum()), int((signs < 0).sum())
    count = up + down
    expected = (
        (up * (up - 1) + down * (down - 1)) / (count * (count - 1)) if count > 1 else 0
    )
    valid = int((pairs != 0).sum())
    return {
        "pairs": len(pairs),
        "live": valid,
        "same": int((pairs == 1).sum()),
        "expected": expected * valid,
    }


def lag_profile(tapes):
    """Within-path lag correlations of 20-tick log returns, with no cross-stage pairs."""
    for kind, series in tapes.items():
        data = np.asarray(series)
        require(
            data.shape == (len(HORIZON_SEEDS) * len(UNIVERSE), STAGE * 3), "wrong paths"
        )
        for stage in (2, 3):
            prices = data[:, (stage - 1) * STAGE - 1 : stage * STAGE]
            moves = np.diff(np.log(prices), axis=1)
            for k in range(1, 51):
                left, right = moves[:, :-k], moves[:, k:]
                x = left - left.mean(axis=1, keepdims=True)
                y = right - right.mean(axis=1, keepdims=True)
                r = (x * y).mean(axis=1) / (x.std(axis=1) * y.std(axis=1))
                require(np.isfinite(r).all(), "undefined return correlation")
                per_market = r.reshape(len(HORIZON_SEEDS), len(UNIVERSE)).mean(axis=1)
                yield {
                    "price": kind,
                    "stage": stage,
                    "lag": k * 20,
                    "pairs_per_path": STAGE - k,
                    "p10": float(np.quantile(r, 0.10)),
                    "median": float(np.median(r)),
                    "p90": float(np.quantile(r, 0.90)),
                    "negative_paths": int((r < 0).sum()),
                    "negative_markets": int((per_market < 0).sum()),
                }


def diagnostic(folder, runs):
    bundle = package(folder)
    manifest = read(runs / "manifest.json")
    require(
        digest(runs / "manifest.json") == bundle["meta"]["manifest"], "batch changed"
    )
    shots = [x.copy() for x in bundle["surges"] if x["stock"] != 5]
    phases = []
    rhythms = []
    tapes = {"vwap": [], "close": []}
    cash = []
    for seed in HORIZON_SEEDS:
        name = f"quiet-protect-{seed}"
        src = runs / name
        for key in ("summary.json", "accounts.jsonl", "bars.json"):
            require(
                digest(src / key) == manifest["runs"][name]["hashes"][key],
                "raw source changed",
            )
        summary = read(src / "summary.json")
        initial = end = 0
        with (src / "accounts.jsonl").open(encoding="utf8") as file:
            for line in file:
                account = json.loads(line)
                initial += account["initial_cash"]
                end += account["cash"]
        require(end - initial == -summary["treasury"], "cash including order reserves")
        cash.append(
            {
                "seed": seed,
                "initial": initial / 100,
                "final": end / 100,
                "dividends": sum(r["paid"] for r in summary["groups"].values()) / 100,
                "fees": sum(r["fees"] for r in summary["groups"].values()) / 100,
                "cash_pct": 100 * (end / initial - 1),
            }
        )
        market = read(src / "bars.json")["bars"]
        close = [[row["close"] for row in market[s]] for s in UNIVERSE]
        for period in (5, 20, 50, 100, 250, 500):
            for shift in range(0, period, 5):
                totals = Counter()
                for col in close:
                    totals.update(persistence(col, period, shift))
                rhythms.append(dict(seed=seed, period=period, offset=shift, **totals))
        for s in range(10):
            bars = market[s]
            tape = unpack(bundle, seed, s + 1)
            require(
                len(tape) == len(bars) == 3000
                and all(
                    row[:7]
                    == [
                        b[k]
                        for k in (
                            "open",
                            "close",
                            "low",
                            "high",
                            "volume",
                            "turnover_cents",
                            "trades",
                        )
                    ]
                    for b, row in zip(bars, tape, strict=True)
                ),
                "candle mismatch",
            )
            if s not in UNIVERSE:
                continue
            p = prices(bars)
            tapes["vwap"].append(p)
            tapes["close"].append([b["close"] for b in bars[3::4]])
            indicators = {}
            for period in (5, 20, 100):
                close = candles(tape, period)[:, 1]
                indicators[period] = macd(close)[:, 2] * 100 / close
            for shot in shots:
                if (shot["seed"], shot["stock"]) != (seed, s + 1):
                    continue
                t = shot["tick"]
                follow = follow_path(p, t)
                for field in ("ret40", "ret100", "min100"):
                    require(abs(follow[field] - shot[field]) < 1e-6, "return mismatch")
                shot.update(follow)
                shot["share"] = 100 * shot["bought"] / shot["before_volume"]
                shot["drop"] = int(shot["ret100"] <= -6)
                for period, hist in indicators.items():
                    # No open higher-timeframe candle, even when the surge began mid-bar.
                    index = (t + 1) // period - 1
                    require(index >= 0, "no completed indicator")
                    shot[f"hist{period}"] = float(hist[index])
            high, broad = counts(p, MAIN), counts(p, BROAD)
            for stage in range(1, 4):
                first = (stage - 1) * STAGE
                last = first + STAGE
                epochs = [
                    r
                    for r in bundle["peaks"]
                    if r["seed"] == seed and r["stock"] == s + 1 and r["stage"] == stage
                ]
                require(len(epochs) == high[stage], "peak count changed")
                phases.append(
                    {
                        "seed": seed,
                        "stage": stage,
                        "stock": s + 1,
                        "high": high[stage],
                        "broad": broad[stage],
                        "over_open": sum(q >= 1200 for q in p[first:last]),
                        "trimmed": sum(1000 <= r["peak"] < 14779 for r in epochs),
                    }
                )
    ranked = []
    for key, group in grouped(shots, ["seed"]):
        enough_history = [r for r in group if r["above500"] is not None]
        ranked.append(
            dict(
                key,
                n=len(group),
                drops=sum(t["drop"] for t in group),
                n500=len(enough_history),
                above500=compare_rank(enough_history, "above500"),
                share500=compare_rank(enough_history, "share"),
                **{
                    k: compare_rank(group, k)
                    for k in ("surge", "share", "hist5", "hist20", "hist100")
                },
            )
        )
    return {
        "triggers": shots,
        "thresholds": list(contrasts(shots)),
        "matches": list(match(shots)),
        "matched_levels": list(match(shots, control_level=True)),
        "follow": list(follow_summary(shots)),
        "rank": ranked,
        "levels": phases,
        "cash": cash,
        "rhythm": rhythms,
        "lag": list(lag_profile(tapes)),
    }


def main():
    cmd = argparse.ArgumentParser(description=__doc__)
    cmd.add_argument("--runs", type=Path, required=True)
    cmd.add_argument("--report", type=Path, required=True)
    arg = cmd.parse_args()
    for name, rows in diagnostic(arg.report, arg.runs / "horizon").items():
        write_csv(arg.report / (name + ".csv"), rows)
        print(name, len(rows))


if __name__ == "__main__":
    main()
