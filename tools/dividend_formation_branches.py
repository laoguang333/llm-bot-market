"""Verify the unchanged prefix and compare V4 intervention windows.

Prices in cents. Keep the original deadline and first attack fixed. Also
run the normal recognition rule again, since the new attack can move,
grow out of scale, or fail to exist by the deadline.
"""
import csv
import json
import mmap
import re

import numpy as np

if __package__:
    from .dividend_five_check import read, require
    from .dividend_formation import rotation_cases
    from .dividend_liquidity import ENTRIES, EVENT, HIT, ROOT
    from .dividend_macd import evidence, pairs, signed_indicators
    from .dividend_macd_tape import BAR, NAMES, ROW
else:
    from dividend_five_check import read, require
    from dividend_formation import rotation_cases
    from dividend_liquidity import ENTRIES, EVENT, HIT, ROOT
    from dividend_macd import evidence, pairs, signed_indicators
    from dividend_macd_tape import BAR, NAMES, ROW

# Folder -> stock, end of the original high candle, order class, addressees.
TWO = "fund_tide,fund_south"
EXPERIMENTS = {
    "s1-rest": ("S1", 433964, "no-post-buy", TWO),
    "s3-rest": ("S3", 40444, "no-post-sell", "rotation"),
    "s3-cross": ("S3", 40444, "no-cross-sell", "rotation"),
    "s5-rest": ("S5", 511224, "no-post-sell", TWO),
    "s5-cross": ("S5", 511224, "no-cross-sell", TWO),
    "s5-pairs": ("S5", 511224, "no-cross-buy", "pairs"),
}


def pos_pattern(end):
    # Prefix runs can serialize object members in lexical order.
    return re.compile(rb'\{(?:"close":(?:null|\d+),)?"end":' + str(end).encode() + rb'(?=[,}])')


def starts(mm):
    offsets = [m.start() for m in pos_pattern(4).finditer(mm)]
    require(len(offsets) == len(NAMES), "stock count")
    return offsets


def prefix(mm, until):
    """Compare all fields on every completed bar of all five stocks."""
    require(until % BAR == 0, "unaligned start")
    result = []
    for pos in starts(mm):
        match = pos_pattern(until + BAR - 1).search(mm, pos)
        require(match is not None and match.start() > pos, "bad first changed bar")
        result.append((pos, match.start()))
    return result


def check_prefix(original, variant, until):
    for a, b in zip(prefix(original, until), prefix(variant, until)):
        x, y = original[slice(*a)], variant[slice(*b)]
        if x == y:
            continue
        # Compare equivalent JSON even if the serializer changed field order.
        items = re.compile(rb'\{[^{}]*\}')
        for p, q in zip(items.finditer(x), items.finditer(y), strict=True):
            left, right = json.loads(p[0]), json.loads(q[0])
            require(left == right, f"market changed before intervention at {left['end']}")


def check_book(folder, stock, variant, row, rule, desks, length):
    summary = read(variant / "summary.json")
    plan = summary["book_study"]
    start, end = int(row["pull"]) + 1, int(row["extreme"])
    require(summary["seed"] == 569999045 and summary["ticks"] == length
            and summary.get("calendar_ticks", length) == 600000
            and summary["funds"]["multiple"] == 30 and summary["funds"]["rotation"] == 0,
            "market settings")
    require(plan["stock"] == NAMES.index(stock) and plan["rules"] == [rule]
            and plan["groups"] == desks.split(",")
            and plan["first"] == start and plan["last"] == end
            and plan["end"] >= int(row["observed"]) and plan["start"] < start
            and plan["changed"] > 0 and start <= plan["first_change"] <= end, "intervention")
    b = read(variant / "book.json")
    require(b["plan"] == plan, "book plan")
    ev = np.memmap(folder / "replay" / f"events-{stock}.bin", dtype=EVENT, mode="r")
    lo, hi = ev["tick"].searchsorted(np.array([plan["start"], plan["first_change"]], "<u4"))
    before = [x for x in b["events"] if x["tick"] < plan["first_change"]]
    require(len(before) == hi - lo, "early book change")
    for x, y in zip(before, ev[lo:hi]):
        require((x["tick"], x["account"], x["qty"] if x["side"] == "Buy" else -x["qty"],
                 x["price"], x["before"], x["after"], x["kind"]) ==
                (y["tick"], y["actor"], y["signed"], y["price"], y["before"],
                 y["after"], ("post", "cancel", "pull", "hit")[y["kind"]]), "early change")
    return plan


