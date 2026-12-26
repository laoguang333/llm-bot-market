"""Reconstruct the three-desk competition from settled, audited games."""

import argparse
import json
from pathlib import Path

from dividend_five_check import FUND_NAMES, check_funds, read, require

LABELS = {"fund_tide": "潮汐", "fund_north": "北辰", "fund_south": "回澜"}


def performance(account, days, close, rebate_pct):
    """Daily excess uses real receipts and close prices. End marks are exact."""
    width = len(account["opening_shares"])
    net = [0] * width
    cash = [0] * width
    fees = volume = maker = rivals = 0
    path = [0]
    positions = [net.copy()]
    by_stock = [cash.copy()]
    for day, prices in zip(days, close[1:], strict=True):
        for i, r in enumerate(day):
            net[i] += r["buy_qty"] - r["sell_qty"]
            cash[i] += r["sold"] - r["bought"] - r["fees"]
            fees += r["fees"]
            volume += r["buy_qty"] + r["sell_qty"]
            maker += r["maker_qty"]
            rivals += r["vs_funds_qty"]
        positions.append(net.copy())
        by_stock.append([cash[i] + qty * prices[i] for i, qty in enumerate(net)])
        path.append(sum(by_stock[-1]) + fees * rebate_pct // 100)
    require(
        path[-1] == account["excess"] and net == account["inventory_change"],
        "unreconciled final score",
    )
    return {
        "name": LABELS[account["group"]],
        "pnl": path,
        "position": positions,
        "stocks": by_stock,
        "fees": fees,
        "start": account["initial"],
        "volume": volume,
        "maker": maker,
        "rivals": rivals,
        "absolute": account["marked"] - account["initial"],
    }


def game(folder):
    result = read(folder / "summary.json")
    require(
        result.get("funds") and result.get("unwind_audit"),
        "use --five-world with funds and --audit",
    )
    accounts = [
        json.loads(line)
        for line in (folder / "accounts.jsonl").read_bytes().splitlines()
    ]
    check_funds(folder, result, accounts)
    f = result["funds"]
    receipts = read(folder / "fund_days.json")
    sessions = read(folder / "sessions.json")
    opening = read(folder / "regimes.json")["opening"]
    prices = [opening]
    for day in zip(*sessions["bars"], strict=True):
        prices.append(
            [bar["close"] or prev for bar, prev in zip(day, prices[-1], strict=True)]
        )
    # The official end valuation may differ from the last print.
    marks = [s["mark"] for s in result["stocks"]]
    marks_path = [*prices[:-1], marks]
    fee_pct = result["settings"]["five"]["capital"]["refund_pct"]
    by_name = {a["group"]: a for a in f["accounts"]}
    ranks = {v["group"]: v.get("rank") for v in f["standings"]}
    desks = []
    for name in FUND_NAMES:
        row = performance(by_name[name], receipts[name], marks_path, fee_pct)
        row["rank"] = ranks[name]
        desks.append(row)

    def cash_share(field):
        total = sum(a[field] for a in accounts)
        return sum(a[field] for a in f["accounts"]) / total if total else None

    return {
        "seed": result["seed"],
        "cash_open": cash_share("initial_cash"),
        "cash_close": cash_share("cash"),
        "ordinary_excess": sum(a["excess"] for a in accounts if "policy" in a),
        "trades": result["trades"],
        "people": result["roster"]["initial"],
        "mult": f["multiple"],
        "order": [LABELS[a["group"]] for a in f["accounts"]],
        "names": [s["stock"] for s in result["stocks"]],
        "prices": prices,
        "desks": desks,
        "rebate": fee_pct,
        "days": len(prices) - 1,
        "period": sessions["period"],
        "exit": f["exit_open_ticks"],
    }


def payload(games):
    raw = json.dumps(games, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return "const games=" + raw.replace("<", r"\u003c") + ";\n"


def replay(games, output):
    template = (
        Path(__file__).resolve().parents[1] / "docs/dividend-lab/funds.html"
    ).read_text("utf8")
    html = template.replace(
        '<script src="funds-data.js"></script>',
        "<script>" + payload(games) + "</script>",
    )
    require(html != template, "missing game data slot")
    output.write_text(html, encoding="utf8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("games", nargs="+", type=Path)
    parser.add_argument("--html", type=Path, help="standalone offline replay")
    parser.add_argument(
        "--data-js", type=Path, help="update data for the repository viewer"
    )
    args = parser.parse_args()
    games = [game(folder) for folder in args.games]
    for g in games:
        print(f"种子 {g['seed']} · {g['days']} 日 · {g['trades']:,} 笔成交")
        for a in sorted(g["desks"], key=lambda a: a["rank"] or 4):
            rank = f"第{a['rank']}名" if a["rank"] else "未完成"
            share = a["maker"] / max(1, a["volume"])
            print(
                f"{rank} {a['name']}  超额 {a['pnl'][-1] / 100:+,.2f} 元 "
                f"({a['pnl'][-1] / a['start']:+.2%})  手续费 {a['fees'] / 100:,.2f} 元  被动成交占比 {share:.1%}"
            )
    if args.html:
        replay(games, args.html)
    if args.data_js:
        args.data_js.write_text(payload(games), encoding="utf8")


if __name__ == "__main__":
    main()
