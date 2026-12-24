"""Choose complete, traceable handoffs for a five-stock replay, after the close."""

from dividend_five_check import require


def snapshot(e):
    return {k: e[k] for k in ("tick", "equity", "cash", "shares")}


def liquidity(ident, result, people, log):
    """Price and depth for paired quotes. Follow completed exits and hires separately.
    IOC retries do not add to the original sell target. Open plans at the close
    do not supply durations, filled amounts or targets for completed departures.
    """
    rule = result["settings"]["five"]["turnover"]
    core = {p["id"]: p["opening_shares"] for p in people}
    stops, empty = {}, {}
    exits = targets = delay = planned = sold = misses = 0
    replacements = scheduled = vacant = extended = cash_changed = 0
    for e in log["events"]:
        i = e["account"]
        if e["kind"] == "stop":
            stops[i] = e
        elif e["kind"] == "exit":
            start = stops.pop(i)
            qty = sum(
                max(0, q - (initial if rule["retain_core"] else 0))
                * rule["unwind_pct"]
                // 100
                for q, initial in zip(start["shares"], core[i], strict=True)
            )
            exits += 1
            if qty:
                targets += 1
                delay += e["tick"] - start["tick"]
                misses += int(e["sold"] < qty)
            planned += qty
            sold += e["sold"]
            empty[i] = e
        elif e["kind"] == "entry":
            x = empty.pop(i)
            replacements += 1
            gap = e["tick"] - x["tick"]
            scheduled += x["deadline"] - x["tick"]
            vacant += gap
            extended += int(gap > rule["vacancy_ticks"][1])
            cash_changed += int(e["cash"] != x["cash"])
    n = sum(s["two_sided"] for s in result["stocks"])

    def average(key):
        if not n:
            return None
        return sum(s["two_sided"] * (s[key] or 0) for s in result["stocks"]) / n

    return {
        **ident,
        "ticks": result["ticks"],
        "two_sided_samples": n,
        "mean_spread_cents": average("mean_spread_cents"),
        "mean_thinner_depth": average("mean_thinner_depth"),
        "exits": exits,
        "with_sell_target": targets,
        "planned_sale": planned,
        "sold": sold,
        "incomplete": misses,
        "processing_ticks": delay,
        "pending": len(stops),
        "replacements": replacements,
        "scheduled_ticks": scheduled,
        "wait_for_decision": vacant - scheduled,
        "vacancy_ticks": vacant,
        "beyond_wait_limit": extended,
        "cash_changed": cash_changed,
        "still_empty": len(empty),
    }


def handoffs(log):
    """Index by account AND generation. A final vacancy is never a new hire."""
    stops = {}
    exits = {}
    for e in log["events"]:
        key = e["account"], e["generation"]
        if e["kind"] == "stop":
            stops[key] = e
        elif e["kind"] == "exit":
            exits[key] = e
        elif e["kind"] == "entry":
            prior = key[0], key[1] - 1
            require(prior in stops and prior in exits, "unmatched new operator")
            s, x = stops.pop(prior), exits.pop(prior)
            require(
                s["tick"] < x["tick"] < e["tick"]
                and x["deadline"] <= e["tick"]
                and s["group"] == x["group"] == e["group"],
                "invalid handoff sequence",
            )
            yield s, x, e


def example(tag, triple):
    s, x, e = triple
    return {
        "tag": tag,
        **{
            k: s[k]
            for k in (
                "account",
                "generation",
                "group",
                "entered",
                "entry_equity",
                "reviewed",
                "review_equity",
                "reference",
                "loss_bps",
                "active_loss_bps",
                "breached",
            )
        },
        "stop": snapshot(s),
        "exit": {
            **snapshot(x),
            "sold": x["sold"],
            "fees": x["fees"],
            "deadline": x["deadline"],
        },
        "entry": snapshot(e),
    }


def casebook(log, path):
    """Keep the first qualifying handoff in exit order for each named case."""
    rows = sorted(handoffs(log), key=lambda trio: (trio[1]["tick"], trio[0]["account"]))
    result = {
        "opening": path["opening"],
        "pairs": [[p["a"], p["b"], p["bonus"]] for p in path["pairs"]],
        "complete": len(rows),
        "examples": [],
    }
    if not rows:
        return result
    seen = set()

    def include(tag, trio):
        if trio is None:
            return
        s = trio[0]
        key = s["account"], s["generation"]
        if key not in seen:
            seen.add(key)
            result["examples"].append(example(tag, trio))

    first = next((v for v in rows if v[1]["sold"] >= 10), None)
    if first:
        include("first_sale", first)
    else:
        include("first", rows[0])
    trough = min(log["changes"], key=lambda v: v["trading"])["tick"]
    include("low", min(rows, key=lambda v: abs(v[0]["tick"] - trough)))
    include(
        "recent",
        next((v for v in rows if v[0]["equity"] >= v[0]["entry_equity"]), None),
    )
    include("again", next((v for v in rows if v[0]["generation"] > 0), None))
    largest = max(rows, key=lambda v: v[1]["sold"])
    if largest[1]["sold"]:
        include("largest", largest)
    return result
