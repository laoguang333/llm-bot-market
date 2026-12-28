"""Co-movement in unchanged and ablated worlds, plus direct accounting on the old tapes."""

import argparse
from collections import defaultdict

import numpy as np

from script.dividend.experiment.buy.background import CHECK_SEEDS, SWITCHES
from script.dividend.experiment.buy.inputs import prices_for_windows
from script.dividend.experiment.buy.plan import BAR, SESSION, START, STOP
from script.dividend.experiment.buy.range_data import data, observe_natural, public_info
from script.dividend.experiment.buy.range_stats import pretty
from script.dividend.experiment.buy.ranges import EXTRA, STUDY, clock_indices
from script.dividend.experiment.buy.runs import ORIGINAL, SEEDS, WORK, folder
from script.dividend.experiment.buy.source import ledgers
from script.dividend.experiment.center.study import regime, scales
from script.dividend.audit.five import FUND_NAMES
from script.dividend.analysis.liquidity import ROOT, require
from script.dividend.analysis.macd_tape import DAY, NAMES, read_match, tick
from script.dividend.experiment.sell.results import digest, read, save_csv


def archive(seed, mode):
    """Legacy solos are evidence within one seed only. Do not pool versions."""
    require(seed == ORIGINAL, "solo comparison only available on the development seed")
    path = ROOT.parent / "open-seed/passive" if mode == "passive" else ROOT / mode
    ref = ROOT / "official"
    meta = read(path / "summary.json")
    official = read(ref / "summary.json")
    for k in (
        "settings",
        "population",
        "seed",
        "accounts",
        "ticks",
        "audits",
        "threads",
    ):
        require(meta[k] == official[k], "different " + k)
    for k in ("regimes.json", "rights.json"):
        require(digest(path / k) == digest(ref / k), "different external conditions")
    probe = "hold" if mode == "passive" else {"solo": "fund_" + mode.split("-")[-1]}
    require(meta.get("fund_probe") == probe, "wrong probe")
    # Cache only after re-reading and validating the underlying ledger files.
    target = WORK / ("common-" + mode + ".npy")
    manifest = WORK / ("common-" + mode + ".json")
    import json

    source = {
        k: digest(path / k)
        for k in ("summary.json", "bars.json", "sessions.json", "fund_days.json")
    }
    if not (
        target.is_file()
        and manifest.is_file()
        and read(manifest) == {**source, "tape": digest(target)}
    ):
        x = read_match(path, seed)
        np.save(target, x)
        manifest.write_text(
            json.dumps({**source, "tape": digest(target)}, indent=2), encoding="utf8"
        )
    return np.load(target, mmap_mode="r")


def correlations(mat):
    """Simple averages of pairs of per-stock correlations, not correlation of indices."""
    if not mat.std(1).min() > 0:
        return dict.fromkeys(("same", "other", "s5"))
    m = np.corrcoef(mat)
    return {
        "same": pretty((m[0, 1] + m[2, 3]) / 2),
        "other": pretty(m[:2, 2:4].mean()),
        "s5": pretty(m[4, :4].mean()),
    }


def correlations_by_window(x, prices):
    flow = x[:, :, 5:].sum(2)
    net = np.column_stack([np.zeros(5), flow.cumsum(1)])
    for width in (5, 80, 320, 960):
        n = width // BAR
        t = np.arange(START * SESSION + n - 1, STOP * SESSION, n)
        r = np.log(prices[:, t, 3] / prices[:, t - n, 3])
        a = net[:, t + 1] - net[:, t + 1 - n]
        for k, arr in (("price", r), ("funds", a)):
            yield {"width": width, "series": k, "windows": len(t), **correlations(arr)}
        if width == 80:
            by_desk = (
                x[:, START * SESSION : STOP * SESSION, 5:]
                .reshape(5, len(t), n, len(FUND_NAMES))
                .sum(axis=2)
            )
            require(np.array_equal(by_desk.sum(2), a), "desk windows")
            for i, name in enumerate(FUND_NAMES):
                yield {
                    "width": width,
                    "series": name,
                    "windows": len(t),
                    **correlations(by_desk[:, :, i]),
                }
            mask = t % SESSION >= n
            yield {
                "width": width,
                "series": "intraday",
                "windows": int(mask.sum()),
                **correlations(r[:, mask]),
            }


