"""Same-incumbent repurchases and price returns to the preceding three-stroke overlap."""
import csv
import json
import mmap
from collections import Counter

import numpy as np

if __package__:
    from .dividend_five_check import read, require
    from .dividend_formation import Prints, write_rows
    from .dividend_liquidity import ENTRIES, HIT, POST, ROOT, roles
    from .dividend_macd import snapshots
    from .dividend_reentry_windows import opportunities, rights, windows
    from .dividend_macd_tape import DAY, OPEN, BAR, NAMES, candles, read_tape
else:
    from dividend_five_check import read, require
    from dividend_formation import Prints, write_rows
    from dividend_liquidity import ENTRIES, HIT, POST, ROOT, roles
    from dividend_macd import snapshots
    from dividend_reentry_windows import opportunities, rights, windows
    from dividend_macd_tape import DAY, OPEN, BAR, NAMES, candles, read_tape

LANDMARK, HORIZON = 40, 160
EXAMPLES = {("S1", 433964), ("S3", 40444), ("S5", 511224)}


def clock(t):
    day, offset = divmod(int(t), DAY)
    require(offset < OPEN, "not an open tick")
    return day * OPEN + offset


def later(t, n):
    day, j = divmod(clock(t) + n, OPEN)
    return day * DAY + j


def core(p):
    """Common price range of three strokes ending at the first launch."""
    require([a.side for a in p] == [1, -1, 1, -1], "expected high-low-high-low")
    return max(p[1].low, p[3].low), min(p[0].high, p[2].high)


def zones(x, ticks, rows):
    """Reconstruct the previous center online, including revisions of the last point."""
    at = {r["observed"]: r for r in rows}
    require(len(at) == len(rows), "duplicate confirmations")
    history = []
    for count, four in snapshots(x):
        if not history:
            history.extend(four)
        elif count > len(history):
            history.append(four[-1])
        else:
            history[-1] = four[-1]
        require(len(history) == count and four == tuple(history[-4:]), "pen lineage")
        observed = int(ticks[four[-1].at])
        if observed not in at:
            continue
        row = at.pop(observed)
        require([ticks[p.row] for p in (four[0], four[1], four[3])] ==
                [row[k] for k in ("start", "prior", "extreme")], "wrong attack")
        if count < 7:
            continue
        center = history[-7:-3]
        lo, hi = core(center)
        if lo >= hi or row["old"] <= hi:
            continue
        b, j = four[-1].row, four[-1].at
        row.update(lo=int(lo), hi=int(hi), center_start=int(ticks[center[0].row]),
                   outer=int(max(center[0].high, center[2].high)),
                   prior_retest=row["old"] - row["pullback"] <= hi,
                   close=int(x[j, 3]), b_index=b, at_index=j,
                   unit=float((x[b-20:b, 1] - x[b-20:b, 2]).mean()))
        yield row
    require(not at, "unseen attack")


def pending(r, by, key="touch"):
    return r[key] is None or r[key] > r[by]


def archived(root):
    with (root / "formation/attacks.csv").open(encoding="utf-8-sig") as f:
        keys = ("start", "prior", "pull", "extreme", "observed", "old", "new",
                "two_tick", "kind", "pullback")
        rows = [dict(stock=r["stock"], wave=r["wave"], **{k: int(r[k]) for k in keys})
                for r in csv.DictReader(f) if r["direction"] == "1"]
    require(sum(r["kind"] == 4 for r in rows) == 477, "V4 highs")
    return rows


def people(src):
    labels, lut = roles(src, by_person=True)
    with (src / "accounts.jsonl").open("rb") as f:
        accounts = [json.loads(line) for line in f]
    ids = np.arange(len(labels))
    generations = np.zeros(len(labels), dtype=int)
    with (src / "roster.json").open("rb") as f, mmap.mmap(
        f.fileno(), 0, access=mmap.ACCESS_READ
    ) as mm:
        for e in ENTRIES.finditer(mm):
            k = lut[int(e[1]), int(e[2])]
            ids[k] = int(e[2])
            generations[k] = int(e[4])
    require(ids.max() < len(accounts), "unmapped identities")
    return np.asarray(labels), lut, ids, generations, accounts


