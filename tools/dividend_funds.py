"""Reconstruct the three-desk competition from settled, audited games."""

import argparse
import json
from pathlib import Path

if __package__:
    from .dividend_five_check import FUND_NAMES, centers, check_funds, read, require
else:
    from dividend_five_check import FUND_NAMES, centers, check_funds, read, require

LABELS = {"fund_tide": "潮汐", "fund_north": "北辰", "fund_south": "回澜"}


def performance(account, days, close, rebate_pct):
    """Daily excess uses real receipts and close prices. End marks are exact."""
    width = len(account["opening_shares"])
    net = [0] * width
    cash = [0] * width
    fees = volume = maker = rivals = 0
    peak = drawdown = 0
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
        peak = max(peak, path[-1])
        drawdown = max(drawdown, peak - path[-1])
    require(
        path[-1] == account["excess"] and net == account["inventory_change"],
        "unreconciled final score",
    )
    return {
        "name": LABELS[account["group"]],
        "pnl": path,
        "drawdown": drawdown,
        "position": positions,
        "stocks": by_stock,
        "fees": fees,
        "start": account["initial"],
        "volume": volume,
        "maker": maker,
        "rivals": rivals,
        "absolute": account["marked"] - account["initial"],
    }


def session_tape(result, sessions, path):
    """OHLC in cents, volume in shares, center at the last open tick.

    Keep a gap for sessions without trades. Never use a carried settlement
    price for a candle. The dividend path is reconstructed offline only.
    """
    symbols = [s["stock"] for s in result["stocks"]]
    require(sessions["stocks"] == symbols and len(symbols) == 5, "stock order")
    require(len(sessions["bars"]) == len(symbols), "stock count")
    period = sessions["period"]
    days = (result["ticks"] + period - 1) // period
    center, _ = centers(result, path, [])
    rows = []
    for i, bars in enumerate(sessions["bars"]):
        require(len(bars) == days, "daily candle count")
        stock = []
        for j, bar in enumerate(bars):
            begin = period * j
            end = min(result["ticks"], begin + period - sessions["closed"])
            require(bar["start"] == begin and bar["end"] == end, "session clock")
            o, c, low, high, qty = (
                bar[k] for k in ("open", "close", "low", "high", "volume")
            )
            if qty == 0:
                require(all(x is None for x in (o, c, low, high)), "empty candle")
            else:
                require(
                    qty > 0
                    and all(isinstance(x, int) for x in (o, c, low, high))
                    and 0 < low <= min(o, c) <= max(o, c) <= high,
                    "invalid daily candle",
                )
            stock.append([o, c, low, high, qty, round(float(center[i, end - 1]), 6)])
        rows.append(stock)
    return {
        "rows": rows,
        "initial": path["opening"],
        "scale": result["scale"],
        "trades": result["trades"],
    }


def hold_tape(folder, reference):
    verify_opening(folder, reference)
    result = read(folder / "summary.json")
    desks = result["funds"]["accounts"]
    require(
        result.get("fund_probe") == "hold"
        and result["audits"] > 0
        and len(desks) == 3
        and all(a["trades"] == 0 and a["excess"] == 0 for a in desks),
        "expected audited passive fund seats",
    )
    return session_tape(
        result, read(folder / "sessions.json"), read(folder / "regimes.json")
    )


def solo_tape(folder, reference, name):
    """Keep idle accounts in place, including their cash, shares and clock."""
    verify_opening(folder, reference)
    s = read(folder / "summary.json")
    desks = {a["group"]: a for a in s["funds"]["accounts"]}
    require(
        s.get("fund_probe") == {"solo": name}
        and s["audited_account_ticks"] == s["ticks"] * s["accounts"]
        and set(desks) == set(FUND_NAMES)
        and desks[name]["trades"] > 0
        and all(a["residual_abs_shares"] == 0 for a in desks.values())
        and all(a["trades"] == a["excess"] == 0 for k, a in desks.items() if k != name),
        "expected an audited solo run for " + name,
    )
    data = session_tape(s, read(folder / "sessions.json"), read(folder / "regimes.json"))
    data.update(name=LABELS[name], excess=desks[name]["excess"])
    return data


def game(folder):
    result = read(folder / "summary.json")
    require("fund_probe" not in result, "fund probes are research runs, not matches")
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
    path = read(folder / "regimes.json")
    opening = path["opening"]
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
        "tape": session_tape(result, sessions, path),
        "desks": desks,
        "rebate": fee_pct,
        "days": len(prices) - 1,
        "period": sessions["period"],
        "exit": f["exit_open_ticks"],
    }


def verify_opening(current, reference):
    """Pair exogenous inputs only. Each market builds its own subsequent tape."""
    require(current.resolve() != reference.resolve(), "need two distinct runs")

    def setup(folder):
        result = read(folder / "summary.json")
        settings = ("seed", "ticks", "threads", "variant", "population", "settings")
        funds = ("multiple", "rotation", "exit_open_ticks")
        return (
            [result[k] for k in settings],
            [result["funds"][k] for k in funds],
            result["activity"]["settings"],
        )

    def roster(folder):
        with (folder / "accounts.jsonl").open(encoding="utf8") as src:
            fields = ("id", "group", "initial_cash", "opening_shares", "rights_open")
            return [
                ([a[k] for k in fields], a.get("policy", {}).get("opening_style"))
                for a in map(json.loads, src)
            ]

    require(setup(current) == setup(reference), "different game settings or seats")
    require(roster(current) == roster(reference), "different opening accounts")
    for name in ("input.toml", "regimes.json", "rights.json", "shifts.json"):
        require(
            (current / name).read_bytes() == (reference / name).read_bytes(),
            f"different external inputs in {name}",
        )