def extract(mm, stock, row):
    """Read up to the original right fractal, excluding closed or empty bars."""
    idx = starts(mm)[NAMES.index(stock)]
    data, ticks = [], []
    limit = int(row["observed"])
    if mm[idx:idx+9] == b'{"close":':
        for match in re.compile(rb'\{[^{}]*\}').finditer(mm, idx):
            bar = json.loads(match[0])
            if bar["end"] > limit:
                break
            if bar["volume"]:
                data.append(tuple(bar[k] for k in ("open", "high", "low", "close", "volume")))
                ticks.append(bar["end"])
    for b in (() if ticks else ROW.finditer(mm, idx)):
        t = int(b[1])
        if t > limit:
            break
        if b[2] != b"null":
            data.append((b[2], b[3], b[4], b[5], b[7]))
            ticks.append(t)
    require(ticks[-1] == limit, "snapshot")
    return np.asarray(data, dtype=np.int64), np.asarray(ticks)


def compare(x, ticks, row):
    i, a, r, b, at = ticks.searchsorted(
        [int(row[k]) for k in ("start", "prior", "pull", "extreme", "observed")]
    )
    d = int(row["direction"])
    tip, base = (1, 2) if d == 1 else (2, 1)
    q = r + 1 + int(np.argmax(d * x[r+1:b+1, tip]))
    old, new = int(x[a, tip]), int(x[q, tip])
    signals = signed_indicators(x)
    result = dict(direction=d, old=old, price=new, tick=int(ticks[q]), broke=(new-old)*d > 0,
                  extreme=int(row["extreme"]), observed=int(row["observed"]),
                  close=int(x[b, 3]), extreme_close=int(d * np.max(d * x[r+1:b+1, 3])),
                  volume=int(x[r+1:b+1, 4].sum()), bars=int(b-r),
                  closes_beyond=int((d * (x[r+1:b+1, 3] - old) > 0).sum()),
                  reset=bool((d * x[r+1:q+1, base]).min() < d * x[r, base]))
    # Fixed-window diagnostics, including if the counterfactual price
    # is out of scale. Do not infer a divergence from a lower high.
    dif, dea, hist = signals[d]
    result.update(hist_at_tip=float(hist[b]), dif_at_tip=float(dif[b]), dea_at_tip=float(dea[b]),
                  peak_dif=float(dif[r+1:at+1].max()), peak_dea=float(dea[r+1:at+1].max()),
                  peak_hist=float(hist[r+1:at+1].max()))
    if result["broke"]:
        flags = evidence(x, signals, (i, a, r, q, at, d))
        result.update({k: flags[k] for k in ("wave", "h1", "h2", "area1", "area2",
                                             "dif1", "dif2", "dea1", "dea2")})
    # The same prior anchor may have multiple new attacks. Keep each
    # first recognition by the deadline, not the most convenient one.
    recognized = []
    for p in pairs(x):
        if p[1] == a and p[-1] == d and p[3] > r and p[4] <= at:
            e = evidence(x, signals, p)
            if e["side_ok"]:
                recognized.append(dict(start=int(ticks[p[0]]), pull=int(ticks[p[2]]),
                                       tick=int(ticks[p[3]]), price=int(x[p[3], tip]),
                                       kind=e["kind"], observed=int(ticks[p[4]])))
    result["recognized"] = recognized
    return result