def no_buyer(x, prices, seed):
    rows = []
    for s, bars in enumerate(x):
        levels = scales(bars)
        for j in clock_indices(seed, s):
            t = int(j)
            if regime(levels, t + 1) != 1:
                continue
            r = {"stock": s, "t": t, "price": int(prices[s, t, 3]), "at": tick(t)}
            z = public_info(seed, r, prices)
            z.update(observe_natural(prices, s, t))
            rows.append(z)
    return rows


def compare(q):
    for focus, ids in (("all", range(5)), ("paired", range(4)), ("S5", [4])):
        v = [r for r in q if r["stock"] in ids]
        for k in (
            ("peers", "mate", "other", "outside", "s5")
            if focus == "paired"
            else ("peers",)
        ):
            out = {"focus": focus, "signal": k}
            for high, side in ((True, "strong"), (False, "rest")):
                bucket = [r for r in v if (r[k] > 0) == high]
                out[side + "_n"] = len(bucket)
                for a in (
                    "base_continued",
                    "base_late",
                    "prior_funds",
                    "base_fund_during",
                    "base_fund_after",
                ):
                    scale = 100 if a == "base_continued" else 1
                    out[side + "_" + a] = pretty(
                        scale * np.mean([r[a] for r in bucket])
                    )
            for a in (
                "base_continued",
                "base_late",
                "prior_funds",
                "base_fund_during",
                "base_fund_after",
            ):
                out["gap_" + a] = pretty(out["strong_" + a] - out["rest_" + a])
            yield out


def background(seed, mode):
    path = folder(seed) / ("background-" + mode)
    hashes = read(path / "background-verified.json")
    require(
        all(digest(path / k) == v for k, v in hashes.items()), "different background"
    )
    return np.load(path / "tape.npy", mmap_mode="r")


def panel(switched):
    setups = []
    if switched:
        setups = [(s, k) for s in CHECK_SEEDS for k in SWITCHES]
    else:
        setups = [(s, "active") for s in (*SEEDS, *EXTRA)]
        setups.extend(
            (ORIGINAL, k) for k in ("passive", "solo-tide", "solo-north", "solo-south")
        )
    ccs, groups, audits, desks = [], [], [], []
    for seed, mode in setups:
        base = folder(seed)
        if mode == "active":
            loc = base / "tape.npy"
            require(
                digest(loc) == read(base / "ready.json")["files"][str(loc)],
                "archived tape changed",
            )
            x = np.load(loc, mmap_mode="r")
        elif mode in SWITCHES:
            x = background(seed, mode)
            path = base / ("background-" + mode)
            summary = read(path / "summary.json")
            rules = read(path / "regimes.json")
            rights = digest(path / "rights.json")
            if mode == "no-pairs":
                hold = base / "background-hold"
                ref = read(hold / "regimes.json")
                require(
                    all(
                        ref[k] == rules[k]
                        for k in ("opening", "scale", "factors", "segments")
                    ),
                    "unexpected income paths",
                )
                require(rights == digest(hold / "rights.json"), "different rights")
            audits.append(
                {
                    "seed": seed,
                    "mode": mode,
                    "accounts": summary["accounts"],
                    "trades": summary["trades"],
                    "audits": summary["audits"],
                    "engine_seconds": pretty(summary["engine_seconds"]),
                    "through_report_seconds": pretty(summary["through_report_seconds"]),
                    "pairs": len(rules["pairs"]),
                    "rights": rights,
                    "tape": digest(path / "tape.npy"),
                    "binary": read(base / "source.manifest.json")["binary"],
                }
            )
        else:
            x = archive(seed, mode)
        prices = prices_for_windows(x)
        z = no_buyer(x, prices, seed)
        if seed in EXTRA and mode == "active":
            ids = {
                (r["stock"], r["t"])
                for r in read(base / "range-inputs.json")
                if r["clock"] and r["state"] == 1
            }
            require(ids == {(r["stock"], r["t"]) for r in z}, "up membership")
            desks.extend(trades_outside_pair(seed, x, z))
        header = {"seed": seed, "mode": mode}
        ccs.extend({**header, **r} for r in correlations_by_window(x, prices))
        groups.extend({**header, **r} for r in compare(z))
        print(seed, mode, len(z), flush=True)
    prefix = "switch-" if switched else ""
    save_csv(STUDY / (prefix + "correlations.csv"), ccs)
    save_csv(STUDY / (prefix + "natural.csv"), groups)
    if switched:
        save_csv(STUDY / "switch-audit.csv", audits)
    else:
        save_csv(STUDY / "desk-flow.csv", desks)


