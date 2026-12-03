"""Audit v13 market fills, equipment in actual play and the cost of a 20-piece basket."""
import argparse
import csv
import json
import os
from collections import Counter
from pathlib import Path
from statistics import median

from study_beast_progression import rows
from study_beast_units import KINDS, median as weighted_median


def seek_tick(stream, start, tick_of):
    """Seek a sorted log to just before its first qualifying record."""
    first = stream.tell()
    high = stream.seek(0, 2)
    low = first
    while high - low > 65536:
        mid = (low + high) // 2
        stream.seek(mid - 1)
        stream.readline()
        line = stream.readline()
        if line and tick_of(line) < start:
            low = stream.tell()
        else:
            high = mid
    stream.seek(low)


def late_seats(directory, start):
    levels = Counter()
    entrants = set()
    with (directory / "events.jsonl").open("rb") as stream:
        seek_tick(stream, start, lambda line: json.loads(line)["tick"])
        for line in stream:
            if b'"event":"open"' not in line:
                continue
            event = json.loads(line)
            if event["tick"] >= start:
                for account, gear in event["players"]:
                    levels[gear["level"] if gear else -1] += 1
                    entrants.add(account)
    return levels, len(entrants)


def summarize(directory, tail):
    summary = json.loads((directory / "summary.json").read_bytes())
    cfg = summary["config"]
    ticks, lock = cfg["ticks"], cfg["lock_ticks"]
    start = max(ticks - tail, 0)
    base = {f"{kind}-L0-D8": kind for kind in KINDS}
    ledger = summary["ledger"]
    assert cfg["championship"]["base_market"] and ledger["audits"] == ticks + 2
    assert ledger["staked_cents"] == ledger["distributed_stakes"]
    assert ledger["produced_units"] == ledger["extracted_units"]
    accounts = list(rows(directory, "accounts.csv"))
    highest = [0] * cfg["players"]
    values = Counter()
    for row in rows(directory, "holdings.csv"):
        account, sku = int(row["account"]), row["asset"]
        highest[account] = max(highest[account], int(sku.split("-")[1][1:]))
        value = int(row["value_cents"])
        assert sku in base or value == 0
        values[account] += value
    for row in rows(directory, "permanent.csv"):
        a = int(row["account"])
        highest[a] = max(highest[a], int(row["level"]))
    assert all(int(a["assets_cents"]) == int(a["cash_cents"]) + values[int(a["account"])] for a in accounts)
    assert sum(int(a["cash_cents"]) for a in accounts) + summary["treasury_cents"] == (
        summary["initial_cash_with_treasury_cents"] + ledger["minted_cash_cents"])
    # The exchange writes one end-of-tick row for every book ever opened.
    snapshots = {kind: {} for kind in KINDS}
    for row in rows(directory, "books.csv"):
        kind = base[row["asset"]]
        tick = int(row["tick"])
        if tick >= start:
            snapshots[kind][tick] = (int(row["buy20_max_fee_cents"] or 0),
                                      int(row["bid_qty"]), int(row["ask_qty"]))
    levels, participants = late_seats(directory, start)
    prices = {k: Counter() for k in KINDS}
    with (directory / "trades.csv").open("rb") as stream:
        header = stream.readline().decode().strip().split(",")
        seek_tick(stream, start, lambda line: int(line.split(b",", 1)[0]))
        for row in csv.DictReader((line.decode() for line in stream), fieldnames=header):
            if int(row["tick"]) >= start:
                prices[base[row["asset"]]][int(row["price_cents"])] += int(row["qty"])
    kind_stats = {}
    moves = []
    for kind, tape in prices.items():
        book = snapshots[kind]
        pairs = [(cost, book[t + lock][0]) for t, (cost, _, _) in book.items()
                 if cost and t + lock in book and book[t + lock][0]]
        changes = [(later - now) / now for now, later in pairs]
        moves.extend(changes)
        kind_stats[kind] = dict(
            median_cents=weighted_median(tape), units=tape.total(),
            penny_units=sum(q for p, q in tape.items() if p <= 5),
            two_sided=sum(bool(b and a) for _, b, a in book.values()),
            buy20_available=sum(bool(c) for c, _, _ in book.values()),
            snapshots=ticks-start, paired=len(pairs),
            paired_buy20_median_cents=median(a for a, _ in pairs) if pairs else None,
            wait_change_median=median(changes) if pairs else None,
        )
    projects = [r for r in rows(directory, "routes.csv") if r["policy"] == "project"]
    quotes = {k: v for k, v in summary["adaptive_quotes"].items() if k != "gear_examples"}
    return dict(seed=cfg["seed"], accounts=len(accounts), ticks=ticks, tail=ticks-start,
                tables=ledger["tables"], trades=summary["trades"], audits=ledger["audits"],
                highest_median=median(highest), highest_p10=sorted(highest)[(len(highest)-1)//10],
                highest_p90=sorted(highest)[9*(len(highest)-1)//10], highest_max=max(highest),
                terminal_levels=dict(sorted(Counter(highest).items())),
                late_seat_median=weighted_median(levels), late_seats=levels.total(),
                late_seat_levels=dict(sorted(levels.items())),
                late_players=participants, late_L15_plus=sum(n for l,n in levels.items() if l>=15),
                project_consumed=sum(int(r["used_base"]) for r in projects),
                project_fielded=sum(int(r["fielded"]) for r in projects),
                project_players_fielded=sum(int(r["fielded"]) > 0 for r in projects),
                paired=len(moves), wait_cheaper=sum(m < 0 for m in moves),
                wait_dearer=sum(m > 0 for m in moves), median_wait_change=median(moves) if moves else None,
                quotes=quotes, kinds=kind_stats)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("seasons", type=Path, nargs="+")
    parser.add_argument("--tail", type=int, default=600)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.tail < 1:
        parser.error("--tail must be positive")
    if os.name == "nt":
        from build_release import windows_build_budget
        windows_build_budget()
    data = {d.name: summarize(d, args.tail) for d in args.seasons}
    report = json.dumps(data, ensure_ascii=False, indent=2)
    if args.out:
        args.out.write_text(report + "\n", encoding="utf-8")
    else:
        print(report)


if __name__ == "__main__":
    main()
