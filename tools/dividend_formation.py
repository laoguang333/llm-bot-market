"""Which participants made the two attacks in the V4 MACD study?

This study stops order flow at the second price extreme. A second reading
takes equal-length windows strictly before the two extreme candles. Only
the MACD classification may use the right-hand fractal.
"""
import csv
import json

import numpy as np

if __package__:
    from .dividend_five_check import require
    from .dividend_liquidity import EVENT, HIT, METRICS, ROOT, roles
    from .dividend_macd import colour_waves, evidence, macd, pairs, signed_indicators
    from .dividend_macd_tape import BAR, DAY, NAMES, OPEN, candles, read_tape
else:
    from dividend_five_check import require
    from dividend_liquidity import EVENT, HIT, METRICS, ROOT, roles
    from dividend_macd import colour_waves, evidence, macd, pairs, signed_indicators
    from dividend_macd_tape import BAR, DAY, NAMES, OPEN, candles, read_tape

CASES = (("S1", 433964), ("S3", 40444), ("S5", 511224))


def intervals(i, a, r, b):
    """Four half-open windows. Each push excludes its preceding reversal."""
    w = min(6, a - i - 1, b - r - 1)
    return ((i + 1, a + 1), (r + 1, b + 1), (a - w, a), (b - w, b))


def peak_history(x, ends, hist, p):
    """Split the observed peak into moves since the base and EMA history.

    Replay the actual closes starting flat at each base. Linearity makes the
    residual exact. This does not estimate a trader's causal contribution.
    """
    i, a, r, b, at, d = p
    fields = ("hist_tick", "hist", "fresh", "history")
    result = {f"{key}{n}": None for n in (1, 2) for key in fields}
    spans = colour_waves(hist, a, b, at)
    if spans is None or spans[0] == spans[2]:
        return result
    u, v, w, z = spans
    for n, (base, lo, hi, limit) in enumerate(((i, u, v, r), (r, w, z, b)), 1):
        k = lo + int(np.argmax(hist[lo:hi + 1]))
        if not base < k <= limit:
            continue
        fresh = float(d * macd(x[base:k+1, 3])[2][-1])
        observed = float(hist[k])
        for key, value in zip(fields, (int(ends[k]), observed, fresh, observed - fresh)):
            result[f"{key}{n}"] = value
    return result


