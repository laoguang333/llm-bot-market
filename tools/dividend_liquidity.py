"""Reconcile the optional book-change ledger to the sealed V4 market.

All arrays are offline. Events carry the *resting* side, so the sign of
the aggressor on a fill is reversed. Prices and touch changes are cents.
"""
import hashlib
import json
import mmap
import re
from pathlib import Path

import numpy as np

if __package__:
    from .dividend_five_check import FUND_NAMES, read, require
    from .dividend_macd_tape import BAR, DAY, NAMES, ROW
else:
    from dividend_five_check import FUND_NAMES, read, require
    from dividend_macd_tape import BAR, DAY, NAMES, ROW

ROOT = Path("runs/dividend-lab/intent")
EVENT = np.dtype([
    ("tick", "<u4"), ("actor", "<u4"), ("signed", "<i8"), ("price", "<u4"),
    ("before", "<u4"), ("after", "<u4"), ("age0", "<u2"), ("age1", "u1"),
    ("kind", "u1"),
])
POST, CANCEL, PULL, HIT = range(4)
# Two-sided quantities are shares. 'move' is the magnitude of a change
# in the same best quote, when that side stays nonempty. Attribute the
# quote change to the action, never infer the change from an order size.
METRICS = (
    "buy", "sell", "rest_buy", "rest_sell",
    "post_bid", "post_ask", "cancel_bid", "cancel_ask", "pull_bid", "pull_ask",
    "lift", "hit", "raise_bid", "lower_ask", "lose_bid", "lose_ask",
    "empty_bid", "empty_ask",
)
ENTRIES = re.compile(
    rb'\{"tick":(\d+),"account":(\d+),"group":"([^"]+)","generation":(\d+),"kind":"entry"'
)


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def roles(src, by_person=False):
    """Map account and time to the incumbent, not the final or initial occupant."""
    summary = read(src / "summary.json")
    groups = tuple(summary["population"]["role_order"]) + ("oracle", "chart") + FUND_NAMES
    with (src / "accounts.jsonl").open("rb") as f:
        accounts = [json.loads(line) for line in f]
    require([a["id"] for a in accounts] == list(range(len(accounts))), "account order")
    initial = np.array([groups.index(a["group"]) for a in accounts], dtype=np.uint8)
    n = summary["ticks"]
    by_account = [[] for _ in accounts]
    with (src / "roster.json").open("rb") as f, mmap.mmap(
        f.fileno(), 0, access=mmap.ACCESS_READ
    ) as mm:
        for m in ENTRIES.finditer(mm):
            history = by_account[int(m[2])]
            require(int(m[4]) == len(history) + 1, "skipped generation")
            history.append((int(m[1]), groups.index(m[3].decode())))
        require(sum(map(len, by_account)) == len(re.findall(rb'"kind":"entry"', mm)), "entries")
    people = [groups[i] for i in initial]
    lut = np.empty((n, len(accounts)), np.uint16 if by_person else np.uint8)
    lut[:] = np.arange(len(accounts)) if by_person else initial
    for k, changes in enumerate(by_account):
        for j, (t, role) in enumerate(changes):
            end = changes[j + 1][0] if j + 1 < len(changes) else n
            require(0 <= t < end, "roster order")
            if by_person:
                lut[t:end, k] = len(people)
                people.append(groups[role])
            else:
                lut[t:end, k] = role
        if policy := accounts[k].get("policy"):
            require((people if by_person else groups)[lut[-1, k]] == policy["style"],
                    f"final strategy {k}")
    return (tuple(people) if by_person else groups), lut


def stock_rows(src, n):
    """Independent denominators and net flows from the original simulation."""
    with (src / "bars.json").open("rb") as f, mmap.mmap(
        f.fileno(), 0, access=mmap.ACCESS_READ
    ) as mm:
        rows = ROW.finditer(mm)
        for stock in NAMES:
            data = []
            for j in range(n):
                b = json.loads(next(rows)[0])
                require(b["end"] == (j + 1) * BAR - 1, "time order")
                data.append([b["trades"], b["volume"], b["turnover_cents"]]
                            + b["net_roles"] + [b["net_oracle"], b["net_chart"]]
                            + b.get("net_funds", [0, 0, 0]))
            yield stock, np.asarray(data, dtype=np.int64)
        require(next(rows, None) is None, "extra bars")


