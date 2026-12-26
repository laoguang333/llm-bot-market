"""Individual interventions after the high is confirmed. Use --specs for CLI options."""
import argparse
from collections import Counter
import json
import mmap
import re

import numpy as np

if __package__:
    from .dividend_five_check import read, require
    from .dividend_formation import write_rows
    from .dividend_formation_branches import check_prefix
    from .dividend_liquidity import ENTRIES, EVENT, HIT
    from .dividend_reentry import DAY, ROOT, NAMES, clock, pending
else:
    from dividend_five_check import read, require
    from dividend_formation import write_rows
    from dividend_formation_branches import check_prefix
    from dividend_liquidity import ENTRIES, EVENT, HIT
    from dividend_reentry import DAY, ROOT, NAMES, clock, pending


FUNDS = "fund_tide,fund_south"
FOLLOW = "turtle,sma"


def selected(events):
    """Pick by confirmation-time information, not realized repurchases or future prices."""
    count = Counter()
    for r in sorted(events, key=lambda a: a["observed"]):
        if r["kind"] != 4 or "rot" not in r or not pending(r, "observed"):
            continue
        if count[r["stock"]] < 2:
            count[r["stock"]] += 1
            yield r
    require(len(count) == 5 and min(count.values()) == 2, "two attacks per asset")


def specifications(events):
    for r in selected(events):
        for action in ("no-buy", "no-sell"):
            yield r, "rotation", action
    # Two large funds sold 681 shares and never bought in this window.
    # Separately isolate later sales by trend followers AFTER the first touch.
    r = next(r for r in events if r["stock"] == "S5" and r["extreme"] == 511224)
    yield r, FUNDS, "no-sell"
    yield r, FOLLOW, "no-sell"
    # Exploratory replays. Selection criteria use information through +40.
    # Flat at both the high bar and confirmation, with an actual repurchase
    # near the boundary. Separate from the ten first-in-time pairs.
    for r in events:
        a = r.get("empty")
        if (r["kind"] == 4 and a and pending(r, "cut") and
                2 * a["give40"] >= a["sold"] and r["gap40"] < 5 * max(1, r["unit"])):
            yield r, "empty", "no-buy"


def cohort_key(group):
    return {"rotation": "rot", "empty": "empty", FUNDS: "funds", FOLLOW: "follow"}[group]


def roles(group):
    return "rotation" if group == "empty" else group


def targets(row, group):
    return row["empty_people" if group == "empty" else "people"]


