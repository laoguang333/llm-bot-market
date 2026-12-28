"""Infer inventory before each fill from a single-thread audit window.

Only decisions expose the account's pre-decision shares. Passive fills on
earlier orders can precede an owner's first observation, so reconstruct both
sides using the per-account cumulative position and verify every later anchor.
"""

from collections import Counter, defaultdict
from statistics import median

from script.dividend.audit.five import require


def signed_fills(e):
    direction = 1 if e["side"] == "Sell" else -1
    n = direction * e["qty"]
    return ((e["account"], n), (e["maker"], -n))


def reconstruct(events):
    anchor = {}
    anchors = Counter()
    changes = Counter()
    prev = None
    before = 0
    for e in events:
        i = e["account"]
        # A marketable limit may sweep several resting orders, then post
        # its remainder. These events refer to the same pre-decision state.
        key = e["tick"], i
        if prev != key:
            before = changes[i]
            prev = key
        init = e["held"] - before
        require(anchor.setdefault(i, init) == init and init >= 0, "book custody anchor")
        anchors[i] += 1
        if e["kind"] == "hit":
            for k, q in signed_fills(e):
                changes[k] += q
    require(sum(changes.values()) == 0, "unbalanced position changes")
    return anchor, anchors


def holdings(book, people, phases, roles, mark_column="gross_to_5574_yuan"):
    events = book["events"]
    initial, _ = reconstruct(events)
    positions = initial.copy()
    stock = book["plan"]["stock"]
    cost = [a["opening_shares"][stock] for a in people]
    names = [a["group"] for a in people]
    end_price = book["points"][-1]["last"]
    out = []
    for stage, (left, right) in phases.items():
        records = defaultdict(Counter)
        stats = defaultdict(Counter)
        cancellations = defaultdict(list)
        for e in events:
            if not left <= e["tick"] <= right:
                continue
            i = e["account"]
            label = names[i]
            if e["kind"] != "hit":
                if e["kind"] in ("cancel", "pull") and e["side"] == "Buy":
                    cancellations[label].append(e["age"])
                    stats[label]["cancel_qty"] += e["qty"]
                    stats[label]["young_cancel"] += e["qty"] * int(e["age"] < 12)
                continue
            for j, q in signed_fills(e):
                r = records[j]
                group = stats[names[j]]
                side = "buy" if q > 0 else "sell"
                r[side] += abs(q)
                group[side] += abs(q)
                group["revalue_cents"] += (end_price - e["price"]) * q
                if j not in positions:
                    group[side + "_unobserved"] += abs(q)
                    continue
                before = positions[j]
                if "initial" not in r:
                    r["initial"] = before
                after = before + q
                require(after >= 0, "negative custody at a live fill")
                # Count only shares whose transfer crosses or goes further
                # below the starting share count. It is not a strategy target.
                if q < 0:
                    below = min(before, cost[j]) - min(after, cost[j])
                    group["sold_core"] += below
                    if j == i:
                        group["sold_taker"] -= q
                        group["sold_core_taker"] += below
                        if e["defensive"]:
                            group["sold_risk"] -= q
                            group["sold_risk_core"] += below
                else:
                    group["bought_above_core"] += max(after - cost[j], 0) - max(
                        before - cost[j], 0
                    )
                positions[j] = after
                r["final"] = after
        require(sum(v["revalue_cents"] for v in stats.values()) == 0, "revaluation")
        for label in roles:
            accounts = [j for j in records if names[j] == label]
            net_sell = [j for j in accounts if records[j]["sell"] > records[j]["buy"]]
            net_buy = [j for j in accounts if records[j]["sell"] < records[j]["buy"]]
            sellers = [records[j] for j in net_sell if j in initial]
            buyers = [records[j] for j in net_buy if j in initial]
            c = stats[label]

            def mid(rows, k):
                return median(r[k] for r in rows) if rows else None

            out.append(
                {
                    "stage": stage,
                    "group": label,
                    "net": c["buy"] - c["sell"],
                    "gross_buy": c["buy"],
                    "gross_sell": c["sell"],
                    "unknown_buy": c["buy_unobserved"],
                    "unknown_sell": c["sell_unobserved"],
                    "sold_core": c["sold_core"],
                    "sold_taker": c["sold_taker"],
                    "sold_core_taker": c["sold_core_taker"],
                    "sold_risk": c["sold_risk"],
                    "sold_risk_core": c["sold_risk_core"],
                    "buy_above_core": c["bought_above_core"],
                    "n_buyers": len(net_buy),
                    "n_sellers": len(net_sell),
                    "observed_sellers": len(sellers),
                    "observed_buyers": len(buyers),
                    "seller_before": mid(sellers, "initial"),
                    "seller_after": mid(sellers, "final"),
                    "buyer_before": mid(buyers, "initial"),
                    "buyer_after": mid(buyers, "final"),
                    "median_cancel_age": median(cancellations[label])
                    if cancellations[label]
                    else None,
                    "cancel_qty": c["cancel_qty"],
                    "cancel_under12": c["young_cancel"],
                    mark_column: c["revalue_cents"] / 100,
                }
            )
    return out
