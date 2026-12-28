"""S1 audit. Withdraw only original funds' demand and account for the taker sells."""

import argparse
import json
import mmap
from collections import Counter
from pathlib import Path

import numpy as np

from script.dividend.analysis.liquidity import ENTRIES, ROOT, require
from script.dividend.experiment.sell.detail import AT, DEST, END, aggregate, audit_orders
from script.dividend.experiment.sell.results import (
    closes,
    digest,
    read,
    save_csv,
    summarize,
    verify_positions,
)
from script.dividend.experiment.sell.study import execute, make_plan

CASE = {"at": AT, "high": 2876, "price": 2857, "stock": 0}
FUNDS = range(804, 807)
SELLER = 807
# Last two bars, last bar, and only after all supply is off the book.
# The short arms let the desks resume normally after the cutoff.
ARMS = (
    (1, END, True),
    (71, END, True),
    (76, END, True),
    (81, END, True),
    (76, END, False),
    (81, END, False),
    (76, 80, True),
    (81, 100, True),
)


def reproduce(folder, binary):
    directory = folder / "s1-support"
    directory.mkdir(exist_ok=True)
    case = read(folder / "cases.json")["historic"]
    require(case == CASE, "S1 reference")
    pauses = [
        {"accounts": {"start": FUNDS.start, "end": FUNDS.stop}, "start": s, "end": t, "clear": clear}
        for s, t, clear in ARMS
    ]
    make_plan(
        directory,
        "support",
        [case],
        reference=(folder / "reference").as_posix(),
        grid=[1600],
        delays=[0],
        styles=["even"],
        window=80,
        horizon=END,
        trace=True,
        pair_hold=False,
        pauses=pauses,
    )
    execute(directory, ["support"], 1, binary)


def buying_fund(trade):
    _, _, qty, taker, maker = trade
    return (taker if qty > 0 else maker) in FUNDS


def audit_pause(row, parent):
    """Every pre-intervention print and decision must match the unmodified branch."""
    p = row["pause"]
    start, end = p["start"], p["end"]
    require(p["accounts"] == {"start": FUNDS.start, "end": FUNDS.stop}, "wrong fund identities")
    for field in ("prints", "bids", "fills"):
        require(
            [f for f in row[field] if f[0] < start] == [f for f in parent[field] if f[0] < start],
            f"{field} changed before pause",
        )
    residual = sum(abs(f[2]) for f in row["prints"] if start <= f[0] <= end and buying_fund(f))
    if p["clear"]:
        require(not residual, "fund bought during hard pause")
    else:
        require(not row["support"]["cleared"], "old bids were removed")
        require(
            all(f[2] < 0 for f in row["prints"] if start <= f[0] <= end and buying_fund(f)),
            "unexpected aggressive buy",
        )
    return residual