def anchors(raw, stock):
    x, times = candles(raw[:495 * (OPEN // BAR)], BAR)
    aligned = signed_indicators(x)
    ends = (times // (OPEN // BAR)) * DAY + (times % (OPEN // BAR) + 1) * BAR - 1
    rows, spans = [], []
    for p in pairs(x):
        i, a, r, b, at, d = p
        # Preserve the denominator of the earlier V4 table. Only the clock,
        # not the prices or flows after confirmation, is used for this cut.
        if b + 32 >= len(x) or times[b + 32] - times[b] != 32:
            continue
        e = evidence(x, aligned, p)
        if not e["side_ok"]:
            continue
        tip, base = (1, 2) if d > 0 else (2, 1)
        windows = intervals(i, a, r, b)
        old, new = int(x[a, tip]), int(x[b, tip])
        tags = {key: int(ends[k]) for key, k in zip(
            ("start", "prior", "pull", "extreme", "observed"), p[:-1]
        )}
        rows.append(dict(
            stock=stock, direction=d, **tags, kind=e["kind"], wave=e["wave"],
            **peak_history(x, ends, aligned[d][2], p),
            old=old, new=new, bars1=a-i, bars2=b-r, between=r-a,
            pre=windows[-1][1] - windows[-1][0],
            # How far did price actually travel from each local base?
            span1=d * (old - int(x[i, base])), span2=d * (new - int(x[r, base])),
            pullback=d * (old - int(x[r, base])),
            # From first-leg start to second tip, inclusive of any reopening.
            overnight=int(ends[i] // DAY != ends[b] // DAY),
            beyond=bool((d * (x[r + 1:b + 1, 3] - old) > 0).any()),
            atr=round(float((x[i - 20:i, 1] - x[i - 20:i, 2]).mean()), 3),
        ))
        spans.append((*windows, (a + 1, r + 1)))
    return rows, np.asarray(spans), ends // BAR


def quote_context(events, hit):
    """What happened to the touch immediately before the selected print?"""
    side = events[hit]["signed"] > 0
    # A quote can outlive its initial window. Enlarge until both sides are known.
    size = 128
    while True:
        start = max(0, hit - size)
        events_before = events[start:hit]
        same = (events_before["signed"] > 0) == side
        updates = np.flatnonzero(same & (events_before["before"] != events_before["after"]))
        if len(updates):
            q = int(updates[-1])
            changes = np.flatnonzero(~same[:q])
            if len(changes) or start == 0:
                change = events_before[q]
                require(change["after"] == events[hit]["price"], "price-setting quote")
                opposite = events_before[changes[-1]]["after"] if len(changes) else 0
                return (int(change["kind"]), int(change["tick"]), bool(opposite == 0))
        require(start > 0, "no preceding quote")
        size *= 2


class Prints:
    """Locate the exact trade at the high or low and its two participants."""
    def __init__(self, replay, stock, lut, groups):
        self.events = np.memmap(replay / f"events-{stock}.bin", dtype=EVENT, mode="r")
        self.makers = np.memmap(replay / f"makers-{stock}.bin", dtype="<u4", mode="r")
        self.hits = np.flatnonzero(self.events["kind"] == HIT)
        # Match the search keys' native integer dtype. NumPy would
        # otherwise promote the entire trade timeline for every query.
        self.times = self.events["tick"][self.hits].astype(np.int64)
        self.lut, self.groups = lut, groups
        require(len(self.hits) == len(self.makers), "maker coverage")

    def leg(self, start, end):
        lo, hi = self.times.searchsorted([start, end + 1])
        h = self.events[self.hits[lo:hi]]
        return h, self.makers[lo:hi]

    def versus_funds(self, start, end):
        """Gross shares bought directly from, or sold directly to, a fund."""
        h, makers = self.leg(start, end)
        t = h["tick"]
        a, b = self.lut[t, h["actor"]], self.lut[t, makers]
        n = len(self.groups)
        buyer = np.where(h["signed"] < 0, a, b)
        seller = np.where(h["signed"] < 0, b, a)
        size = np.abs(h["signed"])
        fund = self.groups.index("fund_tide")
        return (np.bincount(buyer, size * (seller >= fund), minlength=n).astype(np.int64),
                np.bincount(seller, size * (buyer >= fund), minlength=n).astype(np.int64))

    def label(self, row):
        d = row["direction"]
        for title, start, end, peak in (
            ("one", row["start"] + 1, row["prior"], row["old"]),
            ("two", row["pull"] + 1, row["extreme"], row["new"]),
        ):
            h, makers = self.leg(start, end)
            tag = h["price"] == peak
            # A tied extreme can occur earlier. Take the first print in
            # the designated anchor candle, not the first touch in the leg.
            j = np.flatnonzero(tag & (h["tick"] > end - BAR))[0]
            f = h[j]
            t = int(f["tick"])
            offset = self.times.searchsorted(start)
            action, when, vacant = quote_context(self.events, int(self.hits[offset + j]))
            row.update({
                title + "_quote_action": action, title + "_quote_tick": when,
                title + "_quote_empty": vacant,
                title + "_tick": t, title + "_taker": self.groups[self.lut[t, f["actor"]]],
                title + "_maker": self.groups[self.lut[t, makers[j]]],
                title + "_qty": int(-f["signed"]),
                title + "_against": bool(d * int(f["signed"]) > 0),
                title + "_at_tip": int(np.abs(h["signed"][tag]).sum()),
            })
            if title == "two":
                crossed = d * (h["price"].astype(np.int64) - row["old"]) > 0
                k = np.flatnonzero(crossed)[0]
                row.update(break_tick=int(h["tick"][k]),
                           break_against=bool(d * int(h["signed"][k]) > 0),
                           above=int(np.abs(h["signed"][crossed]).sum()))


def rotation_cases(rows, legs, groups):
    """First strong inventory reversal per instrument and direction.

    Choose before looking at branch outcomes. Same session, >= 3 internal
    candles, net rotation flow from >= +5% to <= -5% of turnover by shares.
    """
    idx = list(groups).index("rotation")
    volume = legs[:, :2, :2].sum(axis=(2, 3))
    net = legs[:, :2, :4, idx] @ np.array([1, -1, 1, -1])
    candidates = {}
    for k, row in enumerate(rows):
        stock, d = row["stock"], int(row["direction"])
        flow = net[k] * d * 100
        if (int(row["kind"]) == 4 and not int(row["overnight"]) and int(row["pre"]) >= 3
                and flow[0] >= 5 * volume[k, 0] and flow[1] <= -5 * volume[k, 1]):
            suffix = "high" if d == 1 else "low"
            rule = "no-sell" if d == 1 else "no-buy"
            candidates.setdefault(f"rotation-{stock}-{suffix}",
                                  (stock, int(row["extreme"]), rule, "rotation"))
    return candidates


def collect(root=ROOT):
    folder = root / "formation"
    tape = read_tape(root / "official")
    groups, lut = roles(root / "official")
    all_rows, all_legs, direct = [], [], {}
    for stock, raw in zip(NAMES, tape):
        rows, windows, bars = anchors(raw, stock)
        prints = Prints(folder / "replay", stock, lut, groups)
        for row in rows:
            prints.label(row)
        legs = np.empty((len(rows), windows.shape[1], len(METRICS), len(groups)), np.int64)
        with np.load(folder / f"{stock}.npz") as audit:
            require(tuple(audit["groups"]) == groups, "strategy order")
            for j, key in enumerate(METRICS):
                values = audit[key][bars]
                cs = np.vstack((np.zeros(len(groups), np.int64), values.cumsum(axis=0)))
                legs[:, :, j, :] = cs[windows[:, :, 1]] - cs[windows[:, :, 0]]
        for k in range(len(rows)):
            for wave, (lo, hi) in enumerate(windows[k]):
                require(legs[k, wave, :2].sum() == raw[bars_to_open(bars[lo:hi]), 4].sum(),
                        "leg volume mismatch")
        selected = rotation_cases(rows, legs, groups)
        require(len(selected) == 2, f"rotation cases in {stock}")
        chosen = set(CASES) | {v[:2] for v in selected.values()}
        for row in rows:
            key = stock, row["extreme"]
            if key in chosen:
                direct[key] = [prints.versus_funds(row[a] + 1, row[b]) for a, b in (
                    ("start", "prior"), ("prior", "pull"), ("pull", "extreme")
                )]
        all_rows.extend(rows)
        all_legs.append(legs)
        print(stock, len(rows), "attack pairs", flush=True)
    require(len(all_rows) == 4171 and sum(r["kind"] == 4 for r in all_rows) == 928, "V4 cohort")
    write_rows(folder / "attacks.csv", all_rows)
    combined = np.concatenate(all_legs)
    np.savez_compressed(folder / "legs.npz", legs=combined, metrics=METRICS, groups=groups,
                        phase=["first", "second", "pre1", "pre2", "pullback"])
    save_cases(folder, all_rows, combined, groups, direct)
    return all_rows, combined, groups


def bars_to_open(bars):
    day, part = np.divmod(bars, DAY // BAR)
    return day * (OPEN // BAR) + part


def write_rows(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def save_cases(folder, rows, legs, groups, direct):
    detail = []
    for k, row in enumerate(rows):
        key = row["stock"], row["extreme"]
        if key not in direct:
            continue
        for (j, phase), (bought, sold) in zip(
            ((0, "first"), (4, "pullback"), (1, "second")), direct[key], strict=True
        ):
            for r, role in enumerate(groups):
                vals = dict(zip(METRICS, map(int, legs[k, j, :, r])))
                net = vals["buy"] - vals["sell"] + vals["rest_buy"] - vals["rest_sell"]
                detail.append(dict(stock=row["stock"], extreme=row["extreme"],
                                   direction=row["direction"], leg=phase, role=role, net=net,
                                   from_funds=int(bought[r]), to_funds=int(sold[r]), **vals))
    write_rows(folder / "case_roles.csv", detail)


def turnover_sources(root, rows, totals):
    """Disaggregate net rotation reversals by incumbent across the five assets.

    For each trader, measure net shares in the two legs, plus net purchases
    (in cents) of the other four stocks during the second leg. An opposite
    trade in another stock does not identify the source of its funding.
    """
    groups, lut = roles(root / "official", by_person=True)
    rotation = np.asarray(groups) == "rotation"
    n = len(groups)
    where = np.array([r["stock"] for r in rows])
    ends = np.array([[r[k] for k in ("start", "prior", "pull", "extreme")] for r in rows],
                    dtype=np.int64) + 1
    side = np.array([r["direction"] for r in rows], dtype=np.int64)
    volumes = np.zeros((len(rows), 3, n), dtype=np.int32)
    other = np.zeros((len(rows), n), dtype=np.int64)
    for stock in NAMES:
        folder = root / "formation" / "replay"
        ev = np.memmap(folder / f"events-{stock}.bin", dtype=EVENT, mode="r")
        fills = ev[ev["kind"] == HIT]
        makers = np.memmap(folder / f"makers-{stock}.bin", dtype="<u4", mode="r")
        for accounts, sign in ((fills["actor"], -1), (makers, 1)):
            ids = lut[fills["tick"], accounts]
            mask = rotation[ids]
            trader = ids[mask]
            signed = sign * fills["signed"][mask]
            cash = signed * fills["price"][mask]
            times = fills["tick"][mask].astype(np.int64)
            for k, (i, a, r, b) in enumerate(times.searchsorted(ends)):
                if where[k] == stock:
                    for j, sl in enumerate((slice(i, a), slice(a, r), slice(r, b))):
                        values = np.bincount(trader[sl], signed[sl], minlength=n)
                        volumes[k, j] += values.astype(np.int32) * int(side[k])
                else:
                    vals = np.bincount(trader[r:b], cash[r:b], minlength=n)
                    other[k] += vals.astype(np.int64) * side[k]
    require(np.array_equal(volumes.sum(axis=2), totals), "individual rotation attribution")
    against = np.maximum(0, -volumes[:, 2])
    original = np.maximum(0, volumes[:, 0])
    prior = np.maximum(0, volumes[:, 0] + volumes[:, 1])
    results = []
    for k, row in enumerate(rows):
        changed_side = (original[k] > 0) & (against[k] > 0)
        results.append(dict(
            stock=row["stock"], extreme=row["extreme"], direction=row["direction"],
            accounts=int((against[k] > 0).sum()),
            opposite=int(against[k].sum()),
            switched=int(changed_side.sum()),
            switched_first=int(volumes[k, 0, changed_side].sum()),
            switched_pullback=int(volumes[k, 1, changed_side].sum()),
            by_first_same_direction=int(against[k, changed_side].sum()),
            prior_overlap=int(np.minimum(prior[k], against[k]).sum()),
            overlap=int(np.minimum(original[k], against[k]).sum()),
            other_side=int(against[k, other[k] > 0].sum()),
        ))
    write_rows(root / "formation" / "rotation_traders.csv", results)
    return results


def role_flow(legs, j, direction):
    """Net shares aligned to each attack, positive in its direction."""
    signed = legs[:, :, :4, j] * direction[:, None, None]
    return signed[:, :, 0] - signed[:, :, 1], signed[:, :, 2] - signed[:, :, 3]


def role_table(folder, groups, legs, direction, volume, both, neither, intraday):
    """Per-role contribution in percentage points of total shares traded."""
    result = []
    for j, role in enumerate(groups):
        take, rest = role_flow(legs, j, direction)
        for label, mask in (("both", both), ("neither", neither)):
            for phase, ok, sl in (("whole", mask, slice(0, 2)),
                                  ("pre", mask & intraday, slice(2, 4))):
                v = volume[ok, sl]
                a = (take[ok, sl] * 100 / v).mean(0)
                b = (rest[ok, sl] * 100 / v).mean(0)
                total = a + b
                values = dict(take1=a[0], take2=a[1], rest1=b[0], rest2=b[1],
                              net1=total[0], net2=total[1], change=total[1] - total[0])
                result.append(dict(role=role, cohort=label, window=phase, n=len(v),
                                   **{k: round(float(x), 4) for k, x in values.items()}))
    write_rows(folder / "roles.csv", result)


def report(root, rows, legs, groups):
    """Contrast comparable attacks. Each pair receives one vote, not each share."""
    kind = np.array([int(r["kind"]) for r in rows])
    direction = np.array([int(r["direction"]) for r in rows])
    stock = np.array([r["stock"] for r in rows])
    intraday = np.array([int(r["pre"]) >= 3 and not int(r["overnight"]) for r in rows])
    separate = np.array([r["wave"] == "separate" for r in rows])
    vol = legs[:, :, :2].sum(axis=(2, 3))
    take, rest = role_flow(legs, groups.index("rotation"), direction)
    net = take + rest

    def describe(mask, pre=False):
        sl = slice(2, 4) if pre else slice(0, 2)
        v = vol[mask, sl]
        x = net[mask, sl]
        shares = x * 100 / v
        result = dict(n=len(v), weaker=int((shares[:, 1] < shares[:, 0]).sum()),
                      turned=int(((x[:, 0] > 0) & (x[:, 1] < 0)).sum()),
                      net=shares.mean(0).tolist(),
                      aggressive=(take[mask, sl] * 100 / v).mean(0).tolist(),
                      passive=(rest[mask, sl] * 100 / v).mean(0).tolist())
        if not pre:
            at = [rows[k] for k in np.flatnonzero(mask)]
            result.update(no_close=sum(not r["beyond"] for r in at),
                          thin=sum(bool(r["two_quote_empty"]) for r in at),
                          opposite_print=sum(bool(r["two_against"]) for r in at),
                          beyond_pct=float(np.median([100 * r["above"] / qty
                                                      for r, qty in zip(at, v[:, 1])])))
        return result

    both, neither = kind == 4, (kind == 0) & separate
    role_table(root / "formation", groups, legs, direction, vol, both, neither, intraday)
    report = {"role": "rotation"}
    for label, mask in (("both", both), ("neither", neither)):
        report[label] = dict(
            whole=describe(mask), top=describe(mask & (direction == 1)),
            bottom=describe(mask & (direction == -1)), pre=describe(mask & intraday, True),
            by_stock={s: describe(mask & intraday & (stock == s), True) for s in NAMES},
        )
    turn = (kind == 4) & (net[:, 0] > 0) & (net[:, 1] < 0)
    actual = turnover_sources(root, [rows[k] for k in np.flatnonzero(turn)], net[turn][:, [0, 4, 1]])
    report["reversals"] = {
        k: sum(r[k] for r in actual) for k in ("accounts", "opposite", "by_first_same_direction",
                                              "overlap", "prior_overlap", "other_side")
    }
    (root / "formation/summary.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    return report


def main():
    rows, legs, groups = collect()
    report(ROOT, rows, legs, groups)
    print("Reconstructed", len(rows), "pairs of attacks.")


if __name__ == "__main__":
    main()
