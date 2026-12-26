"""Follow actual shares from the anchor and verify one-tick market histories."""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from dividend_lab import DEFAULT, digest
from dividend_pressure import FORKS, Market, forks, jobs, validate_run
from dividend_pressure_metrics import UNIVERSE, first, locked, prices, time_at
from dividend_reversal_report import write_csv
from dividend_reversals import ECONOMIC, batch, check_files
from dividend_turn_metrics import require
from dividend_windows import read


@dataclass(frozen=True)
class Inspection(Market):
    def args(self):
        return [*super().args(), "--inspect-stock", f"S{self.selected + 1}"]

    @property
    def files(self):
        return (*super().files, "inspection.json")


def replay_list(root, plan):
    """All cost forks, and the first strict high A per fast or slow market."""
    source = FORKS[plan]
    for name in (source, plan):
        manifest = read(root / name / "manifest.json")
        markets = (
            jobs(name) if name == source else forks(root, manifest["binary"], plan)
        )
        for m in markets:
            if m.arm not in ("unlock", "premium", "breakout", "rotate"):
                continue
            check_files(root / name, manifest, m)
            stock = m.selected
            if m.arm in ("breakout", "rotate"):
                bars = read(root / name / m.name / "bars.json")["bars"]
                candidates = [
                    (hit[0], s) for s in UNIVERSE if (hit := first(prices(bars[s])))
                ]
                if not candidates:
                    continue
                stock = min(candidates)[1]
            yield (
                Inspection(**(vars(m) | {"selected": stock})),
                manifest["runs"][m.name]["hashes"],
            )


def check_timeline(bars, log, timeline):
    require(len(timeline) == len(bars) * 5, "tick coverage")
    for i, (b, r) in enumerate(zip(bars, log, strict=True)):
        group = timeline[i * 5 : i * 5 + 5]
        for event in group:
            updates = event["moves"]
            require(bool(event["volume"]) == bool(updates), "no recorded opening trade")
            hi, lo = 0, 10**18
            for m in updates:
                p = m["price"]
                require((p > hi or p < lo) and p > 0, "invalid intratick extreme")
                require(
                    not m["chase"] or (m["buyer"] == 7 and not m["ambiguous"]),
                    "chase tag",
                )
                require(
                    not m["fast"] or (m["seller"] == 7 and not m["buy_taker"]),
                    "exit tag",
                )
                hi = max(hi, p)
                lo = min(lo, p)
            if updates:
                require(
                    (event["open"], event["low"], event["high"])
                    == (updates[0]["price"], lo, hi),
                    "extremes differ",
                )
        prints = [t for t in group if t["volume"]]
        prices5 = (
            [
                prints[0]["open"],
                max(t["high"] for t in prints),
                min(t["low"] for t in prints),
                prints[-1]["close"],
            ]
            if prints
            else [None] * 4
        )
        require(
            prices5 == [b[k] for k in ("open", "high", "low", "close")],
            "OHLC differs from tape",
        )
        for key in ("release_filled", "chase_passive", "chase_filled", "sprint_filled"):
            require(sum(t[key] for t in group) == r[key], "tagged tick amount")
        require(
            sum(t["cents"] for t in group) == b["turnover_cents"]
            and sum(t["volume"] for t in group) == b["volume"]
            and sum(t["sell_taker"] for t in group) == b["volume"] - r["buy_taker"],
            "tick turnover",
        )
        group_net = [sum(t["net"][k] for t in group) for k in range(10)]
        group_net[6] += group_net[9]
        require(
            group_net[:8] == b["net_slots"]
            and group_net[8]
            == b["net_chart"] + b["net_oracle"] + sum(b.get("net_funds", ()))
            and all(sum(t["net"]) == 0 for t in group),
            "tick inventory",
        )


