"""Participant-level, offline diagnostics for the V4 bottom study.

Positive flow means shares acquired. Exits/replacements never inherit a
predecessor's sales score. Future sales belong solely to the outcome audit.
"""

import numpy as np

from script.dividend.analysis.formation import Prints
from script.dividend.analysis.liquidity import POST, ROOT, require
from script.dividend.analysis.macd_tape import BAR, NAMES, OPEN, tick
from script.dividend.analysis.reentry import amounts, holdings, later, participants, people


def rates(start, end, held, sold):
    """Sold in one prior trading day / all shares available to that incumbent."""
    out = np.full(len(sold), np.nan)
    good = (start == end) & ((sold[end] + held) > 0)
    idx = end[good]
    out[idx] = sold[idx] / (sold[idx] + held[good])
    return out


def transfer(net, score):
    """Pre-existing propensity of net sellers versus net buyers. Share weighted."""
    moved = int(net.clip(min=0).sum())
    known = np.isfinite(score)
    known_flow = net[known]
    sold = (-known_flow).clip(min=0)
    bought = known_flow.clip(min=0)
    require(
        net.sum() == 0 and moved and min(sold.sum(), bought.sum()) > 0,
        "missing known source or destination",
    )
    leave = np.average(score[known], weights=sold)
    take = np.average(score[known], weights=bought)
    return {
        "moved": moved,
        "seller_rate": leave,
        "buyer_rate": take,
        "known_out": int(sold.sum()),
        "known_in": int(bought.sum()),
        "transfer": leave - take,
    }


def retained(net, sold, still):
    """Conservative lower bound. Charge every sale to the new net lot first."""
    acquired = net.clip(min=0)
    return {
        "kept": int(((acquired - sold).clip(min=0) * still).sum()),
        "no_sale": int(acquired[(sold == 0) & still].sum()),
        "replaced": int(acquired[~still].sum()),
    }


def previous_lot(prior, n):
    """Separate check: historical net acquisitions, then observed resales over 200 ticks."""
    early, tail = prior
    delta = amounts(early[1], early[3], n) - amounts(early[2], early[3], n)
    sold = amounts(tail[2], tail[3], n)
    score = np.full(n, np.nan)
    ok = delta > 0
    score[ok] = np.minimum(1, sold[ok] / delta[ok])
    return score


def groups(net, following, rotation):
    """Rotation holders by earlier net side, including nonparticipants."""
    return tuple(int(following[rotation & mask].sum()) for mask in (net > 0, net < 0, net == 0))


def book_facts(events, left, right):
    # Use native uint32 keys to avoid promoting the entire memory mapped tape.
    a, b = np.searchsorted(events["tick"], np.array([left + 1, right + 1], dtype="<u4"))
    e = events[a:b]
    post = e[(e["kind"] == POST) & (e["before"] > 0) & (e["after"] > 0)]
    raises = (post["signed"] > 0) & (post["after"] > post["before"])
    lower = (post["signed"] < 0) & (post["after"] < post["before"])

    def ticks(mask):
        return len(np.unique(post["tick"][mask]))

    return ticks(raises), ticks(lower)


def exposure(fills, n):
    ev, buyer, seller, qty = fills
    net = amounts(buyer, qty, n) - amounts(seller, qty, n)
    return net, qty.sum(), qty[ev["signed"] < 0].sum()


def enrich(rows, tape, ahead):
    labels, lut, slots, _, accounts = people(ROOT / "official")
    n = len(labels)
    funds = np.char.startswith(labels, "fund_")
    rotation = labels == "rotation"
    income = np.isin(labels, ["discount", "carry"])
    for k, stock in enumerate(NAMES):
        subset = [r for r in rows if r["stock"] == stock]
        pr = Prints(ROOT / "formation/replay", stock, lut, labels)
        inv = holdings(pr, accounts, k, {tick(r["a"]) for r in subset})
        for r in subset:
            first, at = tick(r["a"]), r["at"]
            start = later(first, -OPEN)
            split = later(first, -200)
            prev = participants(pr, start, split)
            tail = participants(pr, split, first)
            prior_sales = amounts(prev[2], prev[3], n) + amounts(tail[2], tail[3], n)
            score = rates(lut[start], lut[first], inv[first], prior_sales)
            past = previous_lot((prev, tail), n)
            past[~np.isfinite(score)] = np.nan
            net, v, buy = exposure(participants(pr, first, at), n)
            require(
                v == r["volume"] and net[funds].sum() == tape[k, r["a"] + 1 : r["t"] + 1, 5:].sum(),
                "wrong tape, stock, side, participant, or time alignment",
            )
            raises, lower = book_facts(pr.events, first, at)
            elapsed = (r["t"] - r["a"]) * BAR
            # Weighted totals allow the history-limited alternative to be pooled even
            # on occasions where one side has no previous net-buy observation.
            for suffix, sign in (("buyer", 1), ("seller", -1)):
                weights = (sign * net).clip(min=0)
                r["past_" + suffix] = float(np.nansum(past * weights))
                r["past_" + suffix + "_qty"] = int(weights[np.isfinite(past)].sum())
            r.update(
                active_buy=buy / v,
                rot_net=net[rotation].sum() / v,
                fund_net=net[funds].sum() / v,
                income_net=net[income].sum() / v,
                raise_rate=raises / elapsed,
                lower_rate=lower / elapsed,
                **transfer(net, score),
            )
            # Later turnover and the first 40 ticks are excluded from the original forecast.
            stop = tick(r["t"] + ahead)
            nxt = participants(pr, at, stop)
            future, vf, active = exposure(nxt, n)
            require(vf == tape[k, r["t"] + 1 : r["t"] + 1 + ahead, 4].sum(), "future volume")
            held = lut[stop, slots] == np.arange(n)
            sales = amounts(nxt[2], nxt[3], n)
            keep, flip, flat = groups(net, future, rotation)
            require(keep + flip + flat == future[rotation].sum(), "rotation cohort attribution")
            early, v0, _ = exposure(participants(pr, at, later(at, 40)), n)
            r.update(
                future_add=keep / vf,
                future_flip=flip / vf,
                future_flat=flat / vf,
                early_rot=early[rotation].sum() / v0,
                early_fund=early[funds].sum() / v0,
            )
            r.update(
                **retained(net, sales, held),
                future_buy=active / vf,
                future_rot=future[rotation].sum() / vf,
                future_fund=future[funds].sum() / vf,
            )
        del pr
        print(stock, len(subset), "opening/closing holdings and tape reconciled", flush=True)