def read_support(folder):
    directory = folder / "s1-support"
    out = directory / "support-run"
    meta = read(directory / "support.manifest.json")
    require(digest(directory / "dividend-sell.exe") == meta["binary_sha256"], "binary changed")
    require(digest(out / "plan.json") == meta["plan_sha256"], "plan changed")
    verified = read(out / "verified.json")
    require(
        verified["controls"] == 2 and verified["seed"] == 569999045 and verified["accounts"] == 807,
        "wrong simulation",
    )
    rows = [json.loads(line) for line in (out / "results.jsonl").read_bytes().splitlines()]
    require(len(rows) == verified["trials"] and rows[0] == rows[-1], "failed rewind")
    prior = folder / "s1-detail/volume-run/results.jsonl"
    if prior.exists():
        for line in prior.read_bytes().splitlines():
            old = json.loads(line)
            if old["plan"]["style"] in ("control", "even") and not old["plan"]["cover"]:
                current = rows[int(old["plan"]["style"] == "even")]
                require(old["prints"] == current["prints"], "original S1 experiment changed")
    result = {}
    for r in rows[:-1]:
        require(r["case"] == CASE and not r["bought"] and not r["plan"]["cover"], "wrong case")
        seller = r["plan"]["cap"] == 1600
        require(r["plan"]["cap"] == 1600 * seller, "wrong inventory")
        bars = aggregate(r["prints"], 1, END // 5, 5)
        require(np.array_equal(bars, r["bars"]), "OHLCV / flow mismatch")
        summarize(r, 80)
        verify_positions(r, 1)
        if seller:
            audit_orders(r, aggregate(r["prints"], 1, END))
            receipts = [f[:3] for f in r["prints"] if f[3] == SELLER]
            require(receipts == [f[:3] for f in r["fills"]], "seller receipt")
        sales = [(s["age"], s["slot"], s["qty"]) for s in r["support"]["sells"]]
        tape = [(t, a, -q) for t, _, q, a, _ in r["prints"] if t <= 120 and q < 0 and a < SELLER]
        require(sales == tape, "unreconciled seller attribution")
        p = r["pause"]
        arm = (p["start"], p["end"], p["clear"]) if p else None
        r["residual"] = audit_pause(r, result[seller, None]) if p else 0
        require((seller, arm) not in result, "duplicate path")
        result[seller, arm] = r
    expected = {(False, None), (True, None), (False, (1, END, True))} | {(True, a) for a in ARMS}
    require(set(result) == expected, "missing path")
    return result


def flows(row, start, end):
    ordinary_sell = fund_net = new_sales = direct = active_buy = resting = 0
    for age, _, q, taker, maker in row["prints"]:
        if not start <= age <= end:
            continue
        if q < 0 and taker < FUNDS.start:
            ordinary_sell -= q
        if taker == SELLER:
            new_sales -= q
            if maker in FUNDS:
                direct -= q
        if taker in FUNDS:
            fund_net += q
            active_buy += max(0, q)
        if maker in FUNDS:
            fund_net -= q
            resting += max(0, -q)
    return {
        "new_sales": new_sales,
        "ordinary_aggressive_sells": ordinary_sell,
        "ordinary_net": new_sales - fund_net,
        "fund_net": fund_net,
        "fund_passive_buys": resting,
        "fund_active_buys": active_buy,
        "direct": direct,
    }


def first_close_above(bars, boundary, after=80):
    return next((5 * k for k, bar in enumerate(bars, 1) if 5 * k > after and bar[3] > boundary), None)


def four_above(bars, boundary):
    """First completed run of four consecutive post-window closes above the level."""
    for end in range(20, len(bars) + 1):
        if np.all(bars[end - 4 : end, 3] > boundary):
            return 5 * end
    return None


def metrics(r):
    b = np.asarray(r["bars"])
    c = closes(b, CASE["price"])
    p = r["pause"] or {}
    # Look through +320 for a second leg, including a possible low after the seller stops.
    age, low, *_ = min((f for f in r["prints"] if f[0] <= 320), key=lambda f: f[1])
    return {
        "inventory": r["plan"]["cap"],
        "pause_from": p.get("start"),
        "pause_through": p.get("end"),
        "clear": p.get("clear"),
        "cleared": r["support"]["cleared"],
        "old_bid_fills": r["residual"],
        "sold": r["sold"],
        "low320": low,
        "low_tick": age,
        "close80": int(c[15]),
        "close100": int(c[19]),
        "close160": int(c[31]),
        "close320": int(c[63]),
        "mean_last20_at320": float(c[60:64].mean()),
        "center": first_close_above(b, 2766),
        "high": first_close_above(b, CASE["high"]),
        "four_high": four_above(b, CASE["high"]),
        "volume76_80": int(b[15, 4]),
        "high1600": int(b[:, 1].max()),
        "close1600": int(c[-1]),
        "funds_to75": flows(r, 1, 75)["fund_net"],
        "funds_76_80": flows(r, 76, 80)["fund_net"],
        "funds_81_100": flows(r, 81, 100)["fund_net"],
        "funds_101_320": flows(r, 101, 320)["fund_net"],
    }


def turtle_exits(folder, original, even):
    """Pair the last uninterrupted buying run with the tagged liquidation in this branch."""
    ref = np.memmap(folder / "reference/S1.bin", dtype="<i4", mode="r").reshape(-1, 5)
    prefix = ref[: ref[:, 0].searchsorted(AT, side="right")]
    turtles = {
        s["slot"] for s in even["support"]["sells"] if 76 <= s["age"] <= 80 and s["style"] == "turtle"
    }
    require(len(turtles) == 4, "unexpected Turtle cohort")
    result = []
    for slot in sorted(turtles):
        tx = prefix[(prefix[:, 1] == slot) | (prefix[:, 2] == slot)]
        # Old binary signs the maker. The trial signs the taker.
        q = np.where(tx[:, 2] == slot, tx[:, 4], -tx[:, 4]).astype(np.int64)
        start = np.flatnonzero(q < 0)[-1] + 1
        amount = int(q[start:].sum())
        spent = int(tx[start:, 3] @ q[start:])
        require(amount > 0, "missing prior buys")
        sales = [f for f in even["prints"] if f[0] <= 120 and slot in f[3:]]
        require(sales and all(f[2] < 0 and f[3] == slot for f in sales), "mixed side or passive")
        require(not any(slot in f[3:] for f in original["prints"] if f[0] <= 120), "original traded")
        require(amount == -sum(f[2] for f in sales), "round trip mismatch")
        received = -sum(f[1] * f[2] for f in sales)
        tagged = [s for s in even["support"]["sells"] if s["slot"] == slot]
        # CLASSIC_TAG | Reason::Trail in dividend_lab/styles/classic.rs.
        require(all(s["cid"] == ((1 << 58) | 9) for s in tagged), "not a trailing exit")
        result.append(
            {
                "slot": slot,
                "buy_qty": amount,
                "buy_cents": spent,
                "sell_cents": received,
                "first": sales[0][0],
                "last": sales[-1][0],
                "last_bar": -sum(f[2] for f in sales if 76 <= f[0] <= 80),
            }
        )
    return result


def roles_at_confirmation(src):
    """Use the incumbent at the fork, never the role at the end of the simulation."""
    with (src / "accounts.jsonl").open("rb") as f:
        roles = {a["id"]: a["group"] for a in map(json.loads, f)}
    roles[SELLER] = "external"
    with (src / "roster.json").open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
        for m in ENTRIES.finditer(mm):
            if int(m[1]) <= AT:
                roles[int(m[2])] = m[3].decode()
            elif int(m[1]) <= AT + 120:
                raise ValueError("roster changed during attribution")
    return roles


def counterparties(r, roles):
    """Distinguish the actual buyers of Turtle inventory from overall absorption."""
    net = Counter()
    direct = Counter()
    for s in r["support"]["sells"]:
        require(s["style"] == roles[s["slot"]], "seller role mismatch")
    for age, _, q, a, b in r["prints"]:
        buyer, seller = (a, b) if q > 0 else (b, a)
        if 76 <= age <= 80 and roles[seller] == "turtle":
            direct[roles[buyer]] += abs(q)
        if 81 <= age <= 100:
            net[roles[buyer]] += abs(q)
            net[roles[seller]] -= abs(q)
    return {
        "turtle_sales": sum(direct.values()),
        "turtle_to_funds": sum(direct[roles[i]] for i in FUNDS),
        "discount_81_100": net["discount"],
        "carry_81_100": net["carry"],
        "rotation_81_100": net["rotation"],
    }


def report(folder, data):
    roles = roles_at_confirmation(folder.parent / "official")
    original, even = data[False, None], data[True, None]
    exits = turtle_exits(folder, original, even)
    require(all(e["buy_cents"] > e["sell_cents"] for e in exits), "execution loss")
    print("Turtle exits", exits)
    for start, end in [(1, 75), (76, 80), (81, 100)]:
        print(start, end, flows(even, start, end))
    rows = []
    for r in data.values():
        m = metrics(r)
        lows = [f for f in r["prints"] if f[0] == m["low_tick"] and f[1] == m["low320"]]
        _, _, q, a, b = lows[0]
        buyer, seller = (a, b) if q > 0 else (b, a)
        m.update(low_seller=roles[seller], low_buyer=roles[buyer])
        m.update(counterparties(r, roles))
        crash = flows(r, 76, 80)
        m.update(direct76_80=crash["direct"], active_sells76_80=crash["ordinary_aggressive_sells"])
        rows.append(m)
    return rows


def plot(data, file):
    """Four aligned S1 panels, all cut at the same time and on a shared scale."""
    from script.dividend.replay.macd_plot import BLUE, GOLD, INK, candles_on, plt

    fig = plt.figure(figsize=(14.4, 10.2), facecolor="white")
    muted = "#4d6577"
    fig.text(0.046, 0.947, "S1   大户停买后，低点更低，收复前高也更慢", size=21, weight="bold")
    fig.text(
        0.046,
        0.904,
        "同一局五股模拟   /   只限制三家大户买入 S1，仍可卖出   /   外部卖方计划前 80 个开市 tick 卖出 1,600 股，之后不回购",
        size=11,
        color=muted,
    )
    fig.text(0.046, 0.859, "每根 5 个开市 tick   ·   价格为元", size=10.5, color=muted)
    fig.text(0.282, 0.859, "浅黄底   外部卖出期", color=GOLD, size=10.5)
    fig.text(0.464, 0.859, "蓝带   中枢 27.51–27.66", color=BLUE, size=10.5)
    fig.text(0.68, 0.859, "虚线   前高 28.76", color=INK, size=10.5)
    fig.text(0.835, 0.859, "横轴   确认后 tick", color=muted, size=10.5)
    series = [
        ("三家正常买卖", None),
        ("急跌开始时停买", 76),
        ("外部卖完后停买", 81),
        ("从一开始就停买", 1),
    ]
    for i, (label, start) in enumerate(series):
        row = data[True, (start, END, True) if start else None]
        m = metrics(row)
        y = 0.669 - i * 0.191
        b = np.asarray(row["bars"])[:80]
        require(np.all(b[:, 4]) and b[:, 1].max() < 3110 and b[:, 2].min() > 2600, "chart range")
        ax = fig.add_axes([0.281, y, 0.677, 0.161])
        candles_on(ax, b)
        ax.set_xlim(-0.65, 79.95)
        ax.set_ylim(25.9, 31.1)
        ax.set_yticks([26.5, 27.5, 28.5, 29.5, 30.5])
        ax.tick_params(axis="y", labelsize=9, colors=muted, pad=6)
        ax.axvspan(-0.65, 15.5, color="#fff1d5", zorder=-4)
        ax.axhspan(27.51, 27.66, color="#b6d9f6", alpha=0.77, zorder=-3)
        ax.axhline(28.76, color="#536677", lw=1, ls=(0, (4, 3)), zorder=-1)
        if i == 3:
            ax.set_xticks(range(7, 80, 8), range(40, 401, 40))
            ax.tick_params(axis="x", pad=7, labelsize=10)
        for x in range(7, 80, 8):
            ax.axvline(x, lw=0.6, color="#e4eaee", zorder=-2)
        fig.text(0.046, y + 0.133, label, size=14, weight="bold")
        when = f"+{start} 起" if start else "不限买"
        fig.text(0.046, y + 0.101, f"{when}    外部实卖 {m['sold']:,} 股", size=10.5, color=muted)
        fig.text(0.046, y + 0.063, "首次收上前高", size=10.5, color=BLUE)
        fig.text(0.222, y + 0.063, f"+{m['high']}", ha="right", size=11, weight="bold", color=BLUE)
        fig.text(0.046, y + 0.030, "连续四根收上前高", size=10.5, color=INK)
        fig.text(0.222, y + 0.030, f"+{m['four_high']}", ha="right", size=11, weight="bold", color=INK)
        low = m["low320"] / 100
        pos = (m["low_tick"] - 1) // 5
        ax.annotate(
            f"{low:.2f}",
            (pos, low),
            xytext=(pos + 5.7, low - 0.06),
            color=GOLD,
            size=11,
            weight="bold",
            va="center",
            arrowprops={"arrowstyle": "-", "lw": 1, "color": GOLD},
        )
        for k, color, side in [(m["high"], BLUE, -1), (m["four_high"], INK, 1)]:
            x = k // 5 - 1
            ax.scatter([x], [b[x, 3] / 100], s=30, color=color, edgecolors="white", lw=0.65, zorder=6)
            ax.annotate(
                f"+{k}",
                (x, b[x, 3] / 100),
                xytext=(x + 2 * side, 30.15 if not i else 30.2),
                ha="right" if side < 0 else "left",
                color=color,
                size=10,
                weight="bold",
                arrowprops={"arrowstyle": "-", "color": color, "lw": 0.8},
            )
    fig.text(
        0.046,
        0.029,
        "以 T433974 收盘为起点。停买时撤掉三家在 S1 的存量买单，停买持续至 +1,600。图中只展示前 400 个开市 tick。",
        size=10.5,
        color=muted,
    )
    fig.savefig(file, dpi=145, facecolor="white")
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, default=ROOT / "sell-study")
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--out", type=Path, default=DEST)
    parser.add_argument("--replay", action="store_true", help="run the S1 fork audit")
    args = parser.parse_args()
    if args.replay:
        reproduce(args.folder, args.binary)
    data = read_support(args.folder)
    rows = report(args.folder, data)
    args.out.mkdir(parents=True, exist_ok=True)
    save_csv(args.out / "s1-support.csv", rows)
    plot(data, args.out / "s1-support.png")


if __name__ == "__main__":
    main()