def episodes(data, log):
    events = {}
    offers = set()
    quarters = [[0, 0, 0, 0, 0] for _ in log]
    for row in data["episodes"]:
        key = (row["id"], row["since"])
        t = row["tick"]
        n = row["qty"]
        p = row["cost"]
        kind = row["event"]
        q = quarters[t // 5]
        require(
            p > 0 and n > 0 and row["since"] + 40 <= t, "invalid delayed qualification"
        )
        if kind == "qualified":
            require(key not in events, "duplicate lot")
            events[key] = {
                "start": t,
                "end": None,
                "reason": None,
                "cost": p,
                "qty": n,
                "sold": 0,
                "sales": [],
            }
            q[0] += n
            q[2] += n * p
        else:
            r = events[key]
            require(r["cost"] == p and r["start"] <= t, "historical cost changed")
            if kind == "offer":
                require(
                    r["reason"] == "recovered" and t >= r["end"] and n <= r["qty"],
                    "offer before recovery",
                )
                offers.add((key, t))
            else:
                require(
                    kind in ("risk", "expired", "recovered")
                    and r["end"] is None
                    and n == r["qty"],
                    "unmatched closure",
                )
                r.update(end=t, reason=kind)
                q[1] += n
                q[2] -= n * p
                q[3] += n * int(kind == "recovered")
    for sale in data["sales"]:
        key = sale["id"], sale["since"]
        t = sale["tick"]
        n = sale["qty"]
        event = events[key]
        surplus = (sale["price"] - event["cost"]) * n - sale["fee"]
        event["sold"] += n
        require(
            (key, t) in offers and surplus >= 0 and event["sold"] <= event["qty"],
            "unbacked relief fill",
        )
        event["sales"].append((t, n, surplus))
        quarters[t // 5][4] += n
    for row, counters in zip(log, quarters, strict=True):
        require(
            [
                row[k]
                for k in (
                    "qualified",
                    "unqualified",
                    "qualified_basis_delta",
                    "recovered",
                    "release_filled",
                )
            ]
            == counters,
            "cost counters differ",
        )
    return events


def shares_at(events, t):
    return {
        k: (v["qty"], v["cost"])
        for k, v in events.items()
        if v["start"] <= t and (v["end"] is None or v["end"] > t)
    }


def inventory(data, log, m):
    t = m.release_from - 1
    pools = episodes(data, log)
    old = shares_at(pools, t)
    reference, avg = locked(log)[t // 20]
    require(
        sum(n for n, p in old.values()) == reference
        and sum(n * p for n, p in old.values()) / reference == avg,
        "anchor pool mismatch",
    )
    bins = defaultdict(lambda: defaultdict(int))
    for k, (n, p) in old.items():
        d = bins[p]
        d["held"] += n
        d["accounts"] += 1
        d["age_qty"] += n * (t - k[1])
        r = pools[k]
        if r["end"] is not None and r["end"] <= t + 200:
            d[r["reason"]] += n
        for tick, shares, surplus in r["sales"]:
            require(tick > t, "sale of already released pool")
            if tick <= t + 200:
                d["sold"] += shares
                d["near"] += shares * int(100 * surplus <= p * shares)
                d["early"] += shares * int(tick <= t + 40)
                d["delay_qty"] += shares * (tick - t)
    total = sum(x["release_filled"] for x in data["timeline"][t + 1 : t + 201])
    fields = (
        "accounts",
        "held",
        "age_qty",
        "risk",
        "expired",
        "recovered",
        "sold",
        "early",
        "near",
        "delay_qty",
    )
    rows = [{"cents": p, **{k: d[k] for k in fields}} for p, d in sorted(bins.items())]
    sums = {k: sum(row[k] for row in rows) for k in fields}
    require(
        sums["sold"] <= sums["recovered"] <= reference and sums["sold"] <= total,
        "recovered inventory",
    )
    return (
        old,
        rows,
        {
            "basis_cents": avg,
            "tick": t,
            **sums,
            "all_sales": total,
            "new_sales": total - sums["sold"],
        },
    )


def records(stream, start, end, up):
    """Attribute each incremental cent beyond the prior record only once."""
    start_price = next(t["close"] for t in reversed(stream[:start]) if t["volume"])
    water = start_price
    for t in range(start, end + 1):
        for event in stream[t]["moves"]:
            p = event["price"]
            step = (p - water) if up else (water - p)
            if step > 0:
                yield {"tick": t, "prior": water, "step": step, **event}
                water = p


def changes(data, bar):
    i = first(prices(bar))[0]
    end = time_at(i)
    stream = data["timeline"]
    for name, start, last, up in (
        ("surge", end - 59, end, True),
        ("fall40", end + 1, end + 40, False),
        ("fall100", end + 1, end + 100, False),
    ):
        points = list(records(stream, start, last, up))
        before = next(t["close"] for t in reversed(stream[:start]) if t["volume"])
        extremum = (max if up else min)(
            [before]
            + [
                t["high" if up else "low"]
                for t in stream[start : last + 1]
                if t["volume"]
            ]
        )

        def total(test, points=points):
            return sum(p["step"] for p in points if test(p))

        cents = total(lambda p: True)
        require(cents == abs(before - extremum), "record attribution does not balance")
        yield {
            "phase": name,
            "peak_tick": end,
            "start": start,
            "end": last,
            "prior_close": before,
            "extreme": extremum,
            "records": len(points),
            "cents": cents,
            "taker_chase": total(lambda p: p["chase"] and p["buy_taker"]),
            "maker_chase": total(lambda p: p["chase"] and not p["buy_taker"]),
            "ambiguous": total(lambda p: p["ambiguous"]),
            "sell_taker": total(lambda p: not p["buy_taker"]),
            "fast": total(lambda p: p["fast"]),
            "trend_seller": total(lambda p: p["seller"] == 4),
            "earn_seller": total(lambda p: p["seller"] < 4),
            "earn_buyer": total(lambda p: p["buyer"] < 4),
            "trend_buyer": total(lambda p: p["buyer"] == 4),
            "maker_buyer": total(lambda p: p["buyer"] == 9),
            "spread_buyer": total(lambda p: p["buyer"] == 6),
            "flow_buyer": total(lambda p: p["buyer"] == 7),
            "seat_buyer": total(lambda p: p["buyer"] == 8),
            "fade_buyer": total(lambda p: p["buyer"] == 5),
            "flow_seller": total(lambda p: p["seller"] == 7),
            "maker_seller": total(lambda p: p["seller"] == 9),
            "fade_seller": total(lambda p: p["seller"] == 5),
            "spread_seller": total(lambda p: p["seller"] == 6),
            "seat_seller": total(lambda p: p["seller"] == 8),
        }


def crest(data, bar):
    end = time_at(first(prices(bar))[0])
    stream = data["timeline"]
    left = end - 39
    right = end + 20
    high = max(
        (i for i in range(left, right + 1) if stream[i]["volume"]),
        key=lambda j: stream[j]["high"],
    )
    at = stream[high]["high"]
    for offset in (-20, -10, -5, 0, 5, 10, 20, 40, 80):
        tick = high + offset
        if tick >= len(stream):
            continue
        r = stream[tick]
        yield {
            "vwap_peak_end": end,
            "tick_high": high,
            "high_cents": at,
            "offset": offset,
            "tick": tick,
            **{k: v for k, v in r.items() if k not in ("net", "moves")},
            "income": sum(r["net"][:4]),
            "trend": r["net"][4],
            "fade": r["net"][5],
            "flow": r["net"][7],
        }


def collect(out, name, ms, expected):
    manifest = read(out / name / "manifest.json")
    require(
        manifest["jobs"] == list(expected) == list(manifest["runs"]), "inspection set"
    )
    tables = defaultdict(list)
    initial = {}
    for m in ms:
        check_files(out / name, manifest, m)
        folder = out / name / m.name
        hashes = manifest["runs"][m.name]["hashes"]
        for k in (*ECONOMIC, "flows.json", "pressure.json"):
            require(
                hashes[k] == expected[m.name][k], "additional observer changed " + k
            )
        log = read(folder / "pressure.json")[m.selected]
        bar = read(folder / "bars.json")["bars"][m.selected]
        data = read(folder / "inspection.json")
        require(data["stock"] == m.selected + 1, "stock changed")
        check_timeline(bar, log, data["timeline"])
        label = {"seed": m.seed, "arm": m.arm, "stock": m.selected + 1}
        if m.arm in ("breakout", "rotate"):
            for row in changes(data, bar):
                tables["records"].append({**label, **row})
            for row in crest(data, bar):
                tables["tops"].append({**label, **row})
        else:
            old, rows, stats = inventory(data, log, m)
            require(
                initial.setdefault(m.seed, old) == old,
                "forks have different starting shares",
            )
            tables["pools"].append({**label, **stats})
            for row in rows:
                tables["bins"].append({**label, **row})
    for key, values in tables.items():
        write_csv(out / name / (key + ".csv"), values)
    print("verified", len(ms), "single-stock replays")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--runs", required=True, type=Path)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--plan", choices=list(FORKS), required=True)
    p.add_argument("--exe", type=Path, default=DEFAULT)
    p.add_argument("--workers", type=int, default=1)
    p.add_argument("--verify", action="store_true")
    a = p.parse_args()
    pairs = list(replay_list(a.runs, a.plan))
    required = {m.name: hashes for m, hashes in pairs}
    runs = [m for m, _ in pairs]
    if not a.verify:
        exe = a.exe.resolve(strict=True)
        batch(
            a.out.resolve(),
            a.plan,
            runs,
            a.workers,
            exe,
            digest(exe),
            validate_run,
            None,
        )
    collect(a.out, a.plan, runs, required)


if __name__ == "__main__":
    main()