def holdings(prints, accounts, stock, ends):
    """Slot inventory includes new shares at admission. Trading flows never include them."""
    p = np.array([r["opening_shares"][stock] for r in accounts], dtype=np.int64)
    injections = sorted((i["tick"], a["id"], i["qty"]) for a in accounts
                        for i in a.get("outside", {}).get("issues", []) if i["stock"] == stock)
    nxt = pos = 0
    out = {}
    for end in sorted(set(ends) | {500 * DAY - 1}):
        stop = prints.times.searchsorted(end, side="right")
        f = prints.events[prints.hits[pos:stop]]
        qty = f["signed"]
        p += np.bincount(prints.makers[pos:stop], qty, minlength=len(p)).astype(np.int64)
        p -= np.bincount(f["actor"], qty, minlength=len(p)).astype(np.int64)
        while nxt < len(injections) and injections[nxt][0] <= end:
            _, a, q = injections[nxt]
            p[a] += q
            nxt += 1
        require(p.min() >= 0, "negative holdings")
        out[end] = p.copy()
        pos = stop
    require(np.array_equal(p, [r["closing_shares"][stock] for r in accounts]), "closing shares")
    return out


def participants(prints, left, right):
    """Fills after 'left', through 'right'. Maker and taker remain in actual execution order."""
    ev, passive = prints.leg(left + 1, right)
    t = ev["tick"]
    rest, hit = prints.lut[t, passive], prints.lut[t, ev["actor"]]
    q = ev["signed"]
    return (ev, np.where(q > 0, rest, hit), np.where(q > 0, hit, rest), np.abs(q))


def amounts(ids, qty, n):
    return np.bincount(ids, qty, minlength=n).astype(np.int64)


def net(fills, n):
    _, buyer, seller, qty = fills
    return amounts(buyer, qty, n) - amounts(seller, qty, n)


def recovered(net_buy, sold):
    return np.minimum(np.maximum(net_buy, 0), sold)


def restored_path(buyer, seller, qty, sold):
    """Shares restored at each fill, capped PER PERSON, allowing subsequent resales.

    Both participants can be in the cohort. Evaluate the threshold once after
    both sides of a matched trade have changed their positions.
    """
    who = np.concatenate((buyer, seller))
    valid = np.flatnonzero(sold[who] > 0)
    if not len(valid):
        return np.zeros(len(qty), dtype=np.int64)
    # Sort by trade within each person, since the buy and sell streams are concatenated.
    order = valid[np.lexsort((valid % len(qty), who[valid]))]
    ids = who[order]
    changes = np.concatenate((qty, -qty))[order]
    sums = changes.cumsum()
    initial = np.r_[0, np.flatnonzero(np.diff(ids)) + 1]
    base = np.r_[0, sums[initial[1:] - 1]]
    balances = sums - np.repeat(base, np.diff(np.r_[initial, len(ids)]))
    move = recovered(balances, sold[ids]) - recovered(balances - changes, sold[ids])
    return amounts(order % len(qty), move, len(qty)).cumsum()


def first_index(mask):
    return int(mask.argmax()) if mask.any() else -1


def first_time(t, mask):
    k = first_index(mask)
    return int(t[k]) if k >= 0 else None


