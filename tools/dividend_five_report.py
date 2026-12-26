"""Offline measurements and portable chart data for five-stock experiments."""

from __future__ import annotations

import base64
import csv
import gzip
import itertools
import json
from collections import Counter, defaultdict
from statistics import mean

import numpy as np
from dividend_cycle_check import CLASSIC_ROLES, ROLES
from dividend_five_cases import casebook, liquidity
from dividend_five_check import FUND_NAMES, load_run, matched, read, require
from dividend_lab import ROOT, digest

VIEW = ROOT / "docs/dividend-lab"
STYLES = (
    "carry",
    "rotation",
    "discount",
    "shield",
    "trend",
    "fade",
    "spread",
    "maker",
    "flow",
    *CLASSIC_ROLES,
    "chart",
    "oracle",
    *FUND_NAMES,
)


def compact(x):
    return json.dumps(x, separators=(",", ":"), allow_nan=False)


def packed(x):
    return base64.b64encode(
        gzip.compress(compact(x).encode(), compresslevel=5, mtime=0)
    ).decode("ascii")


def csv_file(path, rows):
    if not rows:
        return
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def style_rows(ident, people, log):
    """Survivorship-free P&L by original mandate, including all replacements."""
    exits = Counter(e["account"] for e in log["events"] if e["kind"] == "exit")
    cohorts = defaultdict(list)
    for p in people:
        cohorts[p["group"]].append(p)
    for key in STYLES:
        group = cohorts[key]
        if not group:
            continue
        n = len(group)

        def per(key, rows=group):
            return sum(p[key] for p in rows) / (100 * len(rows))

        # Excess already removes subscriptions and withdrawals. Subtract only
        # incremental payouts and the mark on issued shares above issue cost.
        gross = sum(
            p["excess"]
            - (p["dividends"] - p["passive_dividends"])
            - p.get("outside", {}).get("issue_gain", 0)
            + p["fees"]
            - p.get("statement", {}).get("rebates", 0)
            - p["bad_debt"]
            for p in group
        ) / (100 * n)
        yield {
            **ident,
            "group": key,
            "count": n,
            "exits": sum(exits[p["id"]] for p in group),
            "ever_left": sum(p["id"] in exits for p in group),
            "marked_gain": per("marked") - per("initial"),
            "cash_gain": per("cash_change"),
            "excess": per("excess"),
            "gross_trading": gross,
            "fees": per("fees"),
            "dividends": per("dividends"),
            "extra_dividends": per("dividends") - per("passive_dividends"),
            "pair_income": per("combo_dividends"),
            "stock_income": per("stock_dividends"),
            "positive_excess": sum(p["excess"] > 0 for p in group) / n,
            "positive_gain": sum(p["marked"] > p["initial"] for p in group) / n,
            "trade_count": sum(p["trades"] for p in group) / n,
        }


def returns_agree(prices, levels, step=100):
    """Directional agreement over non-overlapping intervals, ignoring ties."""
    dx = np.diff(levels[:, ::step], axis=1)
    dy = np.diff(prices[:, ::step], axis=1)
    mask = (dx != 0) & (dy != 0)
    if not np.any(mask):
        return None
    return float(np.mean(dx[mask] * dy[mask] > 0))


def price_matrix(bars, opening, ticks):
    # A valuation series only. Never use a carried close as a trade.
    px = np.empty((5, ticks))
    for i, series in enumerate(bars):
        px[i, :] = opening[i]
        previous = opening[i]
        for j, b in enumerate(series):
            px[i, j * 5 : b["end"]] = previous
            previous = b["close"] or previous
            px[i, b["end"]] = previous
    return px


