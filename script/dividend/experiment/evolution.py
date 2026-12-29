"""Fixed-roster runs, post-settlement checks and matched public-seat controls."""

import argparse
import json
import platform
import subprocess
import time
from collections import Counter, defaultdict
from pathlib import Path
from statistics import fmean, pstdev

import pyarrow.compute as pc
import pyarrow.parquet as pq

from script.dividend.audit.five import accounts, read, require
from script.dividend.audit.rights import verify_rights

PRIVATE = {"carry", "rotation", "discount"}
RANKING_METRIC = "mean_total_net_return"


def net_inflow(row):
    flow = row.get("statement", {})
    return (flow.get("deposited", 0) - flow.get("withdrawn", 0)
            + row.get("outside", {}).get("issue_cost", 0))


def total_net_pnl(row):
    # Marked wealth already includes trading fees and all signed payments.
    return row["marked"] - row["initial"] - net_inflow(row)


def trading_pnl_ex_payments(row):
    return total_net_pnl(row) - row["dividends"]


def metrics(rows, marks):
    def total(key):
        return sum(r[key] for r in rows)

    returns = [total_net_pnl(r) / r["initial"] for r in rows]
    flow = sum(map(net_inflow, rows))
    return {
        "accounts": len(rows),
        "traded": sum(r["trades"] > 0 for r in rows),
        "trade_sides": total("trades"),
        "side_notional": total("notional"),
        RANKING_METRIC: fmean(returns),
        "std_across_accounts": pstdev(returns),
        "worst_total_net_return": min(returns),
        "loss_fraction": sum(x < 0 for x in returns) / len(rows),
        "mean_excess_vs_hold": fmean(r["excess"] / r["initial"] for r in rows),
        "mean_trading_return_ex_payments": fmean(
            trading_pnl_ex_payments(r) / r["initial"] for r in rows
        ),
        "marked_change": total("marked") - total("initial"),
        "total_net_pnl": sum(map(total_net_pnl, rows)),
        "trading_pnl_ex_payments": sum(map(trading_pnl_ex_payments, rows)),
        "cash_change": total("cash_change"),
        "net_trading_cash": total("cash_change") - total("dividends") - flow,
        "fees": total("fees"),
        "payments": total("dividends"),
        "pair_payments": total("combo_dividends"),
        "net_inflow": flow,
        "inventory_change": [sum(x) for x in zip(*(r["inventory_change"] for r in rows))],
        "residual_abs_shares": total("residual_abs_shares"),
        "residual_gross_value": sum(
            abs(q) * p for r in rows for q, p in zip(r["inventory_change"], marks)
        ),
        "off_opening_inventory": sum(r["residual_abs_shares"] > 0 for r in rows),
    }


def add_comparisons(totals, market):
    for name, group in totals.items():
        if name not in ("hold", "dividend"):
            group["versus_market"] = group[RANKING_METRIC] - market[RANKING_METRIC]
            group["versus_groups"] = {
                k: group[RANKING_METRIC] - v[RANKING_METRIC]
                for k, v in totals.items() if k not in (name, "hold")
            }


def ratio(q, n):
    return q / n if n else None


def activity(path):
    # Ignore scheduled closures. Include both leading and trailing silence.
    opened = active = gap = longest = 0
    for i, close in enumerate(path):
        if i % 240 >= 216:
            continue
        opened += 1
        active += close is not None
        gap = gap + 1 if close is None else 0
        longest = max(longest, gap)
    return {"active_open_bars": active, "open_bars": opened, "max_empty_open_bars": longest}


def participation(v, vol):
    return {
        **v,
        "involved_share": ratio(v["involved"], vol),
        "side_share": ratio(v["sides"], 2 * vol),
        "taker_share": ratio(v["taker"], vol),
    }


def impact(stock, tape, path, groups):
    vol = tape["volume"]
    entries = tape["groups"]
    require(sum(v["taker"] for v in entries.values()) == vol
            and sum(v["sides"] for v in entries.values()) == 2 * vol, "volume ledger")
    out = {k: stock[k] for k in ("stock", "trades", "mark", "book_samples", "two_sided",
                                 "mean_spread_cents", "mean_thinner_depth", "max_drawdown")}
    out.update(activity(path))
    out["volume"] = vol
    out["groups"] = {}
    i = int(stock["stock"][1:]) - 1
    for name, rows in groups.items():
        v = entries[name]
        out["groups"][name] = {
            **participation(v, vol),
            "closing_ownership": sum(r["closing_shares"][i] for r in rows) / stock["initial_shares"],
        }
    return out


def load(folder):
    summary = read(folder / "summary.json")
    rows = [json.loads(line) for line in (folder / "accounts.jsonl").read_bytes().splitlines()]
    return summary, rows, pq.read_table(folder / "bars.parquet")


