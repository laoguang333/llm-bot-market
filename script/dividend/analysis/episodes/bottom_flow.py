"""Attribute two matched bottoms to actual traders, using existing audit tapes only."""

import csv
import json
import mmap
from collections import Counter, defaultdict


from script.dividend.analysis.formation import Prints
from script.dividend.analysis.liquidity import ENTRIES, ROOT, require
from script.dividend.analysis.reentry import holdings
from script.dividend.experiment.sell.cascade import audit_positions, inventory
from script.dividend.analysis.episodes.s1_centers import FOLDER, OPEN0, ROT, SIZE, TRACE
from script.dividend.analysis.episodes.s1_episode import DEST
from script.dividend.analysis.episodes.s1_evolution import participants, paths, roster
from script.dividend.experiment.sell.results import save_csv


def original(start, at, end):
    src = ROOT / "formation/replay"
    tape = Prints(src, "S2", None, None)
    with (src / "accounts.jsonl").open("rb") as f:
        accounts = list(map(json.loads, f))
    people = {a["id"]: (a["group"], a["id"], 0) for a in accounts}
    with (src / "roster.json").open("rb") as f, mmap.mmap(
        f.fileno(), 0, access=mmap.ACCESS_READ
    ) as mm:
        changes = [(int(m[1]), int(m[2]), m[3].decode(), int(m[4])) for m in ENTRIES.finditer(mm)]
    changes.sort()
    i = 0
    trades = []
    for e, maker in zip(*tape.leg(start + 1, end), strict=True):
        t = int(e["tick"])
        while i < len(changes) and changes[i][0] <= t:
            _, slot, role, gen = changes[i]
            people[slot] = (role, slot, gen)
            i += 1
        trades.append((t, -int(e["signed"]), people[int(e["actor"])], people[int(maker)]))
    return trades, holdings(tape, accounts, 1, [at])[at]


def branch(start, at, end):
    row = paths(FOLDER, restart=True)[ROT]
    roles, gens, _ = roster(SIZE)
    audit_positions(row, SIZE)
    trades = []
    for t, q, a, b in participants(row, roles, gens, SIZE):
        wall = t - TRACE + OPEN0
        if start < wall <= end:
            trades.append((wall, q, a, b))
    early, _ = split(trades, at)
    late, _ = split(trades, at + 35)
    require({p for p in early if early[p] > 0} == {p for p in late if late[p] > 0},
            "different S1 cohorts at +170 and +205")
    return trades, inventory(row, TRACE + at - OPEN0)


def split(trades, at):
    before = Counter()
    after = defaultdict(Counter)
    for t, q, a, b in trades:
        for p, n, active in ((a, q, True), (b, -q, False)):
            if p[0] != "rotation":
                continue
            if t <= at:
                before[p] += n
            else:
                side = "buy" if n > 0 else "sell"
                after[p][side] += abs(n)
                if active:
                    after[p]["active_" + side] += abs(n)
    return before, after


def label(p, before):
    if p not in before:
        return "new"
    return "buyers" if before[p] > 0 else "sellers" if before[p] < 0 else "flat"


def analyze(stock, bars, trades, shares, at):
    before, after = split(trades, at)
    _, first = split([trade for trade in trades if trade[0] <= at + 15], at)
    ledger = defaultdict(Counter)
    for t, q, a, b in trades:
        c = ledger[t + (4 - t % 5)]
        c["volume"] += abs(q)
        c["active"] += q
        for p, n in ((a, q), (b, -q)):
            if p[0] == "rotation":
                c["rotation"] += n
                if t > at:
                    k = label(p, before)
                    c[k] += n
                    if k == "buyers":
                        c["buy" if n > 0 else "sell"] += abs(n)
                        if p == a:
                            c["active_buy" if n > 0 else "active_sell"] += abs(n)
    series = []
    for bar in bars:
        t = int(bar["tick"])
        c = ledger[t]
        require(all(c[k] == int(bar[k]) for k in ("rotation", "volume")), f"{stock} bar {t}")
        if t > at:
            series.append(dict(stock=stock, offset=t-at, close=bar["close"], **{
                k: c[k] for k in ("volume", "active", "rotation", "buyers", "sellers", "flat",
                                  "new", "buy", "sell", "active_buy", "active_sell")
            }))
    rights = json.loads((ROOT / "official/rights.json").read_bytes())
    s = int(stock[1]) - 1
    eligible = {i for i, mask in enumerate(rights["initial"]) if mask & (1 << s)}
    changed = set()
    for t, j, lost, got in rights["swaps"]:
        if j != s:
            continue
        if t <= at:
            eligible.remove(lost)
            eligible.add(got)
        elif t <= at + 200:
            changed.update((lost, got))
    people = []
    for p in sorted(before.keys() | after.keys()):
        _, slot, gen = p
        c = after[p]
        people.append(dict(stock=stock, slot=slot, generation=gen, cohort=label(p, before),
                           shares=int(shares[slot]), initial_net=before[p], eligible=int(slot in eligible),
                           changed=int(slot in changed),
                           first15=first[p]["buy"] - first[p]["sell"], net=c["buy"]-c["sell"],
                           **{k: c[k] for k in ("buy", "sell", "active_buy", "active_sell")}))
    return series, people


def main():
    with (DEST / "bottom-bars.csv").open(encoding="utf-8") as f:
        bars = list(csv.DictReader(f))
    series, people = [], []
    for stock, reader, expected in (("S1", branch, (1083, 4625, 2017)), ("S2", original, (1650, -2066, -1171))):
        data = [b for b in bars if b["stock"] == stock]
        start, at = (int(next(b["tick"] for b in data if b["pivot"] == k)) for k in "at")
        z, p = analyze(stock, [b for b in data if int(b["tick"]) > start],
                       *reader(start, at, at + 200), at)
        totals = sum(r["initial_net"] for r in p), sum(r["net"] for r in p), sum(r["buyers"] for r in z)
        require(len(z) == 40 and totals == expected, f"{stock} cohort totals {totals}")
        series.extend(z)
        people.extend(p)
        print(stock, totals)
    save_csv(DEST / "bottom-flow.csv", series)
    save_csv(DEST / "bottom-traders.csv", people)


if __name__ == "__main__":
    main()