def market_row(ident, data):
    j, path, bars, people, log, levels, direction, _ = data
    count = j["roster"]["initial"]
    ordinary = [p for p in people if "policy" in p]
    eligible = [p for p in ordinary if p["eligible"]]
    pure = [p for p in ordinary if not p["eligible"]]
    m = j["stocks"]
    n = j["ticks"]
    price = price_matrix(bars, path["opening"], n)
    confirmed = 0
    ongoing = 0
    # Consecutive 100-tick blocks with the same aggregate direction.
    moves = np.diff(levels.mean(axis=0)[::100])
    for left, right in itertools.pairwise(moves):
        if left and right:
            confirmed += 1
            ongoing += int(left * right > 0)
    sets = {1: [], -1: []}
    for i, r in enumerate(path["pairs"]):
        pairs = sum(p["pairs"][i]["set_ticks"] for p in eligible)
        sets[1 if r["bonus"] > 0 else -1].append(
            pairs / (len(eligible) * max(1, n - 1))
        )
    exits = [e for e in log["events"] if e["kind"] == "exit"]
    earlier = np.array([c["tick"] for c in log["changes"]])
    weights = np.diff(earlier, append=n)
    present = np.array([c["trading"] for c in log["changes"]])
    total = lambda k: sum(a[k] for a in people)

    def avg(rows, key):
        return mean(p[key] / 100 for p in rows) if rows else None

    return {
        **ident,
        "ticks": n,
        "ordinary": count,
        "earners": len(eligible),
        "trades": j["trades"],
        "bad_debt": total("bad_debt") / 100,
        "skipped": sum(g["skipped"] for g in j["groups"].values()),
        "rejects": sum(g["rejects"] for g in j["groups"].values()),
        "liquidations": sum(g["liquidations"] for g in j["groups"].values()),
        "min_price": float(price.min()) / 100
        if not j["trades"]
        else min(b["low"] for series in bars for b in series if b["low"]) / 100,
        "max_price": float(price.max()) / 100
        if not j["trades"]
        else max(b["high"] for series in bars for b in series if b["high"]) / 100,
        "max_drawdown": float((1 - price / np.maximum.accumulate(price, axis=1)).max()),
        "end_mark": mean(v["mark"] for v in m) / 100,
        "two_sided": sum(v["two_sided"] for v in m)
        / max(1, sum(v["book_samples"] for v in m)),
        "occupied_bars": sum(v["active_bars"] for v in m) / sum(map(len, bars)),
        "late_turnover": mean(v["last_quarter_turnover"] for v in m),
        "min_moving": int((direction != 0).sum(axis=0).min()),
        "mean_moving": float((direction != 0).sum(axis=0).mean()),
        "some_positive": float(np.mean(np.any(levels > 0, axis=0))),
        "both_directions": float(
            np.mean(np.any(direction > 0, axis=0) & np.any(direction < 0, axis=0))
        ),
        "aggregate_persistent_100": ongoing / confirmed if confirmed else None,
        "price_agrees_100": returns_agree(price, levels),
        "reward_sets": mean(sets[1]) if sets[1] else None,
        "penalty_sets": mean(sets[-1]) if sets[-1] else None,
        "pair_net": avg(eligible, "combo_dividends"),
        "earner_excess": avg(eligible, "excess"),
        "public_excess": avg(pure, "excess"),
        "money_growth": total("cash_change") / total("initial_cash"),
        "active_mean": float(np.average(present, weights=weights)),
        "ever_left": len({e["account"] for e in exits}),
        "last_quarter_exits": sum(e["tick"] >= n * 3 // 4 for e in exits),
        "sold_shares": sum(e["sold"] for e in exits),
        "vacancy_decisions": j["activity"]["ordinary"]["vacant_decisions"],
        **{k: v for k, v in j["roster"].items() if k != "initial"},
    }


def post_trade(ident, bars, role_order=None):
    """Directional VWAP moves after each active strategy's fills."""
    if role_order:
        require(role_order in (ROLES, ROLES + CLASSIC_ROLES), "unknown role order")
        names = role_order
        field = "net_roles"
    else:
        # Older experiments only stored the original eight desk families.
        names = [*ROLES[:6], "spread+maker", "flow"]
        field = "net_slots"
    paths = []
    for series in bars:
        price = np.array(
            [
                b["turnover_cents"] / b["volume"] if b["volume"] else np.nan
                for b in series
            ]
        )
        net = np.array([b[field] for b in series])
        require(net.shape == (len(series), len(names)), "strategy flow width")
        paths.append((price, net))
    for horizon in (5, 20, 50, 100, 200, 300, 500):
        step = horizon // 5
        gains = np.zeros(len(names))
        weights = np.zeros(len(names))
        for px, net in paths:
            delta = px[step:] - px[:-step]
            valid = np.isfinite(delta)
            qty = net[:-step][valid]
            weights += np.abs(qty).sum(axis=0)
            gains += delta[valid] @ qty
        for i, key in enumerate(names):
            if weights[i]:
                yield {
                    **ident,
                    "group": key,
                    "horizon": horizon,
                    "weight": int(weights[i]),
                    "move_cents": float(gains[i] / weights[i]),
                }


def panel(data):
    j, path, bars, _, log, _, _, balances = data
    series = [
        [
            [
                r["open"],
                r["close"],
                r["low"],
                r["high"],
                r["volume"],
                r["turnover_cents"],
                r["trades"],
                r["mean_center"],
                round(r["mean_sample"], 4),
                sum(r["net_slots"][:4]),
                r["net_slots"][4],
                r["net_slots"][6],
            ]
            for r in rows
        ]
        for rows in bars
    ]
    changes = log["changes"]
    activity = []
    n = len(bars[0])
    out = [0] * n
    back = [0] * n
    for e in log["events"]:
        if e["kind"] == "exit":
            out[e["tick"] // 5] += 1
        if e["kind"] == "entry":
            back[e["tick"] // 5] += 1
    ix = 0
    for k, row in enumerate(bars[0]):
        low = changes[ix]["trading"]
        when = k * 5
        if ix + 1 < len(changes) and changes[ix + 1]["tick"] == when:
            low = changes[ix + 1]["trading"]
        while ix + 1 < len(changes) and changes[ix + 1]["tick"] <= row["end"]:
            ix += 1
            if changes[ix]["trading"] < low:
                low, when = changes[ix]["trading"], changes[ix]["tick"]
        c = changes[ix]
        activity.append(
            [
                c["trading"],
                c["unwinding"],
                c["vacant"],
                out[k],
                back[k],
                low,
                when - k * 5,
            ]
        )
    # Optional post-step samples. Never backfill an early bar with a
    # later observation, or confuse a holding snapshot with paid set-ticks.
    holdings = []
    if balances and len(path["pairs"]) == 2:
        for t, snapshot in itertools.groupby(balances, key=lambda b: b["tick"]):
            batch = list(snapshot)
            holdings.append(
                [
                    t,
                    *(
                        sum(r["sets"][i] for r in batch) / j["earners"]
                        for i in range(2)
                    ),
                ]
            )
    return packed(
        {
            "series": series,
            "people": activity,
            "holdings": holdings,
            "marks": [m["mark"] for m in j["stocks"]],
        }
    )


def proof(folder, j, commands):
    files = [
        "input.toml",
        "bars.json",
        "accounts.jsonl",
        "roster.json",
        "activity.json",
        "regimes.json",
    ]
    if "balances_every" in j:
        files.append("balances.json")
    if j.get("unwind_audit"):
        files.append("unwind.json")
    require(
        j["args"][:-2] == commands and j["args"][-2] == "--out",
        f"mismatched run in {folder}",
    )
    return {file: digest(folder / file) for file in files}


def replay_data(folder, bundle, cases):
    require(list(cases) == bundle["keys"], "handoffs refer to different markets")
    payload = "window.fivePack=" + compact(bundle) + ";"
    records = "window.fiveCases=" + compact(cases) + ";"
    (folder / "data.js").write_text(payload, encoding="utf8")
    (folder / "cases.js").write_text(records, encoding="utf8")
    return payload, records


def portable(destination, payload, records):
    """Single offline file with the repository's local chart library."""
    html = (VIEW / "five.html").read_text(encoding="utf8")
    for src, js in [
        (
            "../../tools/debugger/vendor/echarts-5.6.0.min.js",
            (ROOT / "tools/debugger/vendor/echarts-5.6.0.min.js").read_text(
                encoding="utf8"
            ),
        ),
        ("five/data.js", payload),
        ("five/cases.js", records),
        ("five.js", (VIEW / "five.js").read_text(encoding="utf8")),
    ]:
        tag = f'<script src="{src}"></script>'
        require(tag in html, f"missing {src}")
        html = html.replace(
            tag, "<script>" + js.replace("</script>", r"<\/script>") + "</script>"
        )
    html = html.replace(
        '<link rel="stylesheet" href="five.css" />',
        "<style>" + (VIEW / "five.css").read_text(encoding="utf8") + "</style>",
    )
    (destination / "five.html").write_text(html, encoding="utf8")


def summarize(folder, *, verify=False):
    manifest = read(folder / "manifest.json")
    markets = []
    strategies = []
    moves = []
    cash = []
    changed = []
    executions = []
    hashes = {}
    controls = defaultdict(dict)
    bundle = {"markets": {}, "keys": []}
    cases = {}
    for name, cmd in manifest["commands"].items():
        arm, seed = name.rsplit("-", 1)
        data = load_run(folder / name, verify=verify)
        j, path, bars, people, log, _levels, _direction, balances = data
        if verify:
            matched(controls[seed], arm, people, bars)
        require(j["seed"] == int(seed), f"wrong seed in {name}")
        hashes[name] = proof(folder / name, j, cmd)
        require(
            hashes[name]["input.toml"] == manifest["scenario_sha256"],
            "scenario changed",
        )
        if arm != "flat":
            signature = compact(path["segments"])
            require(
                controls[seed].setdefault("path", signature) == signature,
                "unpaired center path",
            )
        if arm != "none":
            require(
                controls[seed].setdefault("pairs", path["pairs"]) == path["pairs"],
                "unpaired contract terms",
            )
        ident = {"seed": int(seed), "arm": arm}
        row = market_row(ident, data)
        markets.append(row)
        executions.append(liquidity(ident, j, people, log))
        cohorts = list(style_rows(ident, people, log))
        strategies.extend(cohorts)
        moves.extend(post_trade(ident, bars, j.get("population", {}).get("role_order")))
        if balances:
            for snapshot in balances:
                cash.append(
                    {
                        **ident,
                        **{
                            k: v
                            for k, v in snapshot.items()
                            if k not in ("shares", "sets")
                        },
                        **{f"s{i + 1}": v for i, v in enumerate(snapshot["shares"])},
                        **{
                            f"pair{i + 1}": snapshot["sets"][i]
                            if i < len(snapshot["sets"])
                            else None
                            for i in range(2)
                        },
                    }
                )
        for c in log["changes"]:
            changed.append({**ident, **c})
        bundle["keys"].append(name)
        cases[name] = casebook(log, path)
        bundle["markets"][name] = {
            "row": {**row, "seed": seed},
            "groups": cohorts,
            "tape": panel(data),
        }
        print(
            name,
            "checked" if verify else "read",
            j["trades"],
            "trades",
            row["exits"],
            "departures",
            flush=True,
        )
    csv_file(folder / "markets.csv", markets)
    csv_file(folder / "execution.csv", executions)
    csv_file(folder / "strategies.csv", strategies)
    csv_file(folder / "moves.csv", moves)
    csv_file(folder / "roster.csv", changed)
    csv_file(folder / "balances.csv", cash)
    (folder / "checksums.json").write_text(
        json.dumps(hashes, indent=2), encoding="utf8"
    )
    portable(folder, *replay_data(folder, bundle, cases))
    (folder / "report.json").write_text(
        json.dumps(
            {
                "verified": verify,
                "sha256": {
                    name: digest(folder / name)
                    for name in (
                        "manifest.json",
                        "checksums.json",
                        "markets.csv",
                        "execution.csv",
                        "strategies.csv",
                        "data.js",
                        "cases.js",
                        "moves.csv",
                        "balances.csv",
                        "roster.csv",
                    )
                    if (folder / name).is_file()
                },
            },
            indent=2,
        ),
        encoding="utf8",
    )
    print("Report", folder / "five.html")