def audit_bars(folder, summary, rows, table):
    # Adapt the research schema to the existing signed-pair and trade audits.
    bars = {s["stock"]: [] for s in summary["stocks"]}
    for b in table.to_pylist():
        b["end"] = b.pop("end_tick")
        b["turnover_cents"] = int(b["turnover_cents"])
        b["net_slots"] = [b.pop(f"net_slot_{j}") for j in range(8)]
        bars[b["stock"]].append(b)
    regimes = read(folder / "regimes.json")
    require([(p["a"], p["b"], p["bonus"]) for p in regimes["pairs"]] ==
            [(0, 1, 24), (2, 3, -24)], "unexpected pair rules")
    accounts(summary, regimes, rows, list(bars.values()))
    for tape, series in zip(summary["evolution"]["stocks"], bars.values(), strict=True):
        require(tape["volume"] == sum(b["volume"] for b in series), "bar/tape volume")
    return [[b["close"] for b in series] for series in bars.values()]


def validate(folder, summary, rows, table):
    paths = audit_bars(folder, summary, rows, table)
    s = summary
    e = s["evolution"]
    n = s["accounts"]
    require(e["schema"] == 1 and len(rows) == len(e["labels"]) == n
            and sorted(e["priority"]) == list(range(n)), "invalid roster")
    require(len(paths) == len(e["stocks"]) == len(s["stocks"]) == 5
            and all(len(p) == (s["ticks"] + 4) // 5 for p in paths), "bar coverage")
    require(s["seats"] == [] and "funds" not in s and "outside" not in s
            and s["roster"]["entries"] == s["roster"]["exits"] == 0
            and s["roster"]["min_trading"] == n, "changing or extra desks")
    five = s["settings"]["five"]
    require(five["rights"] == {"pct": 60, "tenure": 12000} and not five["turnover"]
            and not five.get("capital") and s["scale"] == 10000, "wrong rules")
    require(s["activity"]["settings"]["sessions"] ==
            {"period": 1200, "closed": 120, "limited_pct": 70}, "calendar")
    if s["storage"]["audit"]:
        require(s["audited_account_ticks"] == n * s["ticks"] and s["audits"] > 0, "audit coverage")
    rights = verify_rights(folder)
    require(rights["switches"] > 0, "no rights transfers in sample")
    require(s["settings"]["public_ids"] == e["priority"][:s["trading_only"]]
            and s["earners"] + s["trading_only"] == n, "wrong public draw")
    public = set(s["settings"]["public_ids"])
    marks = [x["mark"] for x in s["stocks"]]
    groups = defaultdict(list)
    for i, r in enumerate(rows):
        name = e["labels"][i]
        require(r["id"] == i and r["initial_cash"] == 600000 and r["initial"] == 1200000
                and r["opening_shares"] == [100]*5 and not net_inflow(r), "opening or funding")
        require(r["eligible"] == (name == "dividend") == (i not in public)
                and r["policy"]["trading_only"] == (i in public)
                and r["policy"]["style"] == r["group"]
                and (r["group"] in PRIVATE if r["eligible"] else r["group"] == name), "identity")
        if name == "hold":
            require(r["trades"] == r["residual_abs_shares"] == r["excess"] == 0, "active hold")
        groups[name].append(r)
    require(s["trades"] > 0, "no actual trades")
    if not public:
        require(set(s["groups"]) == PRIVATE and all(g["active"] for g in s["groups"].values()),
                "missing private styles or no fills")
    totals = {}
    volume = sum(t["volume"] for t in e["stocks"])
    for name, sub in groups.items():
        counts = Counter()
        for t in e["stocks"]:
            counts.update(t["groups"][name])
        totals[name] = {**metrics(sub, marks), **participation(counts, volume)}
    market = metrics(rows, marks)
    add_comparisons(totals, market)
    return {
        "ranking_metric": RANKING_METRIC,
        "seed": s["seed"], "ticks": s["ticks"], "threads": s["threads"],
        "storage": s["storage"], "trades": s["trades"], "rights": rights,
        "audited_account_ticks": s["audited_account_ticks"], "audits": s["audits"],
        "activity": s["activity"]["ordinary"],
        "private_styles": Counter(r["group"] for r in groups["dividend"]),
        "market": market,
        "volume": volume, "groups": totals,
        "stocks": [impact(*items, groups) for items in zip(s["stocks"], e["stocks"], paths)],
    }


def deviations(a, b):
    # The last transaction carries forward only in this distance statistic.
    # Neither market's bars nor account marks are filled in.
    x = y = 1200
    diffs = []
    for i, (p, q) in enumerate(zip(a, b, strict=True)):
        x, y = p or x, q or y
        if i % 240 < 216:
            diffs.append(10000 * (x/y - 1))
    return {"mean_abs_bps": fmean(map(abs, diffs)), "max_abs_bps": max(map(abs, diffs)),
            "end_bps": diffs[-1]}


def compare(folder, control, candidate):
    a, rows, paths = load(folder)
    b, other, ref = load(control)
    require(a["threads"] == b["threads"] == 1, "matched paths require single worker")
    for key in ("seed", "ticks", "accounts", "settings", "population", "max_tick_skew", "scale"):
        require(a[key] == b[key], f"unmatched {key}")
    for key in ("features", "revision", "debug_assertions"):
        require(a["storage"][key] == b["storage"][key], f"unmatched build {key}")
    for file in ("input.toml", "rights.json", "regimes.json", "shifts.json"):
        require((folder / file).read_bytes() == (control / file).read_bytes(), f"unmatched {file}")
    require(a["activity"]["settings"] == b["activity"]["settings"], "different clocks")
    require(a["evolution"]["priority"] == b["evolution"]["priority"], "priority changed")
    require(candidate not in (PRIVATE | {"dividend"}) and candidate in a["evolution"]["labels"],
            "choose a public cohort")
    for r, t in zip(rows, other, strict=True):
        for key in ("id", "initial_cash", "opening_shares", "eligible", "eligible_ticks",
                    "passive_stock_dividends", "passive_combo_dividends"):
            require(r[key] == t[key], f"unmatched account {key}")
        require(t["group"] == ("hold" if r["group"] == candidate else r["group"]),
                "control must replace only the candidate by hold")
    panel = ["stock", "end_tick", "mean_center", "mean_sample",
             "positive_fraction", "positive_sample_fraction"]
    require(paths.select(panel).equals(ref.select(panel)), "unmatched private panels")
    return [deviations(paths.filter(pc.equal(paths["stock"], name))["close"].to_pylist(),
                       ref.filter(pc.equal(ref["stock"], name))["close"].to_pylist())
            for name in (s["stock"] for s in a["stocks"])]


def evaluate(folder):
    return validate(folder, *load(folder))


def launch(args, folder, cohorts):
    cmd = [str(args.exe), "--evolution", "--seed", str(args.seed), "--threads", "1",
           "--learners", str(args.learners), "--ticks", str(args.ticks), "--out", str(folder)]
    if args.audit:
        cmd.append("--audit")
    for spec in cohorts:
        cmd.extend(["--cohort", spec])
    start = time.perf_counter()
    subprocess.run(cmd, check=True)
    elapsed = time.perf_counter() - start
    report = evaluate(folder)
    require(report["market"]["accounts"] == args.learners and report["ticks"] == args.ticks
            and report["seed"] == args.seed, "requested scenario not applied")
    expected = {"dividend": args.learners}
    for spec in cohorts:
        name, _, count = spec.partition(":")
        expected[name] = int(count or 200)
        expected["dividend"] -= expected[name]
    require({k:v["accounts"] for k,v in report["groups"].items()} == expected, "cohort sizes")
    require(report["storage"]["audit"] == args.audit and report["threads"] == 1, "execution mode")
    report.update(command=cmd, wall_seconds=elapsed, machine=platform.platform())
    return report


def save(folder, report):
    with (folder / "evaluation.json").open("x", encoding="utf-8") as f:
        json.dump(report, f, indent=2, allow_nan=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="new run directory, or an existing run with --verify")
    parser.add_argument("--verify", action="store_true", help="read-only check")
    parser.add_argument("--exe", type=Path, default=Path("target/release/dividend-lab"))
    parser.add_argument("--seed", type=int, default=552001)
    parser.add_argument("--ticks", type=int, default=60000)
    parser.add_argument("--learners", type=int, default=4000)
    parser.add_argument("--audit", action="store_true")
    parser.add_argument("--cohort", action="append", default=[], help="append NAME[:COUNT], default 200")
    parser.add_argument("--control", type=Path, help="paired run replacing the last cohort by hold")
    args = parser.parse_args()
    if args.control and (not args.cohort or args.folder == args.control):
        parser.error("provide a last public --cohort and a distinct control directory")
    report = evaluate(args.folder) if args.verify else launch(args, args.folder, args.cohort)
    if args.control:
        candidate, _, count = args.cohort[-1].partition(":")
        control = args.cohort[:-1] + ["hold:" + (count or "200")]
        if args.verify:
            evaluate(args.control)
        else:
            save(args.control, launch(args, args.control, control))
        report["matched_control"] = str(args.control)
        report["price_deviation"] = compare(args.folder, args.control, candidate)
    if not args.verify:
        save(args.folder, report)
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
