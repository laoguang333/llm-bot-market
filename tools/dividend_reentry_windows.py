"""Offline check of V4 time windows, turnover states and dividend entitlements."""
import json
import mmap
import re

import numpy as np

if __package__:
    from .dividend_five_check import read, require
    from .dividend_macd_tape import DAY
else:
    from dividend_five_check import read, require
    from dividend_macd_tape import DAY


def windows(root, accounts):
    src = root / "official"
    s = read(src / "summary.json")
    n = s["ticks"]
    shifts = {r["account"]: r for r in read(src / "shifts.json") if r["group"] != "research"}
    alive = np.zeros((len(accounts), n), bool)
    with (root / "reentry/windows/windows.jsonl").open("rb") as f:
        spec = json.loads(next(f))
        require(spec == dict(settings=s["activity"]["settings"], ticks=n), "calendar settings")
        for line in f:
            slot, spans = json.loads(line)
            desk = shifts.pop(slot)
            b, e = np.asarray(spans, dtype=np.int64).T
            require(b[0] >= 0 and e[-1] <= n and np.all(e > b) and np.all(e[:-1] <= b[1:])
                    and np.all(b % DAY >= desk["start"]) and np.all((e-1) % DAY < desk["end"])
                    and np.all(b // DAY == (e-1) // DAY) and (e-b).sum() == desk["planned"],
                    "wrong shift")
            d = np.zeros(n+1, np.int8)
            d[b] += 1
            d[e] -= 1
            alive[slot] = np.cumsum(d[:-1], dtype=np.int16)
    ordinary = s["activity"]["ordinary"]
    require(not shifts and alive.sum() == ordinary["planned"] and ordinary["skipped"] == 0,
            "incomplete window calendar")

    scheduled = alive.copy()
    # The callback on an actual exit counts. Vacancy ends on the new entrant's
    # first callback. A frozen position cannot submit a new voluntary order.
    blocked = [[] for _ in accounts]
    vacancy = {}
    vacant = 0
    pattern = re.compile(rb'\{"tick":(\d+),[^{}]*?"account":(\d+),"group":"[^"]+","generation":\d+,'
                         rb'"kind":"(hold|release|resume|stop|exit|entry)"')
    with (src / "roster.json").open("rb") as f, mmap.mmap(
        f.fileno(), 0, access=mmap.ACCESS_READ
    ) as mm:
        for m in pattern.finditer(mm):
            t, i, event = int(m[1]), int(m[2]), m[3]
            require(alive[i, t], "out-of-window roster change")
            if event == b"exit":
                vacancy[i] = t + 1
            if event == b"entry":
                start = vacancy.pop(i)
                vacant += int(alive[i, start:t].sum())
                alive[i, start:t] = False
            blocked[i].append((t, event))
        require(sum(map(len, blocked)) == len(re.findall(rb'"kind":"(?!review)[^"]+"', mm)),
                "unread roster event")
    for i, start in vacancy.items():
        vacant += int(alive[i, start:].sum())
        alive[i, start:] = False
    require(vacant == ordinary["vacant_decisions"], "vacancy count")
    with (src / "activity.json").open("rb") as f, mmap.mmap(
        f.fileno(), 0, access=mmap.ACCESS_READ
    ) as mm:
        counts = np.fromiter((int(m[1]) for m in re.finditer(rb'"active":(\d+)', mm)),
                             np.int32, count=n)
    require(np.array_equal(alive.sum(axis=0), counts), "per-tick active decisions")
    for i, history in enumerate(blocked):
        stop = None
        for t, event in history:
            if event in (b"hold", b"stop") and stop is None:
                stop = t
            if event in (b"entry", b"release", b"resume"):
                require(stop is not None, "missing hold or unwind")
                alive[i, stop:t + (event != b"entry")] = False
                stop = None
        if stop is not None:
            alive[i, stop:] = False
    return alive, scheduled


def rights(src, accounts, n):
    """Entitlements are per slot and run continuously, including through rests."""
    calendar = read(src / "rights.json")
    mask = np.asarray(calendar["initial"], np.uint8)
    require(np.array_equal(mask, [a["rights_open"] for a in accounts]), "initial rights")
    res = np.zeros((len(accounts), n), np.uint8)
    res[:, 0] = mask
    for t, stock, lost, got in calendar["swaps"]:
        res[lost, t] |= 1 << stock
        res[got, t] |= 1 << stock
    np.bitwise_xor.accumulate(res, axis=1, out=res)
    require(np.array_equal(res[:, -1], [a["rights_close"] for a in accounts]), "closing rights")
    for i, a in enumerate(accounts):
        # Tick zero has an observation but no payout.
        counts = np.bincount(res[i, 1:], minlength=32)
        require([int(counts[(np.arange(32) & (1 << j)) != 0].sum()) for j in range(5)]
                == a["eligible_ticks"], "rights schedule")
    return res


def opportunities(row, selected, ids, times, eligibility, lut, sold, buy, demand,
                  restored, restored_end):
    """Count decision opportunities; a resting order can still fill while away."""
    i = np.flatnonzero(selected)
    slots = ids[i]
    at, end = row["observed"], row["cut"]
    live, scheduled = times
    same = lut[at+1:end+1, slots].T == i[:, None]
    planned = (scheduled[slots, at+1:end+1] & same).any(axis=1)
    good = live[slots, at+1:end+1] & same
    active = good.sum(axis=1)
    right = (eligibility[slots, at] & (1 << (int(row["stock"][1:]) - 1))) != 0
    absent = active == 0
    no_buy = buy[i] == 0
    ordered = demand[i] > 0
    require(not (absent & ordered).any(), "new order without active window")
    return dict(
        absent=int(absent.sum()), absent_no_buy=int((absent & no_buy).sum()),
        present_no_buy=int((~absent & no_buy).sum()),
        off_clock_no_buy=int((~planned & no_buy).sum()),
        frozen_no_buy=int((absent & planned & no_buy).sum()),
        bought_then_nonpositive_net=int((~no_buy & (restored_end[i] == 0)).sum()),
        returned_still_half=int((~no_buy & (2 * restored_end[i] >= sold[i])).sum()),
        eligible_active=int((~absent & right).sum()),
        eligible_bought=int((~absent & right & ~no_buy).sum()),
        ineligible_active=int((~absent & ~right).sum()),
        ineligible_bought=int((~absent & ~right & ~no_buy).sum()),
        had_time_no_fills=int((~absent & ordered & no_buy).sum()),
        five_chances=int((active >= 5).sum()), five_chances_no_buy=int(((active >= 5) & no_buy).sum()),
        active_sold=int(sold[i[~absent]].sum()), active_give=int(restored[i[~absent]].sum()),
    )