def run_specs(rows, folder):
    """Emit the actual diagnostics without running or replacing a match."""
    index = {(r["stock"], int(r["extreme"])): r for r in rows}
    with np.load(folder / "legs.npz") as a:
        rotation = rotation_cases(rows, a["legs"], a["groups"])
    require(len(rotation) == 2 * len(NAMES), "missing rotation experiment")
    for name, (stock, peak, rule, group) in {**EXPERIMENTS, **rotation}.items():
        row = index[stock, peak]
        first, at = int(row["pull"]) + 1, int(row["observed"])
        # Keep twelve full sessions of buffer after the window so that
        # funds cannot see the truncated end in their position taper.
        length = 600000 if group != "rotation" else (at // 1200 + 13) * 1200
        calendar = ["--calendar-ticks", "600000"] if length < 600000 else []
        args = ["--ticks", str(length), *calendar, "--book-study",
                f"{stock}:{first-5}:{at}", "--intervene", f"{rule}:{group}:{first}:{peak}"]
        yield name, row, rule, group, args


def rotation_sellers(root, cases):
    """Follow the same rotation accounts when S3 posting or crossing changes."""
    folder = root / "formation"
    first, last = 40355, 40444
    accounts = {}
    observed = {}
    for name in ("baseline", "s3-rest", "s3-cross", "rotation-S3-high"):
        src = root / "official" if name == "baseline" else folder / name
        with (src / "accounts.jsonl").open("rb") as f:
            labels = [json.loads(line)["group"] for line in f]
        with (src / "roster.json").open("rb") as f, mmap.mmap(
            f.fileno(), 0, access=mmap.ACCESS_READ
        ) as mm:
            for event in ENTRIES.finditer(mm):
                t = int(event[1])
                require(not first <= t <= last, "S3 account changed during window")
                if t < first:
                    labels[int(event[2])] = event[3].decode()
        ids = np.flatnonzero(np.asarray(labels) == "rotation")
        if name == "baseline":
            initial = ids
            events = np.memmap(folder / "replay/events-S3.bin", dtype=EVENT, mode="r")
            maker = np.memmap(folder / "replay/makers-S3.bin", dtype="<u4", mode="r")
            lo, hi = events["tick"].searchsorted(np.array([first, last + 1], "<u4"))
            start = np.count_nonzero(events["kind"][:lo] == HIT)
            h = events[lo:hi]
            h = h[h["kind"] == HIT]
            t, m, q = h["actor"], maker[start:start + len(h)], h["signed"]
        else:
            require(np.array_equal(initial, ids), "S3 rotation roster")
            fills = [f for f in read(src / "book.json")["events"]
                     if f["kind"] == "hit" and first <= f["tick"] <= last]
            t, m, q = np.array([(f["account"], f["maker"],
                                 f["qty"] if f["side"] == "Buy" else -f["qty"])
                                for f in fills]).T
        def shares(actor, quantity):
            return np.bincount(actor, quantity, minlength=len(labels))[ids].astype(np.int64)
        take = shares(t, np.maximum(q, 0))
        rest = shares(m, np.maximum(-q, 0))
        net = shares(m, q) - shares(t, q)
        accounts[name] = (take, rest)
        observed[name] = dict(sell=int(take.sum()), rest_sell=int(rest.sum()),
                              net=int(net.sum()))
        item = cases["rotation-S3-high"][name] if name == "rotation-S3-high" else cases["S3"][name]
        require(np.abs(q).sum() == item["volume"], "S3 fills")
    take, rest = accounts["baseline"]
    after = accounts["s3-rest"][0]
    who = rest > 0
    return dict(orders=observed, original_passive=int(who.sum()),
                increased_active=int((after[who] > take[who]).sum()),
                active_before=int(take[who].sum()), active_after=int(after[who].sum()))


def save_comparison(root, cases):
    rows = []
    for key, group in cases.items():
        base = group["baseline"]
        for name, outcome in group.items():
            if name == "baseline":
                continue
            d = base["direction"]
            rows.append(dict(
                run=name, stock=key.split("-")[1] if key.startswith("rotation-") else key,
                direction=d, extreme=base["extreme"], first_change=outcome["first"],
                changed=outcome["changed"],
                old_tip=base["price"], new_tip=outcome["price"],
                old_close=base["close"], new_close=outcome["close"],
                bars=base["bars"], old_beyond=base["closes_beyond"],
                new_beyond=outcome["closes_beyond"],
                delta_dif=outcome["dif_at_tip"] - base["dif_at_tip"],
                delta_dea=outcome["dea_at_tip"] - base["dea_at_tip"],
                delta_hist=outcome["hist_at_tip"] - base["hist_at_tip"],
                recognized=",".join(str(p["kind"]) for p in outcome["recognized"]),
            ))
    folder = root / "formation"
    with (folder / "comparison.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    (folder / "rotation_sellers.json").write_text(
        json.dumps(rotation_sellers(root, cases), indent=2) + "\n", encoding="utf8")


def evaluate(root=ROOT, only=None):
    folder = root / "formation"
    with (folder / "attacks.csv").open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    out = {}
    with (root / "official" / "bars.json").open("rb") as f, mmap.mmap(
        f.fileno(), 0, access=mmap.ACCESS_READ
    ) as original:
        for name, row, rule, desks, args in run_specs(rows, folder):
            if only and name not in only:
                continue
            stock, peak = row["stock"], int(row["extreme"])
            key = stock if name in EXPERIMENTS else name
            if key not in out:
                baseline = compare(*extract(original, stock, row), row)
                require(any(p["kind"] == int(row["kind"]) and p["tick"] == peak
                            and p["observed"] == int(row["observed"])
                            and p["pull"] == int(row["pull"]) and p["start"] == int(row["start"])
                            for p in baseline["recognized"]), f"lost original attack {name}")
                out[key] = {"baseline": baseline}
            variant = folder / name
            plan = check_book(folder, stock, variant, row, rule, desks, int(args[1]))
            with (variant / "bars.json").open("rb") as b, mmap.mmap(
                b.fileno(), 0, access=mmap.ACCESS_READ
            ) as mm:
                check_prefix(original, mm, plan["first"])
                item = compare(*extract(mm, stock, row), row)
            out[key][name] = dict(item, changed=plan["changed"], first=plan["first_change"])
    if only is None:
        save_comparison(root, out)
        (folder / "branches.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf8")
    return out


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--specs", action="store_true", help="Print diagnostic options only")
    if parser.parse_args().specs:
        with (ROOT / "formation/attacks.csv").open(encoding="utf-8-sig") as f:
            for name, _, _, _, args in run_specs(list(csv.DictReader(f)), ROOT / "formation"):
                print(*args, "--out", ROOT / "formation" / name)
    else:
        for key, branches in evaluate().items():
            for case, x in branches.items():
                print(key, case, x["price"], x["close"], round(x["hist_at_tip"], 2),
                      [p["kind"] for p in x["recognized"]])
