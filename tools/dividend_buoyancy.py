"""Measure dividend cash, executable impact and recovery in the five-stock world.

No private data are passed to a trading strategy. Each pulse is compared to
the same opening with all three fund accounts holding their initial baskets.
Currency in the JSON output is cents. Ratios are fractions, not percentages.
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

if __package__:
    from .dividend_funds import verify_opening
else:
    from dividend_funds import verify_opening


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_bytes())


def cash_flow(folder):
    summary = read(folder / "summary.json")
    prices = read(folder / "regimes.json")["opening"]
    stocks = summary["stocks"]
    require(len(prices) == len(stocks) == 5, "need the five-stock world")
    totals = [0] * 5
    initial = closing = combo = fees = 0
    with (folder / "accounts.jsonl").open(encoding="utf8") as src:
        for a in map(json.loads, src):
            by_stock = a["dividends_by_stock"]
            require(
                len(by_stock) == 5 and sum(by_stock) == a["stock_dividends"],
                "per-stock dividend mismatch",
            )
            require(
                a["stock_dividends"] + a["combo_dividends"] == a["dividends"],
                "combination dividend mismatch",
            )
            totals = [x + y for x, y in zip(totals, by_stock)]
            initial += a["initial_cash"]
            closing += a["cash"]
            fees += a["fees"]
            combo += a["combo_dividends"]
    outside = summary["outside"]["net_cash"]
    require(
        closing - initial == outside + sum(totals) + combo - fees,
        "unexplained cash change, need standard five-world settlement",
    )
    lines = {}
    opening_cap = issued_at_open = 0
    for stock, price, paid in zip(stocks, prices, totals):
        cap = stock["initial_shares"] * price
        opening_cap += cap
        issued_at_open += stock["issued"] * price
        lines[stock["stock"]] = {
            "opening_cap": cap,
            "dividends": paid,
            "cash_to_cap": paid / cap,
            "new_shares": stock["issued"],
        }
    return {
        "seed": summary["seed"],
        "ticks": summary["ticks"],
        "stocks": lines,
        "initial_cash": initial,
        "dividends": sum(totals),
        "combo": combo,
        "fees": fees,
        "external_net": outside,
        "cash_growth": closing - initial,
        # Express issuance in opening prices to avoid feeding market gains
        # back into this measure of available cash per unit of stock.
        "issuance_at_open": issued_at_open,
        "cash_per_basket_change": (closing / initial)
        * opening_cap
        / (opening_cap + issued_at_open)
        - 1,
        "closing_cash": closing,
    }


def marks(bars, opening):
    """Rebuild the market's 20-tick integer VWAP at 5-tick bar ends."""
    last = opening
    volume = turnover = 0
    result = {}
    for i, row in enumerate(bars):
        require(row["end"] == (i + 1) * 5 - 1, "incomplete 5-tick bars")
        volume += row["volume"]
        turnover += row["turnover_cents"]
        if row["close"] is not None:
            last = row["close"]
        if i >= 4:
            expired = bars[i - 4]
            volume -= expired["volume"]
            turnover -= expired["turnover_cents"]
        result[row["end"]] = turnover // volume if volume else last
    return result


def effect(control, stressed, end, horizons):
    """Price gap vs holding at the last fill bar and the subsequent recovery.

    A zero or positive initial gap has no measurable fall to recover from.
    Values below zero (further fall) and above one (overshoot) stay visible.
    """

    def gap(tick):
        return (stressed[tick] - control[tick]) / control[tick]

    impact = gap(end)
    path = {}
    for h in horizons:
        require(end + h in control and end + h in stressed, "short recovery window")
        residual = gap(end + h)
        path[str(h)] = {
            "gap": residual,
            "recovered": 1 - residual / impact if impact < 0 else None,
        }
    return {"impact": impact, "after": path}


def tape(folder):
    raw = read(folder / "bars.json")
    require(
        raw["width"] == 5 and len(raw["bars"]) == 5, "need five stocks and 5-tick bars"
    )
    return raw["bars"]


def control_run(folder):
    s = read(folder / "summary.json")
    require(
        s.get("fund_probe") == "hold" and s["threads"] == 1 and s["audits"] > 0,
        "the control must be a single-worker audited hold probe",
    )
    require(
        len(s["funds"]["accounts"]) == 3
        and all(a["trades"] == 0 and a["excess"] == 0 for a in s["funds"]["accounts"]),
        "a holding fund traded or earned excess",
    )
    return s, tape(folder), read(folder / "regimes.json")["opening"]


def filled(bar):
    return bar.get("net_funds", [0, 0, 0])


