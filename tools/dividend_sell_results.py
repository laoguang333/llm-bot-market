"""Summarize the V4 sell experiments by original episode, not by simulated tick.

The target is a failed breakout *after* the trial seller stops. Partial
buybacks never enter the closed cash comparison. Prices in the ledgers are
integer cents. All windows below are in open tick time from confirmation.
"""

import csv
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

import numpy as np

if __package__:
    from .dividend_liquidity import ROOT, require
    from .dividend_macd import evidence, macd, signed_indicators
    from .dividend_macd_tape import BAR, DAY, OPEN, candles, read_tape
else:
    from dividend_liquidity import ROOT, require
    from dividend_macd import evidence, macd, signed_indicators
    from dividend_macd_tape import BAR, DAY, OPEN, candles, read_tape


def read(file):
    return json.loads(file.read_bytes())


def digest(file):
    with file.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def save_csv(file, rows):
    with file.open("w", encoding="utf-8", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def grouped(rows, *keys):
    result = defaultdict(list)
    for r in rows:
        result[tuple(r[k] for k in keys)].append(r)
    return result


def median_of(values):
    clean = [v for v in values if v is not None]
    return round(float(median(clean)), 3) if clean else None


def closes(bars, initial):
    """An empty bar carries the last print only for mark-to-market comparisons."""
    c = bars[:, 3].copy()
    for i in np.flatnonzero(c == 0):
        c[i] = c[i - 1] if i else initial
    return c


class Recheck:
    """Recompute the old pair at B+8. No ex-post search for a nicer peak."""

    def __init__(self, raw, cases):
        self.inputs = {}
        for stock, line in enumerate(raw):
            x, _ = candles(line[: 495 * OPEN // BAR], BAR)
            aligned = signed_indicators(x)[1]
            for case in cases:
                if case["stock"] != stock:
                    continue
                i, a, r, b, seen = [case[k] for k in ("i", "a", "r", "b", "seen")]
                ix = (i, a, r, b, b + 8, 1)
                require(evidence(x, {1: aligned}, ix)["kind"] != 4, "unresolved original")
                self.inputs[case["at"]] = (x, aligned, ix, seen)

    def kind(self, at, bars):
        if at not in self.inputs:
            return None
        x, aligned, ix, seen = self.inputs[at]
        tail = slice(seen + 1, ix[4] + 1)
        n = ix[4] - seen
        if not np.all(bars[:n, 4]):
            return None
        # MACD is linear. All differences are zero through confirmation,
        # so the perturbation starts with zero EMA states.
        delta = macd(np.r_[0, bars[:n, 3] - x[tail, 3]])
        series = []
        for old, diff in zip(aligned, delta):
            y = old[: tail.stop].copy()
            y[tail] += diff[1:]
            series.append(y)
        return evidence(x[: tail.stop], {1: series}, ix)["kind"]


def outcome(c, high, price):
    # Inclusive +85..+160 and +145..+160 five-tick closes respectively.
    end = float(c[28:32].mean())
    late = float(c[16:32].mean())
    after = float(c[60:64].mean())
    return {
        "mean40": float(c[4:8].mean()),
        "late": late,
        "end": end,
        "after": after,
        "held": max(late, end) <= high,
        "stopped": max(late, end) <= price,
        "above200": bool(min(c[24:40].mean(), c[36:40].mean()) > high),
        "held200": bool(max(c[24:40].mean(), c[36:40].mean()) <= high),
        "back_above": bool(min(c[48:64].mean(), after) > high),
        "held320": bool(max(c[48:64].mean(), after) <= high),
    }


def digest_prefix(row):
    # The completion phase must reproduce every initial fill and all 48
    # five-tick price, volume, participant-flow and trade-value aggregates.
    payload = [row["bars"][:48], [f for f in row["fills"] if f[0] <= 240]]
    return hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode()).digest()


def summarize(row, window, recheck=None, deadline=240):
    case, plan = row["case"], row["plan"]
    at, price, high = (case[k] for k in ("at", "price", "high"))
    key = (at, plan["style"], plan["cap"], plan["lag"])
    b = np.asarray(row["bars"], dtype=np.int64)
    c = closes(b, price)
    fills = row["fills"]
    sold = sum(-q for _, _, q, _, _ in fills if q < 0)
    bought = sum(q for _, _, q, _, _ in fills if q > 0)
    require((sold, bought) == (row["sold"], row["bought"]), str(key))
    require(-sum(p * q + fee for _, p, q, fee, _ in fills) == row["cash_change"], str(key))
    require(sum(fee for _, _, _, fee, _ in fills) == row["fees"], "fees")
    require(len(b) >= 64 and b.shape[1] == 12, "short measurement")
    require(b[:, 8].sum() == bought - sold, "trial position")
    require(
        not b[(window + plan["lag"] + 4) // 5 : 32, 8].any(), "continued sales contaminate late window"
    )
    require(all(0 < abs(q) <= 40 for _, _, q, _, _ in fills), "fill clip")
    sell_key = tuple(tuple(f) for f in fills if f[2] < 0)
    for age, _, _, _, _ in sell_key:
        require(plan["lag"] < age <= plan["lag"] + window, "sale timing")
    if plan["cover"]:
        require(all(161 <= age <= deadline for age, _, q, _, _ in fills if q > 0), "cover")
    cost = -row["cash_change"] / 100 if plan["cover"] and bought == sold else None
    # This mark values the missing inventory at the original confirmation
    # close. It does not equal the fee or a realized loss.
    partial = plan["cover"] and bought != sold
    result = dict(
        window=window,
        **case,
        **plan,
        **outcome(c, high, price),
        cap_yuan=price * plan["cap"] / 100,
        sold=sold,
        bought=bought,
        marked=price * sold / 100,
        cost=cost,
        fees=row["fees"] / 100,
        passive=row["passive"],
        sell_yuan=row["proceeds"] / 100,
        buy_yuan=row["spent"] / 100,
        incomplete=partial,
        finish=max((f[0] for f in fills if f[2] > 0), default=0),
        first_sale=sell_key[0][0] if sell_key else None,
        last_sale=sell_key[-1][0] if sell_key else None,
        distinct=sell_key,
        direct=sum(row["direct"]),
        same_prefix=digest_prefix(row),
        no_cross=not bool(np.any(b[:32, 1] > high)),
        close160=int(c[31]),
        close320=int(c[63]),
        low160=int(b[:32, 2][b[:32, 4] > 0].min()),
        peak160=int(b[:32, 1].max()),
        peak=int(b[:, 1].max()),
        first_peak=int(b[:, 1].argmax() + 1) * BAR,
        funds40=int(b[:8, 5:8].sum()),
        funds160=int(b[:32, 5:8].sum()),
        flow=int(b[16:32, 9].sum() - b[16:32, 10].sum()),
        vw160=float(b[28:32, 11].sum() / b[28:32, 4].sum()),
        kind=recheck.kind(at, b) if recheck else None,
    )
    return result


def verify_positions(row, seats):
    """Validate each desk's round trip, including inventory left untouched."""
    p = row["plan"]
    # Older single-seat ledgers only have an aggregate account.
    if seats == 1 and "positions" not in row:
        return
    accounts = row["positions"]
    require(len(accounts) == seats and p["cap"] % seats == 0, "seat count")
    for sold, bought, _ in accounts:
        require(0 <= sold <= p["cap"] // seats, "seat inventory")
        if p["style"] != "buy_one":
            require(0 <= bought <= sold and (p["cover"] or not bought), "seat buyback")
        if seats == 2 and p["cover"]:
            require(bought == sold, "unsettled seat")
    require(
        [sum(items) for items in zip(*accounts)] == [row[k] for k in ("sold", "bought", "cash_change")],
        "seat ledger",
    )


def verify_arms(folder, name, raw, recheck):
    out = folder / (name + "-run")
    spec, verify = read(out / "plan.json"), read(out / "verified.json")
    meta = read(folder / (name + ".manifest.json"))
    require(digest(out / "plan.json") == meta["plan_sha256"], "changed plan")
    complete = spec.get("complete", [])
    exe = "complete.exe" if complete else "dividend-sell.exe"
    require(digest(folder / exe) == meta["binary_sha256"], "binary")
    require(verify["accounts"] == 807 and verify["seed"] == 569999045, "roster")
    cases = {a["at"]: a for a in spec["cases"]}
    expected = Counter()
    for t in cases:
        expected[t, "control", 0, 0, False] = 2
        for lag in spec["delays"]:
            expected[t, "buy_one", 0, lag, False] = 1
            for style in spec["styles"]:
                for q in spec["grid"]:
                    expected[t, style, q, lag, True] = 1
                    if not lag and spec["pair_hold"]:
                        expected[t, style, q, lag, False] = 1
    for t, style, q, lag in complete:
        expected[t, style, q, lag, True] = 1
    actual = Counter()
    prior = None
    with (out / "results.jsonl").open(encoding="utf-8") as f:
        for line in f:
            row = json.loads(line)
            c = row["case"]
            at = c["at"]
            require(c == cases[at], "different case")
            dual = spec.get("two_desks", False)
            verify_positions(row, 2 if dual and row["plan"]["style"] != "buy_one" else 1)
            continuous = complete or dual or spec.get("continuous_cover", False)
            r = summarize(row, spec["window"], recheck, 560 if continuous else 240)
            if r["style"] == "guarded":
                require(all(100 * f[1] >= c["price"] * 97 for f in r["distinct"]), "floor price")
            actual[at, r["style"], r["cap"], r["lag"], r["cover"]] += 1
            if r["style"] == "control":
                i = ((at // DAY) * OPEN + at % DAY) // BAR
                official = raw[c["stock"], i + 1 : i + 1 + spec["horizon"] // BAR]
                require(
                    np.array_equal(official, np.array(row["bars"])[:, :8]),
                    f"sealed OHLCV or fund mismatch at T{at}",
                )
                require(r["kind"] != 4, "unresolved in zero control")
            if spec["pair_hold"] and r["cap"] and not r["lag"]:
                if r["cover"]:
                    prior = row["bars"][:32]
                else:
                    require(prior == row["bars"][:32], "backdated exit")
                    prior = None
            yield r
    require(actual == expected and sum(actual.values()) == verify["trials"], name)
    require(verify["controls"] == 2 * len(cases) and prior is None, "pairs")


def add_completion(rows, retries):
    """Use a closed cash ledger, never the value of a still-open shortfall."""

    def identity(r):
        return r["at"], r["window"], r["style"], r["cap"], r["lag"]

    completed = {identity(r): r for r in retries if r["cover"]}
    for r in rows:
        if not r["incomplete"]:
            continue
        follow = completed.pop(identity(r))
        require(follow["same_prefix"] == r["same_prefix"], "changed pre-completion path")
        require(follow["sold"] == follow["bought"] == r["sold"], "stock still outstanding")
        require(240 < follow["finish"] <= 560, "wrong completion window")
        # Keep the original +320 outcome, which has a hard stop at +240.
        for k in ("cost", "fees", "buy_yuan", "finish"):
            r[k] = follow[k]
        r["after_continuous_cover"] = follow["after"]
        r["recovered_continuous"] = follow["back_above"]
        r["held_continuous"] = follow["held320"]
    require(not completed, "unmatched retry")


def clusters(rows):
    """Five nearby starts are sensitivity checks, not independent markets."""
    result = []
    for (at, window, style, cap), group in grouped(
        [r for r in rows if r["cover"]], "at", "window", "style", "cap"
    ).items():
        require(sorted(r["lag"] for r in group) == list(range(5)), "missing entry lag")
        won = [r for r in group if r["held"]]
        distinct = len({r["distinct"] for r in won if r["sold"]})
        result.append(
            {
                "at": at,
                "window": window,
                "style": style,
                "cap": cap,
                "stock": group[0]["stock"],
                "hits": len(won),
                "stopped": sum(r["stopped"] for r in group),
                "no_cross": sum(r["no_cross"] for r in group),
                "winning_paths": distinct,
                "passed": len(won) >= 4,
                "diverse": len(won) >= 4 and distinct >= 3,
                "sold": median_of(r["sold"] for r in group),
                "value": median_of(r["marked"] for r in group),
                "cost": median_of(r["cost"] for r in group),
                "end": median_of(r["end"] for r in group),
                "profit_count": sum(r["cost"] is not None and r["cost"] < 0 for r in group),
                "retained": sum(r["kind"] == 4 for r in group),
                "above_after": sum(r.get("recovered_continuous", r["back_above"]) for r in won),
            }
        )
    return result


def threshold(group, test="diverse"):
    """Lowest tested cap passing here and at all larger tested caps.

    Report the unsmoothed counts too.  A lone success surrounded by failures
    is not a lower bound on the amount required.
    """
    result = None
    for r in sorted(group, key=lambda r: -r["cap"]):
        if r["cap"] <= 1 or not r[test]:
            break
        result = r
    return result


def grids(rows, outcomes, base):
    prices = {t: c["price"] for t, c in base.items()}
    lag_rows = grouped([r for r in rows if r["cover"]], "window", "style", "cap")
    table = []
    for (window, style, cap), items in sorted(grouped(outcomes, "window", "style", "cap").items()):
        g = lag_rows[window, style, cap]
        require(len(items) == len(base), "unbalanced grid")
        total = len(g)
        held = [r for r in g if r["held"]]
        mids = [r for r in g if r["incomplete"] or r["finish"] > 240]
        active = [r for r in g if r["sold"] > 0]
        shut = [r for r in active if r["cost"] is not None]
        table.append(
            {
                "window": window,
                "style": style,
                "cap": cap,
                "cases": len(items),
                "branches": total,
                "below_high": len(held),
                "repeat": sum(i["passed"] for i in items),
                "distinct_repeat": sum(i["diverse"] for i in items),
                "below_confirm": sum(i["stopped"] for i in items),
                "confirmed_repeat": sum(i["stopped"] >= 4 for i in items),
                "no_higher_trade": sum(i["no_cross"] for i in items),
                "no_higher_trade_repeat": sum(i["no_cross"] >= 4 for i in items),
                "held_after_cover": sum(r["held"] and r.get("held_continuous", r["held320"]) for r in g),
                "active": len(active),
                "filled_median": median_of(i["sold"] for i in items),
                "budget_median_yuan": median_of(prices[i["at"]] * cap / 100 for i in items),
                "sold_median_yuan": median_of(i["value"] for i in items),
                "cost_median_yuan": median_of(r["cost"] for r in shut),
                "cost_if_held_yuan": median_of(r["cost"] for r in held if r["sold"]),
                "cost_p90_yuan": round(float(np.quantile([r["cost"] for r in shut], 0.9)), 2)
                if shut
                else None,
                "profitable": sum(r["cost"] < 0 for r in shut),
                "incomplete_at_240": len(mids),
                "pace_effect_cents": median_of(base[i["at"]]["end"] - i["end"] for i in items),
                "kept_kind4": sum(i["retained"] for i in items),
            }
        )
    return table


def cases_summary(metadata, outcomes, base):
    indexed = grouped(outcomes, "at", "window", "style")
    rows = []
    for c in metadata:
        at = c["at"]
        original = base[at]
        row = {
            "stock": "S" + str(c["stock"] + 1),
            "confirmed": at,
            "path": c["shape"],
            "flat_also_resolves": int(c["frozen"] != 4),
            "confirmation": c["price"] / 100,
            "high": c["high"] / 100,
            "end_original": round(original["end"] / 100, 5),
            "after_original": round(original["after"] / 100, 5),
            "volume_before": c["recent_volume"],
        }
        for window, style in [
            (40, "even"),
            (40, "early"),
            (40, "rebound"),
            (40, "ceiling"),
            (80, "even"),
            (80, "early"),
        ]:
            group = indexed[at, window, style]
            name = f"{style}{window}_"
            lo = threshold(group)
            raw = [v["cap"] for v in group if v["passed"] and v["cap"] > 1]
            row[name + "first4"] = min(raw, default=None)
            for k in ("cap", "hits", "sold", "value", "cost"):
                row[name + k] = lo[k] if lo else None
        rows.append(row)
    return rows


def compare(rows, aggregate, base, cases):
    """One vote per episode. Never select the best timing after seeing outcomes."""
    by_time = {c["at"]: c for c in cases}
    table = grouped(aggregate, "window", "style", "cap")
    market = grouped(aggregate, "at", "window", "style")
    raw = grouped(rows, "window", "style", "cap")
    summary = {}
    for window in (40, 80):
        pairs = [
            (threshold(market[t, window, "even"]), threshold(market[t, window, "early"]))
            for t in by_time
        ]
        common = [(a, b) for a, b in pairs if a and b]
        summary[f"matched{window}"] = {
            "both": len(common),
            "even_shares": median_of(a["cap"] for a, _ in pairs if a),
            "even_marked_yuan": median_of(a["value"] for a, _ in pairs if a),
            "early_shares": median_of(b["cap"] for _, b in pairs if b),
            "early_marked_yuan": median_of(b["value"] for _, b in pairs if b),
            "only_even": sum(bool(a and not b) for a, b in pairs),
            "only_early": sum(bool(b and not a) for a, b in pairs),
            "early_needs_less": sum(b["cap"] < a["cap"] for a, b in common),
            "equal": sum(b["cap"] == a["cap"] for a, b in common),
            "early_needs_more": sum(b["cap"] > a["cap"] for a, b in common),
            "early_cost_less": sum(
                b["cost"] < a["cost"]
                for a, b in common
                if a["cost"] is not None and b["cost"] is not None
            ),
            "early_cost_more": sum(
                b["cost"] > a["cost"]
                for a, b in common
                if a["cost"] is not None and b["cost"] is not None
            ),
            "median_early_minus_even_shares": median_of(b["sold"] - a["sold"] for a, b in common),
            "median_early_minus_even_cost": median_of(
                b["cost"] - a["cost"]
                for a, b in common
                if a["cost"] is not None and b["cost"] is not None
            ),
        }
    # An 80-tick seller has less time off the book before +160.
    # Compare immediately started, unrepurchased sales at equal time off
    # (120 open ticks from scheduled end). Both controls must still be up.
    lasting = {t for t, b in base.items() if b["above200"]}
    matched_pause = {}
    for cap in [200, 400, 800, 1200, 1600]:
        a, b = [
            {r["at"]: r for r in raw[w, "even", cap] if not r["cover"] and not r["lag"]}
            for w in [40, 80]
        ]
        both_full = [t for t in lasting if a[t]["sold"] == b[t]["sold"] == cap]
        matched_pause[str(cap)] = {
            "n": len(lasting),
            "short_160": sum(a[t]["held"] for t in lasting),
            "long_160": sum(b[t]["held"] for t in lasting),
            "long_200": sum(b[t]["held200"] for t in lasting),
            "same_quantity": len(both_full),
            "both_filled_short": sum(a[t]["held"] for t in both_full),
            "both_filled_long": sum(b[t]["held200"] for t in both_full),
        }
    summary["same_pause"] = matched_pause
    for style, qty in [("early", 1), ("buy_one", 0)]:
        vals = [r for r in raw[40, style, qty] if r["cover"] or style == "buy_one"]
        summary[style + "_noise"] = {
            "branches": len(vals),
            "held": sum(r["held"] for r in vals),
            "repeat": sum(sum(r["held"] for r in g) >= 4 for g in grouped(vals, "at").values()),
        }
    for window, cap in [(40, 800), (40, 1600), (80, 800), (80, 1600), (80, 2200), (80, 3000)]:
        group = table[window, "even", cap]
        trials = raw[window, "even", cap]
        full = [r for r in trials if r["cover"]]
        # Restrict the long-term question to originally persistent moves.
        # No repurchase is evaluated on exactly the same lag-zero opening.
        dual = grouped([r for r in trials if not r["lag"]], "at", "cover")
        still = [t for t, b in base.items() if b["back_above"]]
        broken = [t for t in still if dual[t, False][0]["held"]]
        no_cover = [dual[t, False][0] for t in broken]
        cover = [dual[t, True][0] for t in broken]
        row = {
            "original_persistent": len(still),
            "interrupted": len(broken),
            "back_without_cover": sum(r["back_above"] for r in no_cover),
            "back_with_cover": sum(r.get("recovered_continuous", r["back_above"]) for r in cover),
            "held_without_cover": sum(r["held320"] for r in no_cover),
            "held_with_cover": sum(r.get("held_continuous", r["held320"]) for r in cover),
            "erased_despite_divergence": sum(r["kind"] == 4 and not r["held"] for r in full),
            "held_despite_resolution": sum(r["kind"] not in (None, 4) and r["held"] for r in full),
            "no_counterparty_shares": sum(r["sold"] == 0 for r in full),
            "extra_fund_buys": median_of(r["funds160"] - base[r["at"]]["funds160"] for r in full),
        }
        for kind in ("flat", "rising", "frozen", "live", "strong"):

            def include(c, kind=kind):
                if kind == "strong":
                    b = base[c["at"]]
                    return min(b["end"], b["late"]) >= b["high"] + c["unit"]
                if kind in ("flat", "rising"):
                    return kind == c["shape"]
                return (kind == "frozen") == (c["frozen"] != 4)

            subset = [v for v in group if include(by_time[v["at"]])]
            row[kind] = {
                "n": len(subset),
                "repeat": sum(v["diverse"] for v in subset),
                "stopped": sum(v["stopped"] >= 4 for v in subset),
                "no_cross": sum(v["no_cross"] >= 4 for v in subset),
            }
        summary[f"even{window}_{cap}"] = row
    return summary


def controls(data, at):
    return next(r for r in data if r["style"] == "control" and r["at"] == at)


def historic_rows(rows):
    # All official high-water marks and the fixed-deadline interventions
    # refer to the same open ticks, including two session boundaries.
    result = []
    for r in rows:
        if r["lag"] or r["style"] not in ("control", "even", "early"):
            continue
        if r["style"] == "control" and result:
            continue
        if r["style"] == "early" and r["cap"] < 800:
            continue
        if r["style"] == "even" and r["cap"] < 400:
            continue
        result.append(
            {
                "window": r["window"],
                "style": r["style"],
                "cap": r["cap"],
                "repurchase": int(r["cover"]),
                "sold": r["sold"],
                "sold_value": r["marked"],
                "sell_receipts": r["sell_yuan"],
                "low160": r["low160"] / 100,
                "price160": r["end"] / 100,
                "net_funds": r["funds160"],
                "direct": r["direct"],
                "bought240": r["bought"],
                "mean320_fixed_exit": r["after"] / 100,
                "max_to_1600_fixed_exit": r["peak"] / 100,
                "fully_replaced": r["finish"] if r["cover"] else None,
                "cost_yuan": r["cost"],
            }
        )
    return result


def paired(rows, base):
    """Compare the same liquidation with vs without an actual purchase."""
    closed = {
        (r["window"], r["at"], r["style"], r["cap"]): r for r in rows if r["cover"] and not r["lag"]
    }
    counts = Counter()
    effects = []
    for r in rows:
        if r["cover"] or not r["cap"] or r["style"] != "even":
            continue
        t = r["at"]
        if not base[t]["back_above"] or not r["held"]:
            continue
        c = closed[r["window"], t, r["style"], r["cap"]]
        require(c["distinct"] == r["distinct"], "different opening trades")
        counts["breaks"] += 1
        counts["still_above_no_cover"] += int(r["back_above"])
        counts["still_above_after_cover"] += int(c["back_above"])
        effects.append(c["after"] - r["after"])
    return dict(counts, median_difference=median_of(effects))


def center_retests(rows, base, archive):
    """Use only prior three-stroke centers untouched in the sealed window."""
    zones = {}
    with archive.open(encoding="utf-8-sig") as f:
        for item in csv.DictReader(f):
            at = int(item["observed"])
            if at not in base or item["stock"] != f"S{base[at]['stock'] + 1}" or item["touch"]:
                continue
            hi = int(item["hi"])
            require(
                base[at]["high"] == int(item["new"]) and base[at]["low160"] > hi,
                "wrong archived center or baseline already touched",
            )
            zones[at] = hi
    require(len(zones) == 21, "unexpected number of untouched centers")
    source = [r for r in rows if r["cover"] and r["window"] == 80 and r["style"] == "even"]
    result = []
    for (q,), items in sorted(grouped(source, "cap").items()):
        group = grouped([r for r in items if r["at"] in zones], "at")
        require(len(group) == len(zones) and all(len(v) == 5 for v in group.values()), "center coverage")
        result.append(
            {
                "cap": q,
                "original_untouched": len(zones),
                "touched_or_crossed": sum(
                    sum(r["low160"] <= zones[t] for r in v) >= 4 for (t,), v in group.items()
                ),
                "late_at_or_below": sum(
                    sum(max(r["end"], r["late"]) <= zones[t] for r in v) >= 4
                    for (t,), v in group.items()
                ),
                "held_under_high": sum(sum(r["held"] for r in v) >= 4 for v in group.values()),
                "all_starts": len(items),
                "resolved_but_held": sum(r["kind"] not in (None, 4) and r["held"] for r in items),
                "kind4_but_not_held": sum(r["kind"] == 4 and not r["held"] for r in items),
                "missing_recheck": sum(r["kind"] is None for r in items),
            }
        )
    return result


def cash_limits(cases, cells):
    """At each historical price select the largest tested cap within budget.

    The selection uses only the confirmation price. Do not interpolate a
    response or look at the number of wins when rounding down.
    """
    lookup = grouped(cells, "at", "window", "style")
    result = []
    for style in ("even", "early"):
        for amount in (10000, 20000, 25000, 30000, 40000, 50000, 60000, 90000):
            subset = []
            for case in cases:
                fits = [
                    a for a in lookup[case["at"], 80, style] if a["cap"] * case["price"] <= amount * 100
                ]
                require(bool(fits), "all tested inventories exceed the cash limit")
                subset.append(max(fits, key=lambda x: x["cap"]))
            result.append(
                {
                    "style": style,
                    "limit_yuan": amount,
                    "cases": len(subset),
                    "repeat": sum(c["diverse"] for c in subset),
                    "below_confirmation": sum(c["stopped"] >= 4 for c in subset),
                    "never_above": sum(c["no_cross"] >= 4 for c in subset),
                    "median_sold": median_of(c["sold"] for c in subset),
                    "median_value_yuan": median_of(c["value"] for c in subset),
                    "median_cost_yuan": median_of(c["cost"] for c in subset),
                }
            )
    return result


def score_guard(directory, raw, cases, groups):
    """One preselected price floor. Compare the *same* caps and starts."""
    recheck = Recheck(raw, cases)
    rows = [r for name in groups for r in verify_arms(directory, name, raw, recheck)]
    require(all(r["cost"] is not None for r in rows if r["cover"]), "unsettled guard")
    base = {c["at"]: controls(rows, c["at"]) for c in cases}
    cells = clusters(rows)
    summary = grids(rows, cells, base)
    with (directory.parent / "clusters.csv").open(encoding="utf-8") as f:
        index = {
            (int(c["at"]), int(c["cap"])): c
            for c in csv.DictReader(f)
            if c["window"] == "80" and c["style"] == "even"
        }
    export = []
    for cell in cells:
        c = index[cell["at"], cell["cap"]]
        row = {"stock": f"S{cell['stock'] + 1}", "at": cell["at"], "cap": cell["cap"]}
        for k in ("hits", "stopped", "no_cross", "diverse", "sold", "value", "cost"):
            row["even_" + k] = c[k]
            row["guarded_" + k] = cell[k]
        export.append(row)
    # Also compare all starts (including every loss), without conditioning
    # the cost comparison on whether either strategy worked.
    with (directory.parent / "ledger.csv").open(encoding="utf-8") as f:
        baseline = {
            (int(r["at"]), int(r["cap"]), int(r["lag"])): r
            for r in csv.DictReader(f)
            if r["window"] == "80" and r["style"] == "even" and r["cover"] == "True"
        }
    with (directory.parent / "ledger.csv").open(encoding="utf-8") as f:
        no_exit = {
            (int(r["at"]), int(r["cap"])): r
            for r in csv.DictReader(f)
            if r["window"] == "80" and r["style"] == "even" and r["cover"] == "False"
        }
    for stat in summary:
        # After +160, compare the very same interruptions in the absence
        # of any repurchase. Restrict to originally persistent rallies.
        same = [
            r
            for r in rows
            if r["cap"] == stat["cap"]
            and not r["cover"]
            and r["held"]
            and base[r["at"]]["back_above"]
            and no_exit[r["at"], r["cap"]]["held"] == "True"
        ]
        stat.update(
            held_both_initial=len(same),
            even_recovered_no_cover=sum(
                no_exit[r["at"], r["cap"]]["back_above"] == "True" for r in same
            ),
            guarded_recovered_no_cover=sum(r["back_above"] for r in same),
        )
        actual = [r for r in rows if r["cover"] and r["cap"] == stat["cap"]]
        old = [baseline[r["at"], r["cap"], r["lag"]] for r in actual]
        require(len(actual) == 5 * len(cases), "paired starts")
        for key in ("sold", "marked", "cost"):
            stat["total_even_" + key] = round(sum(float(r[key]) for r in old), 2)
            stat["total_guarded_" + key] = round(sum(r[key] for r in actual), 2)
        stat["lost_starts"] = sum(a["held"] == "True" and not b["held"] for a, b in zip(old, actual))
        stat["gained_starts"] = sum(a["held"] == "False" and b["held"] for a, b in zip(old, actual))
        x = [r for r in export if r["cap"] == stat["cap"]]
        # Count the lost cases as well as the savings on common successes.
        common = [r for r in x if r["even_diverse"] == "True" and r["guarded_diverse"]]
        stat.update(
            both=len(common),
            lost=sum(r["even_diverse"] == "True" and not r["guarded_diverse"] for r in x),
            gained=sum(r["even_diverse"] != "True" and r["guarded_diverse"] for r in x),
        )
        for key in ("sold", "value", "cost"):
            before = [float(r["even_" + key]) for r in common]
            after = [r["guarded_" + key] for r in common]
            stat["common_even_" + key] = round(sum(before), 2)
            stat["common_guarded_" + key] = round(sum(after), 2)
            stat["median_saving_" + key] = median_of(a - b for a, b in zip(before, after))
        stat["common_sold_less"] = sum(float(r["even_sold"]) > r["guarded_sold"] for r in common)
        stat["common_paid_less"] = sum(float(r["even_cost"]) > r["guarded_cost"] for r in common)
    save_csv(directory.parent / "guard.csv", summary)
    save_csv(directory.parent / "guard-cases.csv", export)


def score_pair(directory, raw, cases, targets):
    recheck = Recheck(raw, cases)
    export = []
    for name, t in sorted(targets.items()):
        rows = list(verify_arms(directory, name, raw, recheck))
        require(all(r["at"] == t for r in rows), "holdout episode changed")
        require(all(r["cost"] is not None for r in rows if r["cover"]), "unsettled pair")
        for cell in clusters(rows):
            cell["stock"] = f"S{cell['stock'] + 1}"
            export.append(cell)
    save_csv(directory.parent / "pair.csv", export)


def score(folder, groups, batches):
    raw = read_tape(ROOT / "official")
    meta = read(folder / "cases.json")
    cases = meta["cases"]
    recheck = Recheck(raw, cases)
    data = {}
    for name in groups:
        data[name] = list(verify_arms(folder, name, raw, recheck))
    count, completions = 0, 0
    for name, sources in batches:
        chosen = [r for g in sources for r in data[g]]
        count += len(chosen)
        if any(r["incomplete"] for r in chosen):
            retries = list(verify_arms(folder, name, raw, recheck))
            completions += sum(r["cover"] for r in retries)
            add_completion(chosen, retries)

    all_rows = [r for g in groups for r in data[g]]
    special = meta["historic"]["at"]
    history = [r for r in all_rows if r["at"] == special]
    rows = [r for r in all_rows if r["at"] != special]
    base = {c["at"]: controls(rows, c["at"]) for c in cases}
    for c in cases:
        row = base[c["at"]]
        require(min(row["end"], row["late"]) > c["high"], "unsustained control")
    result = clusters(rows)
    grid = grids(rows, result, base)
    per_case = cases_summary(cases, result, base)
    require(len(result) == len(grid) * len(cases), "missing case-dose cells")
    require(all(r["cost"] is not None for r in all_rows if r["cover"]), "open positions")
    brief = {
        "screening": meta["counts"],
        "branches": count,
        "completions": completions,
        "zero_controls": sum(r["style"] == "control" for r in all_rows),
        "last_completion": max(r["finish"] for r in all_rows),
        "same_arms": sum(r["cover"] for r in rows),
        "paired_even": paired(rows, base),
        "total_arms": len(result),
        "comparisons": compare(rows, result, base, cases),
    }
    (folder / "summary.json").write_text(json.dumps(brief, indent=2), encoding="utf-8")
    save_csv(folder / "grid.csv", grid)
    save_csv(folder / "thresholds.csv", per_case)
    save_csv(folder / "budgets.csv", cash_limits(cases, result))
    archive = Path(__file__).resolve().parents[1] / "docs/dividend-lab/reentry/tops.csv"
    save_csv(folder / "centers.csv", center_retests(rows, base, archive))
    save_csv(folder / "historic.csv", historic_rows(history))
    save_csv(folder / "clusters.csv", result)
    # Quantities for the +240 deadline and cash after actual full settlement
    # are separate. A held inventory deficit has no realized round-trip cost.
    ignored = {
        "distinct",
        "same_prefix",
        "after_continuous_cover",
        "held_continuous",
        "recovered_continuous",
    }
    export = []
    for r in all_rows:
        row = {k: v for k, v in r.items() if k not in ignored}
        row["end_if_continued_cover"] = r.get("after_continuous_cover", r["after"])
        row["above_if_continued_cover"] = r.get("recovered_continuous", r["back_above"])
        export.append(row)
    save_csv(folder / "ledger.csv", export)
    print(json.dumps(brief))