def contact(prints, r, x, ticks):
    """Use exact fills after the first print of the high, not the low of that same bar."""
    b, at = r["extreme"], r["observed"]
    cut, end = later(at, LANDMARK), later(at, HORIZON)
    lo, hi = r["lo"], r["hi"]
    h, _ = prints.leg(b - BAR + 1, end)
    peak = first_index(h["price"] == r["new"])
    require(peak >= 0 and h[peak]["tick"] == r["two_tick"], "tip trade")
    t, p = h["tick"][peak + 1:], h["price"][peak + 1:]
    touch = first_time(t, p <= hi)
    inside = first_time(t, (lo <= p) & (p <= hi))
    idx = ticks.searchsorted([b, cut, end + 1])
    close_time = first_time(ticks[idx[0]:idx[2]], x[idx[0]:idx[2], 3] <= hi)
    gap = int(x[ticks.searchsorted(cut, side="right") - 1, 3]) - hi
    r.update(cut=cut, end=end, touch=touch, inside=inside, close_time=close_time,
             gap0=r["close"] - hi, gap40=gap, cross_day=(end//DAY != at//DAY))


def other_names(books, row, mask, sold, bought, start):
    """Follow these people across the other four tapes; cash itself is fungible."""
    n = len(mask)
    elsewhere = np.zeros(n, np.int64)
    crossed = np.zeros(n, bool)
    stock_net = {}
    for name, tape in books.items():
        if name == row["stock"]:
            continue
        ev, a, b, q = participants(tape, start, row["cut"])
        value = q * ev["price"].astype(np.int64)
        flow = amounts(a, value, n) - amounts(b, value, n)
        elsewhere += flow
        crossed[a] = True
        stock_net[name] = int(flow[mask].sum())
    silent = mask & (bought == 0)
    still = silent & (elsewhere > 0)
    # This is a simultaneous net purchase, not tracing earmarked cash.
    return dict(no_buy=int(silent.sum()), no_buy_shares=int(sold[silent].sum()),
                other_buy=int((silent & crossed).sum()), other_net_buy=int(still.sum()),
                other_net_shares=int(sold[still].sum()), other_net_by_stock=stock_net)


def cohort(books, r, n, ids, gen, roles_, old, times, eligibility):
    """Cohort selection ends at the high candle. Later observations do not select sellers."""
    b, at, cut, end = (r[k] for k in ("extreme", "observed", "cut", "end"))
    tape = books[r["stock"]]

    def leg(l, h):
        return participants(tape, l, h)

    a = net(leg(r["start"], r["prior"]), n)
    retrace = net(leg(r["prior"], r["pull"]), n)
    c = net(leg(r["pull"], b), n)
    at_tip = tape.lut[b, ids] == np.arange(n)
    rotation = roles_ == "rotation"
    switched = (a > 0) & (c < 0) & at_tip
    main = switched & rotation
    held = old[ids]
    if (r["stock"], b) == ("S3", 40444):
        require((main.sum(), a[main].sum(), retrace[main].sum(), c[main].sum()) ==
                (20, 559, 626, -621), "missing S3 sellers")

    def roster(which):
        return ",".join(f"{ids[k]}.{gen[k]}" for k in np.flatnonzero(which))

    r.update(rotation_turn=bool(a[rotation].sum() > 0 and c[rotation].sum() < 0),
             people=roster(main))
    # A successor can never trigger an old trader's position recovery.
    between = leg(b, at)
    pre = net(between, n)
    pre_buys = amounts(between[1], between[3], n)
    present = tape.lut[at, ids] == np.arange(n)
    empty = main & (held == 0) & (pre == 0) & present
    r["empty_people"] = roster(empty)
    events, buyer, seller, qty = leg(at, end)
    tick = events["tick"]
    k = tick.searchsorted(cut, side="right")
    buy40 = amounts(buyer[:k], qty[:k], n)
    sell40 = amounts(seller[:k], qty[:k], n)
    buy160 = amounts(buyer, qty, n)
    sell160 = amounts(seller, qty, n)
    sold = np.maximum(-c, 0)
    net40, net160 = buy40 - sell40, buy160 - sell160
    restored40, restored160 = recovered(net40, sold), recovered(net160, sold)
    # A bid that did not fill and a buyer hitting an ask are both evidence of interest.
    left, right = tape.events["tick"].searchsorted(np.array([at+1, cut+1], "<u4"))
    q = tape.events[left:right]
    bids = ((q["kind"] == POST) & (q["signed"] > 0))
    lifts = ((q["kind"] == HIT) & (q["signed"] < 0))
    w = q[bids | lifts]
    demand = amounts(tape.lut[w["tick"], w["actor"]], np.abs(w["signed"]), n)

    if main.any():
        r["other40"] = other_names(books, r, main, sold, buy40, at)
        r["other_tip"] = other_names(books, r, main, sold, pre_buys + buy40, b)
        r["active_at"] = int((main & present).sum())
        for key, mask in (("rot", main), ("rot_flat", main & (held == 0)), ("empty", empty)):
            if mask.any():
                r[key + "_time"] = opportunities(
                    r, mask, ids, times, eligibility, tape.lut, sold, buy40, demand,
                    restored40, restored160)

    def add(mask, tag):
        d = int(sold[mask].sum())
        if not d:
            return
        modes = dict(
            n=int(mask.sum()), sold=d, flat=int((held[mask] == 0).sum()),
            still=int(held[mask].sum()),
            gross40=int(buy40[mask].sum()), out40=int(sell40[mask].sum()),
            give40=int(restored40[mask].sum()), give160=int(restored160[mask].sum()),
            ordered=int((demand[mask] > 0).sum()),
            any40=int((buy40[mask] > 0).sum()), any160=int((buy160[mask] > 0).sum()),
            half40=int((2 * restored40[mask] >= sold[mask]).sum()),
            half160=int((2 * restored160[mask] >= sold[mask]).sum()),
            net40=int(net40[mask].sum()), net160=int(net160[mask].sum()),
            gross160=int(buy160[mask].sum()), out160=int(sell160[mask].sum()),
            pre=int(recovered(pre[mask], sold[mask]).sum()),
            from_tip=int(recovered((pre+net40)[mask], sold[mask]).sum()),
        )
        if tag in ("rot", "rot_flat", "empty"):
            path = restored_path(buyer, seller, qty, sold * mask)
            require(int(path[k-1] if k else 0) == modes["give40"], "40-tick flow")
            require(int(path[-1] if len(path) else 0) == modes["give160"], "160-tick flow")
            for duration in (10, 20):
                stop = later(at, duration)
                index = tick.searchsorted(stop, side="right")
                modes[f"give{duration}"] = int(path[index-1]) if index else 0
                r[f"cut{duration}"] = stop
            half = first_index(path * 2 >= d)
            bought = first_index(mask[buyer])
            hit = first_index(events["price"] <= r["hi"])
            modes.update(
                first=int(tick[bought]) if bought >= 0 else None,
                half=int(tick[half]) if half >= 0 else None,
                before=int(path[hit-1] if hit > 0 else 0) if hit >= 0 else None,
                half_first=(half >= 0 and (hit < 0 or half < hit)),
                same_trade=(hit >= 0 and hit == half),
                gross_first=(bought >= 0 and (hit < 0 or bought < hit)),
            )
        r[tag] = modes

    add(main, "rot")
    add(switched, "all")
    add(switched & ~rotation, "other")
    add((a <= 0) & (c < 0) & rotation & at_tip, "peer")
    add(switched & (held == 0), "flat")
    add(main & (held == 0), "rot_flat")
    add(main & (held > 0), "reduced")
    add(empty, "empty")
    add(main & (sold >= np.maximum(a + retrace, 1)), "closed_add")
    add(switched & np.char.startswith(roles_, "fund_"), "funds")


def rate(rows, outcome="touch"):
    """Integer numerators and denominators keep the very small cells visible."""
    return [sum(r[outcome] is not None for r in rows), len(rows)]


def split(rows, tag="rot", amount="give40", threshold=2, outcome="touch", divisor="sold"):
    low, high = [], []
    for r in rows:
        group = r[tag]
        if group[divisor]:
            (low if threshold * group[amount] < group[divisor] else high).append(r)
    return {"below": rate(low, outcome), "reached": rate(high, outcome)}


def groups(rows, tag="rot", point="cut"):
    return [r for r in rows if tag in r and pending(r, point)]


def totals(rows, tag):
    return {k: sum(r[tag][k] for r in rows) for k in rows[0][tag]
            if type(rows[0][tag][k]) is int and k not in ("first", "half", "before")}


def describe(rows, tag="rot"):
    s = groups(rows, tag, "observed")
    g = groups(rows, tag)
    touched = [r[tag] for r in s if r["touch"] is not None]
    timing = tag + "_time"
    return dict(
        at=rate(s), accounts=totals(s, tag), opportunities=totals(s, timing),
        before_touch=dict(
            any_buy=sum(a["gross_first"] for a in touched),
            half_once=sum(a["half_first"] for a in touched),
            held_half=sum(a["before"]*2 >= a["sold"] for a in touched),
            first_half_at_touch=sum(a["same_trade"] for a in touched),
            first_half_later=sum(a["half"] is not None and not a["half_first"]
                                 and not a["same_trade"] for a in touched),
            no_half=sum(a["half"] is None for a in touched)),
        remaining=rate(g), remaining_accounts=totals(g, tag),
        remaining_opportunities=totals(g, timing),
        early={str(i): split(groups(rows, tag, f"cut{i}"), tag, f"give{i}") for i in (10, 20)},
        primary=split(g, tag), from_tip=split(g, tag, "from_tip"),
        active_only=split(g, timing, "active_give", divisor="active_sold"),
        no_opportunity=rate([r for r in g if r[timing]["active_sold"] == 0]),
        secondary={k: split(g, tag, outcome=k) for k in ("inside", "close_time")},
    )


def distance(r):
    return r["gap40"] / max(r["unit"], 1.0)


def balance(rows, tag):
    """Exploratory overlap weights, not independent trials or a causal estimate."""
    cells = {}
    for r in rows:
        a = r[tag]
        key = (sum(distance(r) >= d for d in (2, 5, 10)), a["sold"] >= 20, r["prior_retest"])
        cells.setdefault(key, ([], []))[int(a["give40"]*2 >= a["sold"])].append(r)
    both = [(min(len(x), len(y)), x, y) for x, y in cells.values() if x and y]
    n = sum(t[0] for t in both)
    avg = [sum(w * rate(z[i])[0] / len(z[i]) for w, *z in both) / n for i in range(2)] if n else []
    return dict(weight=n, rates=avg, cells=len(both))


def report(events, out):
    main = [r for r in events if r["kind"] == 4]
    control = [r for r in events if r["kind"] == 0 and r["wave"] == "separate"]
    at, cut = groups(main, point="observed"), groups(main)
    require(len(main) == 388 and all(r["active_at"] == r["rot"]["n"] for r in at),
            "missing highs or changed occupants")
    anchors = {(r["stock"], r["extreme"]): (r["lo"], r["hi"]) for r in events
               if (r["stock"], r["extreme"]) in EXAMPLES}
    require(anchors == {("S1", 433964): (2751, 2766), ("S3", 40444): (1225, 1241),
                        ("S5", 511224): (5572, 5620)}, "reference centers")
    c = groups(main, "rot_flat")
    bands = (0, 2, 5, 10, float("inf"))
    ranges = {f"{l}-{h}": rate([r for r in cut if l <= distance(r) < h])
              for l, h in zip(bands, bands[1:])}
    result = dict(
        seed=569999045, tops=477, centers=len(main),
        at_or_before=sum(not pending(r, "observed") for r in main),
        initial_groups=Counter(r["stock"] for r in at),
        rotation=describe(main), separate_no_divergence=describe(control),
        full_exit=describe(main, "rot_flat"), also_empty_at_confirmation=describe(main, "empty"),
        full_exit_overlap=balance(c, "rot_flat"),
        full_exit_other_tops=split(groups([r for r in events if r["kind"] != 4], "rot_flat"), "rot_flat"),
        other_stocks=totals(at, "other40"), other_stocks_from_tip=totals(at, "other_tip"),
        by_distance=ranges, prior_pull_touched=rate([r for r in cut if r["prior_retest"]]),
        prior_pull_held=rate([r for r in cut if not r["prior_retest"]]),
        quarter=split(cut, threshold=4), same_day=split([r for r in cut if not r["cross_day"]]),
        by_stock={s: split([r for r in cut if r["stock"] == s]) for s in NAMES},
        other_groups={k: split(groups(main, k), k) for k in
                      ("reduced", "peer", "other", "all", "flat", "closed_add", "funds")})
    (out / "summary.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")
    columns = ("stock", "start", "prior", "pull", "extreme", "observed", "cut", "end",
               "old", "new", "lo", "hi", "prior_retest", "gap0", "gap40", "unit",
               "touch", "inside", "close_time")
    detail = []
    for r in main:
        x = {k: r[k] for k in columns}
        for tag in ("rot", "rot_flat", "empty"):
            for k in ("n", "sold", "give40", "give160", "any40", "half", "before"):
                x[f"{tag}_{k}"] = r.get(tag, {}).get(k)
            x[f"{tag}_absent"] = r.get(tag + "_time", {}).get("absent")
        detail.append(x)
    write_rows(out / "tops.csv", detail)
    return result


def study(root=ROOT):
    src = root / "official"
    prior = archived(root)
    label, lut, ids, gen, accounts = people(src)
    times = windows(root, accounts)
    eligibility = rights(src, accounts, times[0].shape[1])
    print("Trading windows and entitlements verified", flush=True)
    raw = read_tape(src)
    result = []
    books = {name: Prints(root / "formation/replay", name, lut, label) for name in NAMES}
    for stock, name in enumerate(NAMES):
        x, offsets = candles(raw[stock], BAR)
        ticks = (offsets // (OPEN // BAR)) * DAY + (offsets % (OPEN // BAR) + 1) * BAR - 1
        selected = [row for row in zones(x, ticks, [r for r in prior if r["stock"] == name])
                    if later(row["observed"], HORIZON) < 495 * DAY]
        prints = books[name]
        balances = holdings(prints, accounts, stock, [r["extreme"] for r in selected])
        for r in selected:
            contact(prints, r, x, ticks)
            cohort(books, r, len(label), ids, gen, label, balances[r["extreme"]], times, eligibility)
            result.append(r)
        print(name, len(selected), "eligible tops", flush=True)
    out = root / "reentry"
    out.mkdir(exist_ok=True)
    (out / "events.json").write_text(json.dumps(result, ensure_ascii=False) + "\n", encoding="utf8")
    report(result, out)
    return result


if __name__ == "__main__":
    study()