def pulse_run(control, reference, folder):
    hold, baseline, prices = reference
    verify_opening(control, folder)
    summary = read(folder / "summary.json")
    spec = summary.get("fund_probe")
    require(
        isinstance(spec, dict) and "pulse" in spec and summary["audits"] > 0,
        "expected an audited pulse",
    )
    p = spec["pulse"]
    stock, direction = p["stock"], p["order"]
    require(
        summary["calendar_ticks"] == hold["calendar_ticks"] > summary["ticks"],
        "calendar mismatch",
    )
    require(
        p["first"] >= 20 and p["first"] % 5 == 0 and p["last"] % 5 == 4,
        "use whole 5-tick bars after the first mark window",
    )
    period = summary["settings"]["five"]["earnings_cycles"]["period"]
    bars = tape(folder)
    before = p["first"] // 5
    for i, rows in enumerate(bars):
        require(
            rows[:before] == baseline[i][:before],
            f"market differed before the intervention on S{i + 1}",
        )
        if i != stock:
            require(not any(any(filled(b)) for b in rows), "wrong stock traded")

    symbol = summary["stocks"][stock]["stock"]
    buy = direction == "buy"
    sign = 1 if buy else -1
    prints = [b for b in bars[stock] if any(filled(b))]
    require(
        all(
            p["first"] <= b["end"] <= p["last"]
            and all(sign * q >= 0 for q in filled(b))
            for b in prints
        ),
        "fund traded outside the planned window or in the wrong direction",
    )
    cash = qty = fees = 0
    receipts = read(folder / "fund_days.json")
    for j, key in enumerate(summary["funds"]["flow_order"]):
        rows = [day[stock] for day in receipts[key]]
        gross = sum(row["bought" if buy else "sold"] for row in rows)
        total = sum(row["buy_qty" if buy else "sell_qty"] for row in rows)
        require(
            not any(row["sell_qty" if buy else "buy_qty"] for row in rows),
            "unexpected opposite-side trade",
        )
        require(
            total == sign * sum(filled(b)[j] for b in prints),
            "fund receipts differ from the public audit tape",
        )
        require(
            direction == "drop" or gross <= p["amount"], "fund exceeded pulse budget"
        )
        cash += gross
        qty += total
        fees += sum(row["fees"] for row in rows)

    info = dict(p, symbol=symbol, shares=qty, gross=cash, fees=fees)
    if direction != "drop":
        info["budget_filled"] = cash / (len(receipts) * p["amount"])
    if not prints:
        return dict(info, end=None, impact=None, after={})
    control_price = marks(baseline[stock], prices[stock])
    price = marks(bars[stock], prices[stock])
    anchor = price[p["first"] - 1]
    end = prints[-1]["end"]
    during = [price[t] for t in range(p["first"] + 4, p["last"] + 1, 5)]
    info.update(
        end=end,
        anchor=anchor,
        stop_price=price[end],
        stop_control=control_price[end],
        low_change=min(during) / anchor - 1,
        high_change=max(during) / anchor - 1,
    )
    info.update(effect(control_price, price, end, [50, 200, period]))
    return info


def compare(control, pulses):
    reference = control_run(control)
    samples = [pulse_run(control, reference, p) for p in pulses]
    groups = {}
    for x in samples:
        k = (x["symbol"], x["first"], x["last"])
        group = groups.setdefault(k, {})
        require(x["order"] not in group, f"duplicate pulse for {k}")
        group[x["order"]] = x
    result = []
    for (symbol, first, last), row in sorted(groups.items()):
        line = {"stock": symbol, "first": first, "last": last, **row}
        if "buy" in row and "sell" in row:
            buy, sell = row["buy"], row["sell"]
            require(buy["amount"] == sell["amount"], "asymmetric pulse budgets")
            # Only contrast impacts when both pulses actually used the same cash.
            comparable = min(buy["budget_filled"], sell["budget_filled"]) >= 0.99
            line["buy_plus_sell"] = (
                (buy["impact"] + sell["impact"]) if comparable else None
            )
        result.append(line)
    return result


def experiment(out, first, seed, executable):
    """Run the published 800-account test on the full 500-session calendar."""
    ticks = (first // 1200 + 2) * 1200
    require(
        first >= 20
        and first % 5 == 0
        and 20 <= first % 1200 <= 600
        and ticks <= 594000,
        "start on a 5-tick boundary, 20..600 ticks into a session, before the unwind",
    )
    binary = executable.resolve(strict=True)
    common = [
        str(binary),
        "--five-world",
        "--learners",
        "800",
        "--ticks",
        str(ticks),
        "--threads",
        "1",
        "--seed",
        str(seed),
        "--audit",
        "--fund-size",
        "30",
        "--fund-rotation",
        "0",
        "--calendar-ticks",
        "600000",
        "--growth-ticks",
        "600000",
        "--fund-probe",
    ]
    plans = {"hold": "hold"}
    for i in range(1, 6):
        for order, amount in [("buy", 600000), ("sell", 600000), ("drop", 500)]:
            plans[f"S{i}-{order}"] = f"{order}:S{i}:{first}:{first + 159}:{amount}"
    out.mkdir(parents=True)
    paths = []
    with (out / "audit.log").open("wb") as log:
        for name, plan in plans.items():
            path = out / name
            subprocess.run([*common, plan, "--out", str(path)], check=True, stdout=log)
            paths.append(path)
        check = Path(__file__).resolve().with_name("dividend_five_check.py")
        subprocess.run(
            [sys.executable, "-B", str(check), *map(str, paths)], check=True, stdout=log
        )
    return compare(paths[0], paths[1:])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "runs", type=Path, nargs="+", help="standard runs or pulse folders"
    )
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "--hold", type=Path, help="matching hold prefix for the pulse folders"
    )
    source.add_argument(
        "--sample-at",
        type=int,
        metavar="TICK",
        help="run one hold and 15 audited pulses in a new directory (requires --seed and --bin)",
    )
    parser.add_argument("--bin", type=Path, help="dividend-lab executable")
    parser.add_argument("--seed", type=int)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.sample_at is not None:
        if len(args.runs) != 1 or args.seed is None or not args.bin:
            parser.error("--sample-at needs one new output folder, --bin and --seed")
        result = experiment(args.runs[0], args.sample_at, args.seed, args.bin)
    elif args.seed is not None or args.bin:
        parser.error("--seed and --bin only apply to --sample-at")
    elif args.hold:
        result = compare(args.hold, args.runs)
    else:
        result = [dict(run=str(path), **cash_flow(path)) for path in args.runs]
    value = json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False)
    if args.out:
        args.out.write_text(value + "\n", encoding="utf8")
    else:
        print(value)


if __name__ == "__main__":
    main()