BOOK = (
    "buy",
    "sell",
    "rest_buy",
    "rest_sell",
    "raise_bid",
    "lower_ask",
    "lose_bid",
    "lose_ask",
    "hit",
    "lift",
)
PHASES = (("prior", -16, 0), ("during", 0, 16), ("after", 16, 64))


def trades_outside_pair(seed, x, q):
    """Which desks contribute to net demand for an advancing stock in S1..S4?"""
    for name, strong in (("strong", True), ("rest", False)):
        group = [r for r in q if r["stock"] < 4 and (r["outside"] > 0) == strong]
        require(group, "missing out-of-pair group")
        for (phase, i, j), field in zip(
            PHASES, ("prior_funds", "base_fund_during", "base_fund_after"), strict=True
        ):
            totals = np.zeros(len(FUND_NAMES), np.int64)
            for r in group:
                t = r["t"] + 1
                flow = x[r["stock"], t + i : t + j, 5:].sum(0)
                require(flow.sum() == r[field], "focal fund totals")
                totals += flow
            yield {
                "seed": seed,
                "outside": name,
                "phase": phase,
                "n": len(group),
                **dict(zip(FUND_NAMES, totals.tolist(), strict=True)),
                "all": int(totals.sum()),
            }


def role_row(book, groups, name):
    indexes = [
        i
        for i, role in enumerate(groups)
        if name == "all" or role == name or name == "funds" and role.startswith("fund_")
    ]
    totals = book[:, indexes].sum(1)
    d = dict(zip(BOOK, totals.tolist(), strict=True))
    d["taker"] = d["buy"] - d["sell"]
    d["rest"] = d["rest_buy"] - d["rest_sell"]
    d["net"] = d["taker"] + d["rest"]
    return d


def role_tables():
    """Use original paths only. A branch contains no group detail for ordinary accounts."""
    totals = defaultdict(list)
    for seed in SEEDS[1:]:
        q = [r for r in data(seed) if r["state"] == 1]
        for s, stock in enumerate(NAMES):
            with np.load(ledgers(seed) / (stock + ".npz")) as z:
                groups = z["groups"].tolist()
                bars = np.stack(
                    [
                        z[k]
                        .reshape(500, DAY // BAR, -1)[:, :SESSION]
                        .reshape(500 * SESSION, -1)
                        for k in BOOK
                    ],
                    axis=1,
                )
            for r in q:
                if r["stock"] != s:
                    continue
                cursor = r["t"] + 1
                for phase, i, j in PHASES:
                    raw = bars[cursor + i : cursor + j].sum(axis=0)
                    ledger = {
                        k: role_row(raw, groups, k) for k in ("all", "funds", *groups)
                    }
                    check = {
                        "prior": "prior_funds",
                        "during": "base_fund_during",
                        "after": "base_fund_after",
                    }[phase]
                    require(
                        ledger["funds"]["net"] == r[check]
                        and ledger["all"]["net"] == 0,
                        "fund balances",
                    )
                    if phase != "prior":
                        require(
                            ledger["all"]["taker"] == r["base_active_" + phase],
                            "active side",
                        )
                    for tag in (
                        "all",
                        "continued" if r["base_continued"] else "not_continued",
                    ):
                        for role, v in ledger.items():
                            totals[
                                tag, phase, "up" if r["peers"] > 0 else "rest", role
                            ].append(v)
    out = []
    for (tag, phase, signal, role), q in sorted(totals.items()):
        avg = {k: pretty(np.mean([r[k] for r in q])) for k in q[0]}
        out.append(
            {
                "original_path": tag,
                "phase": phase,
                "signal": signal,
                "role": role,
                "n": len(q),
                **avg,
            }
        )
    save_csv(STUDY / "old-orders.csv", out)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--switch", action="store_true")
    parser.add_argument("--orders", action="store_true")
    options = parser.parse_args()
    if options.orders:
        role_tables()
    else:
        panel(options.switch)