def arguments(row, group, action):
    first, end = row["touch" if group == FOLLOW else "observed"] + 1, row["end"]
    stock = row["stock"]
    fund = cohort_key(group) == "funds"
    prefix = "" if group == "rotation" else cohort_key(group) + "-"
    name = f"{stock}-{row['extreme']}-{prefix}{action}"
    steps = min(600000, (end // DAY + 13) * DAY) if not fund else 600000
    args = ["--ticks", str(steps)]
    if steps < 600000:
        args += ["--calendar-ticks", "600000"]
    args += ["--book-study", f"{stock}:{row['observed'] - 4}:{end}",
             "--intervene", f"{action}:{roles(group)}:{first}:{end}"]
    if roles(group) == "rotation":
        args += ["--only-traders", targets(row, group)]
    return name, args


def generation_bounds(folder, people, at, end):
    """Include fills only while the selected incumbent occupies the slot."""
    with (folder / "accounts.jsonl").open("rb") as f:
        attrs = [json.loads(s)["group"] for s in f]
    seen = {i: (0, attrs[i]) for i in people}
    upper = {i: end + 1 for i in people}
    if not people:
        return upper
    with (folder / "roster.json").open("rb") as f, mmap.mmap(
        f.fileno(), 0, access=mmap.ACCESS_READ
    ) as mm:
        matches = 0
        for m in ENTRIES.finditer(mm):
            matches += 1
            i, t = int(m[2]), int(m[1])
            if i not in people:
                continue
            if t <= at:
                seen[i] = (int(m[4]), m[3].decode())
            else:
                upper[i] = min(upper[i], t)
        require(matches == len(re.findall(rb'"kind":"entry"', mm)), "entry format")
    require(seen == {i: (g, "rotation") for i, g in people.items()}, "wrong incumbent")
    return upper


def classic_accounts(folder, row):
    """Follow both classic desks for this brief window, checking no substitution."""
    with (folder / "accounts.jsonl").open("rb") as f:
        group = [json.loads(s)["group"] for s in f]
    follow = FOLLOW.split(",")
    with (folder / "roster.json").open("rb") as f, mmap.mmap(
        f.fileno(), 0, access=mmap.ACCESS_READ
    ) as mm:
        for m in ENTRIES.finditer(mm):
            i, t, new = int(m[2]), int(m[1]), m[3].decode()
            if t <= row["observed"]:
                group[i] = new
            elif t <= row["end"]:
                require(new not in follow and group[i] not in follow, "classic changed desk")
    return {i: row["end"]+1 for i, g in enumerate(group) if g in follow}


def verify(folder, row, group, action, ticks):
    at, end = row["observed"], row["end"]
    expected = ({int(k): int(v) for k, v in
                 (s.split(".") for s in targets(row, group).split(","))} if roles(group) == "rotation" else {})
    s = read(folder / "summary.json")
    require(s["seed"] == 569999045 and s["ticks"] == ticks and s["threads"] == 1
            and s.get("calendar_ticks", ticks) == 600000 and s["audits"] > 0
            and s["funds"]["multiple"] == 30 and s["funds"]["rotation"] == 0, "settings")
    p = s["book_study"]
    first = row["touch"]+1 if group == FOLLOW else at+1
    require(p["stock"] == NAMES.index(row["stock"]) and p["rules"] == [action]
            and p["groups"] == roles(group).split(",") and p["first"] == first
            and p["start"] == at-4 and p["last"] == p["end"] == end
            and {int(k): g for k, g in p.get("only_traders", {}).items()} == expected,
            "intervention scope")
    require((p["changed"] > 0 and first <= p["first_change"] <= end) or
            (not p["changed"] and p["first_change"] == 2**32 - 1), "first change")
    b = read(folder / "book.json")
    require(b["plan"] == p, "ledger plan")
    if expected:
        require(len(expected) == row[cohort_key(group)]["n"], "missing targets")
        upper = generation_bounds(folder, expected, at, end)
    elif group == FOLLOW:
        upper = classic_accounts(folder, row)
    else:
        upper = {a["id"]: end+1 for a in s["funds"]["accounts"] if a["group"] in p["groups"]}
        require(len(upper) == row["funds"]["n"] == 2, "funds")
    return p, b["events"], upper


def check_events(raw, makers, hits, plan, events):
    """All book mutations, including the passive counterparty, before the first change."""
    stop = min(plan["first_change"], plan["end"] + 1)
    l, r = raw["tick"].searchsorted(np.array([plan["start"], stop], "<u4"))
    m = hits.searchsorted(l)
    before = (x for x in events if x["tick"] < stop)
    for x, y in zip(before, raw[l:r], strict=True):
        require((x["tick"], x["account"], x["qty"] if x["side"] == "Buy" else -x["qty"],
                 x["price"], x["before"], x["after"], x["kind"]) ==
                (y["tick"], y["actor"], y["signed"], y["price"], y["before"],
                 y["after"], ("post", "cancel", "pull", "hit")[y["kind"]]), "early book change")
        if y["kind"] == HIT:
            require(x["maker"] == makers[m], "maker changed")
            m += 1


def original_fills(raw, makers, hits, at, end):
    left, right = raw["tick"].searchsorted(np.array([at+1, end+1], "<u4"))
    l, r = hits.searchsorted([left, right])
    for x, m in zip(raw[hits[l:r]], makers[l:r], strict=True):
        t, p, a, q = (int(x[k]) for k in ("tick", "price", "actor", "signed"))
        buy, sell = (int(m), a) if q > 0 else (a, int(m))
        yield t, p, buy, sell, abs(q)


def branch_fills(events, at, upper, action, first):
    banned = "Buy" if action == "no-buy" else "Sell"
    for x in events:
        t, a, side = x["tick"], x["account"], x["side"]
        if t <= at:
            continue
        # A hit records the side of the *resting* order. Old orders may still fill.
        if first <= t < upper.get(a, 0) and x["phase"] == "trading":
            require(not (x["kind"] == "post" and side == banned) and
                    not (x["kind"] == "hit" and side != banned), "intervention leaked")
        if x["kind"] == "hit":
            pair = (x["maker"], a) if side == "Buy" else (a, x["maker"])
            yield t, x["price"], *pair, x["qty"]


def outcome(fills, row, upper):
    at, end = row["observed"], row["end"]
    early, inside, low = None, None, None
    buy, sell = 0, 0
    last = {}
    for t, p, b, a, q in fills:
        require(at < t <= end, "fill time")
        if early is None and p <= row["hi"]:
            early = t
        if inside is None and row["lo"] <= p <= row["hi"]:
            inside = t
        low = p if low is None else min(low, p)
        if t < upper.get(b, 0):
            buy += q
        if t < upper.get(a, 0):
            sell += q
        last[t // 5 * 5 + 4] = p
    close = next((t for t, v in last.items() if v <= row["hi"]), None)
    delay = None if early is None else clock(early) - clock(at)
    return dict(touch=early, delay=delay, inside=inside, close_time=close, low=low,
                last=next(reversed(last.values()), None), buy=buy, sell=sell)


def effect(before, after):
    if before == after:
        return "unreached" if before is None else "same"
    if before is None:
        return "new"
    if after is None:
        return "avoided"
    return "earlier" if after < before else "later"


def classic_orders(folder, row):
    """Read filled orders with the bot's own exit reason, excluding empty proposals."""
    with (folder / "classic_orders.json").open("rb") as f, mmap.mmap(
        f.fileno(), 0, access=mmap.ACCESS_READ
    ) as mm:
        orders = [json.loads(m[0]) for m in re.finditer(rb'\{"tick":(\d+),[^{}]+\}', mm)
                  if row["observed"] < int(m[1]) <= row["end"]]
    return [a for a in orders if a["filled"] > 0 and a["stock"] == NAMES.index(row["stock"])
            and a["group"] in FOLLOW.split(",")]


def execution_log(raw, hits, makers, at, end):
    """Resting-side signed fills with both actors, in matching order."""
    l, r = raw["tick"].searchsorted(np.array([at + 1, end + 1], "<u4"))
    a, b = hits.searchsorted([l, r])
    return [(int(x["tick"]), int(x["price"]), int(x["actor"]), int(m), int(x["signed"]))
            for x, m in zip(raw[hits[a:b]], makers[a:b], strict=True)]


def stages(folder, deals, row, name):
    """Same absolute times in all branches. Split around the original first touch."""
    orders = classic_orders(folder, row)
    funds = {a["id"] for a in read(folder / "summary.json")["funds"]["accounts"]
             if a["group"] in FUNDS.split(",")}
    require(len(funds) == 2, "S5 funds")
    classic = classic_accounts(folder, row)
    at, original_touch, end = row["observed"], row["touch"], row["end"]
    for first, last in ((at+1, original_touch-1), (original_touch, end-60), (end-59, end)):
        part = [(a, b, q) for t, _, a, b, q in deals if first <= t <= last]
        prices = [p for t, p, *_ in deals if first <= t <= last]
        flagged = [x for x in orders if first <= x["tick"] <= last]
        trail = [x for x in flagged if x["reason"] == "trail"]
        extra = [x for x in flagged if x["reason"] == "add"]
        sold_at, trail_at = Counter(), Counter()
        for t, _, actor, _, size in deals:
            if first <= t <= last and size > 0 and actor in classic:
                sold_at[t, actor] += size
        for a in trail:
            trail_at[a["tick"], a["account"]] += a["filled"]
        require(sold_at == trail_at and all(a["reason"] in ("trail", "add") for a in flagged),
                "unexpected classic exit")
        reductions = sum(sold_at.values())
        item = dict(
            path=name, first=first, last=last, low=min(prices), final=prices[-1],
            aggressive_sell=sum(q for _, _, q in part if q > 0),
            fund_hit=sum(q for a, _, q in part if q > 0 and a in funds),
            fund_ask=sum(-q for _, b, q in part if q < 0 and b in funds),
            classic_trail=reductions, first_trail=min((a["tick"] for a in trail), default=None),
            classic_add=sum(a["filled"] for a in extra),
        )
        for g in FOLLOW.split(","):
            sold = [a for a in trail if a["group"] == g]
            item[g + "_trail"] = sum(a["filled"] for a in sold)
            item[g + "_people"] = len({(a["account"], a["generation"]) for a in sold})
        yield item


def evaluate(root=ROOT, only=None):
    dst = root / "reentry"
    src = root / "formation/replay"
    rows, segments, flat_trades = [], [], []
    events = read(dst / "events.json")
    specs = list(specifications(events))
    with (root / "official/bars.json").open("rb") as f, mmap.mmap(
        f.fileno(), 0, access=mmap.ACCESS_READ
    ) as original:
        for name in NAMES:
            raw = np.memmap(src / f"events-{name}.bin", dtype=EVENT, mode="r")
            hits = np.flatnonzero(raw["kind"] == HIT)
            makers = np.memmap(src / f"makers-{name}.bin", dtype="<u4", mode="r")
            require(len(hits) == len(makers), "maker coverage")
            for r, group, rule in specs:
                if r["stock"] != name:
                    continue
                label, args = arguments(r, group, rule)
                if only is not None and label not in only:
                    continue
                folder = dst / label
                plan, book, upper = verify(folder, r, group, rule, int(args[1]))
                with (folder / "bars.json").open("rb") as fp, mmap.mmap(
                    fp.fileno(), 0, access=mmap.ACCESS_READ
                ) as alt:
                    # Start can be inside a bar in the post-touch replay. The
                    # book check below includes those last intra-bar trades.
                    check_prefix(original, alt, plan["first"] // 5 * 5)
                check_events(raw, makers, hits, plan, book)
                at, end = r["observed"], r["end"]
                # A replacement could occur at different times in the two histories.
                base_upper = upper
                if roles(group) == "rotation":
                    people = {int(k): v for k, v in plan["only_traders"].items()}
                    base_upper = generation_bounds(root / "official", people, at, end)
                elif group == FOLLOW:
                    require(upper == classic_accounts(root / "official", r), "changed classic roster")
                base = outcome(original_fills(raw, makers, hits, at, end), r, base_upper)
                test = outcome(branch_fills(book, at, upper, rule, plan["first"]), r, upper)
                tag = cohort_key(group)
                require(all(base[k] == r[k] for k in ("touch", "inside", "close_time")), "baseline")
                if group == FOLLOW:
                    require(base["touch"] == test["touch"] < plan["first"], "late filter timing")
                else:
                    require((base["buy"], base["sell"]) == (r[tag]["gross160"], r[tag]["out160"]),
                            "wrong baseline fills")
                if group == "empty":
                    for t, price, buyer, seller, qty in original_fills(raw, makers, hits, at, end):
                        for who, size in ((buyer, qty), (seller, -qty)):
                            if t < base_upper.get(who, 0):
                                flat_trades.append(dict(
                                    stock=name, extreme=r["extreme"], tick=t, since=clock(t)-clock(at),
                                    account=who, generation=people[who], price=price, signed=size,
                                    before_touch_tick=r["touch"] is None or t < r["touch"]))
                if group in (FUNDS, FOLLOW):
                    if not segments:
                        tape = execution_log(raw, hits, makers, at, end)
                        segments.extend(stages(root / "official", tape, r, "base"))
                    tape = [(x["tick"], x["price"], x["account"], x["maker"],
                             x["qty"] if x["side"] == "Buy" else -x["qty"])
                            for x in book if x["kind"] == "hit" and x["tick"] > at]
                    segments.extend(stages(folder, tape, r, label))
                if not plan["changed"]:
                    require(base == test, "price change with no intervention")
                rows.append(dict(
                    run=label, stock=name, extreme=r["extreme"], observed=at, end=end,
                    group=group, action=rule, targets=len(upper), first=plan["first"],
                    sold=r[tag]["sold"] if group != FOLLOW else None,
                    lo=r["lo"], hi=r["hi"], first_change=plan["first_change"] if plan["changed"] else None,
                    changed=plan["changed"], effect=effect(base["touch"], test["touch"]),
                    **{"base_"+k: v for k, v in base.items()}, **{"test_"+k: v for k, v in test.items()}))
    if only is None:
        write_rows(dst / "paired.csv", rows)
        write_rows(dst / "s5.csv", segments)
        write_rows(dst / "flat_trades.csv", flat_trades)
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--specs", action="store_true", help="Print diagnostic options only")
    if parser.parse_args().specs:
        for row, group, action in specifications(read(ROOT / "reentry/events.json")):
            name, args = arguments(row, group, action)
            print(*args, "--out", ROOT / "reentry" / name)
    else:
        for item in evaluate():
            print(item["run"], item["effect"], item["base_delay"], item["test_delay"])