def payload(games):
    raw = json.dumps(games, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    key = "rematch" if games and games[0].get("edition") else "games"
    if games and games[0].get("public_seed"):
        key = "openSeed"
    if games and games[0].get("intent"):
        key = "intentCup"
    return f"const {key}=" + raw.replace("<", r"\u003c") + ";\n"


def replay(games, output):
    template = (
        Path(__file__).resolve().parents[1] / "docs/dividend-lab/funds.html"
    ).read_text("utf8")
    html = template.replace(
        '<script src="funds-data.js"></script>\n<script src="funds-rematch.js"></script>\n<script src="funds-open.js"></script>\n<script src="funds-intent.js"></script>',
        "<script>" + payload(games) + "</script>",
    )
    require(html != template, "missing game data slot")
    if any(g.get("tape") for g in games):
        root = Path(__file__).resolve().parents[1]
        vendor = root / "tools/debugger/vendor"
        notices = "\n".join(
            (vendor / name).read_text("utf8")
            for name in ("ECHARTS-NOTICE", "ECHARTS-LICENSE")
        )
        for src, path, header in (
            (
                "../../tools/debugger/vendor/echarts-5.6.0.min.js",
                vendor / "echarts-5.6.0.min.js",
                "/*\n" + notices + "\n*/\n",
            ),
            ("funds-kline.js", root / "docs/dividend-lab/funds-kline.js", ""),
            ("funds-rivals.js", root / "docs/dividend-lab/funds-rivals.js", ""),
        ):
            ref = f'<script src="{src}"></script>'
            code = header + path.read_text("utf8")
            require(ref in html and "</script" not in code.lower(), "chart script")
            html = html.replace(ref, "<script>\n" + code + "\n</script>")
    else:
        for src in (
            "../../tools/debugger/vendor/echarts-5.6.0.min.js",
            "funds-kline.js",
            "funds-rivals.js",
        ):
            html = html.replace(f'<script src="{src}"></script>', "")
    output.write_text(html, encoding="utf8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("games", nargs="+", type=Path)
    parser.add_argument("--html", type=Path, help="standalone offline replay")
    parser.add_argument(
        "--data-js", type=Path, help="update data for the repository viewer"
    )
    parser.add_argument(
        "--reference", type=Path, help="prior strategies on the same opening and seats"
    )
    parser.add_argument(
        "--public-seed",
        action="store_true",
        help="label this matched pair as the public-seed competition",
    )
    parser.add_argument(
        "--hold-reference",
        type=Path,
        help="matching no-trade fund control for the K-line chart",
    )
    parser.add_argument(
        "--intent-round", type=Path, metavar="SOLO_ROOT",
        help="audit the new opponent forecasts and compare all three solo-* controls",
    )
    parser.add_argument(
        "--current-solo", type=Path, metavar="CURRENT_ROOT",
        help="additional solo-* controls from the submitted strategies",
    )
    args = parser.parse_args()
    if args.current_solo and not args.intent_round:
        parser.error("--current-solo needs --intent-round")
    if args.intent_round and (not args.reference or not args.hold_reference or args.public_seed):
        parser.error("--intent-round needs --reference and --hold-reference without --public-seed")
    if args.hold_reference and not (args.public_seed or args.intent_round):
        parser.error("--hold-reference requires --public-seed or --intent-round")
    if args.public_seed and not args.reference:
        parser.error("--public-seed requires --reference")
    games = [game(folder) for folder in args.games]
    if args.reference:
        if len(games) != 1:
            parser.error("--reference compares exactly one new game to one old game")
        games.append(game(args.reference))
        verify_opening(args.games[0], args.reference)
        games[0]["edition"], games[1]["edition"] = "新版对战", "旧版同开局"
        if args.public_seed:
            games[0]["edition"], games[1]["edition"] = "公开种子赛", "同种子上版"
            for g in games:
                g["public_seed"] = True
    if args.hold_reference:
        games[0]["hold"] = hold_tape(args.hold_reference, args.games[0])
    if args.intent_round:
        if __package__:
            from .dividend_intent import score
        else:
            from dividend_intent import score
        games[0]["edition"], games[1]["edition"] = "对手识别赛", "上版三家同场"
        games[0]["intent"] = score(
            args.games[0], replay=True, reference=args.reference, solo_reference=args.intent_round,
        )
        for g, root, match in (
            (games[1], args.intent_round, args.reference),
            (games[0], args.current_solo, args.games[0]),
        ):
            if root:
                g["solo"] = [
                    solo_tape(root / name.replace("fund_", "solo-"), match, name)
                    for name in FUND_NAMES
                ]
    for g in games:
        title = g["edition"] + " · " if "edition" in g else ""
        print(f"{title}种子 {g['seed']} · {g['days']} 日 · {g['trades']:,} 笔成交")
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