def aggregate(events, makers, lut, width, chunk=800_000):
    """Bounded working set. Each event is consumed exactly once in file order."""
    n = len(lut) // BAR
    out = {k: np.zeros((n, width), np.int32) for k in METRICS}
    receipts = np.zeros((n, 3), np.int64)
    taken = 0
    previous = 0
    for i in range(0, len(events), chunk):
        a = events[i:i + chunk]
        t, q, kind = a["tick"], a["signed"], a["kind"]
        require(previous <= t[0] and np.all(t[1:] >= t[:-1]), "event order")
        previous = t[-1]
        require(t[-1] < len(lut) and kind.max() <= HIT and np.all(q != 0), "bad book event")
        start, end = int(t[0]) // BAR, int(t[-1]) // BAR + 1
        bar = (t // BAR - start).astype(np.int64)
        index = bar * width + lut[t, a["actor"]]
        size = (end - start) * width
        qty = np.abs(q)

        def put(key, bins, weight=None):
            counts = np.bincount(bins, weight, minlength=size)
            require(counts.max() < 2**30, "size overflow")
            out[key][start:end] += counts.reshape(-1, width).astype(np.int32)

        bid = q > 0
        fill = kind == HIT
        bt = bar[fill]
        passive = makers[taken:taken + len(bt)]
        taken += len(bt)
        require(len(passive) == len(bt), "missing passive account")
        passive_key = bt * width + lut[t[fill], passive]
        side = bid[fill]
        put("buy", index[fill & ~bid], qty[fill & ~bid])
        put("sell", index[fill & bid], qty[fill & bid])
        put("rest_buy", passive_key[side], qty[fill][side])
        put("rest_sell", passive_key[~side], qty[fill][~side])
        for k, w in enumerate((None, qty[fill], qty[fill] * a["price"][fill])):
            receipts[start:end, k] += np.bincount(bt, w, minlength=end-start).astype(np.int64)

        before, after = a["before"], a["after"]
        move = after.astype(np.int64) - before
        live = (before > 0) & (after > 0) & (after != before)
        withdraw = (kind == CANCEL) | (kind == PULL)
        for side, suffix, hit_key, post_key, cancel_key in (
            (bid, "bid", "hit", "raise_bid", "lose_bid"),
            (~bid, "ask", "lift", "lower_ask", "lose_ask"),
        ):
            for code, label in enumerate(("post", "cancel", "pull")):
                mask = side & (kind == code)
                put(f"{label}_{suffix}", index[mask], qty[mask])
            for action, key in ((fill, hit_key), (kind == POST, post_key), (withdraw, cancel_key)):
                mask = side & action & live
                put(key, index[mask], np.abs(move[mask]))
            put(f"empty_{suffix}", index[side & (after == 0)])
    require(taken == len(makers), "extra passive accounts")
    return out, receipts


def reconcile(data, receipts, expected):
    require(np.array_equal(receipts, expected[:, :3]), "trade count/volume/turnover")
    buy = data["buy"] + data["rest_buy"]
    sell = data["sell"] + data["rest_sell"]
    require(np.array_equal(buy.sum(axis=1), receipts[:, 1]), "buys")
    require(np.array_equal(sell.sum(axis=1), receipts[:, 1]), "sales")
    actual = buy - sell
    mismatch = np.argwhere(actual != expected[:, 3:])
    require(not len(mismatch), f"strategy net mismatch at [bar, role] {mismatch[:4]}")


def build(root=ROOT):
    official, folder = root / "official", root / "formation"
    replay = folder / "replay"
    summary = read(replay / "summary.json")
    audit = summary["liquidity_audit"]
    require(summary["seed"] == 569999045 and summary["ticks"] == 500 * DAY
            and audit["format"] == 1 and len(audit["counts"]) == len(NAMES), "V4 audit")
    hashes = read(root / "verification.json")["fingerprints"]
    for name in ("bars.json", "accounts.jsonl", "sessions.json", "fund_days.json", "roster.json"):
        digest = sha(official / name)
        if name != "roster.json":
            require(digest == hashes[f"runs/dividend-lab/intent/official/{name}"], f"sealed {name}")
        require(sha(replay / name) == digest, f"replay differs from original {name}")
    groups, lut = roles(official)
    for (s, expected), counts in zip(stock_rows(official, len(lut) // BAR), audit["counts"]):
        ev = np.memmap(replay / f"events-{s}.bin", dtype=EVENT, mode="r")
        makers = np.memmap(replay / f"makers-{s}.bin", dtype="<u4", mode="r")
        require(counts == {"events": len(ev), "fills": len(makers)}, "incomplete files")
        data, receipts = aggregate(ev, makers, lut, len(groups))
        reconcile(data, receipts, expected)
        np.savez_compressed(folder / f"{s}.npz", **data, groups=groups)
        print(s, len(ev), "events,", len(makers), "fills reconciled", flush=True)


if __name__ == "__main__":
    build()
