"""Private cost memory and accelerated rallies. Batch research, no live trading."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, replace
from pathlib import Path

from dividend_lab import DEFAULT, batch_options, digest
from dividend_reversals import ECONOMIC, Run, batch, check_files, verify
from dividend_turn_metrics import require
from dividend_windows import read

# random.Random(8081222).sample(range(100000001,999999999),96).
# Disjoint from pilots, and from all published seeds of the previous study.
SEEDS = (
    584150409,
    341195536,
    187221409,
    417310755,
    187609079,
    543282643,
    510252309,
    166439467,
    721240597,
    640485937,
    390415855,
    601220178,
    253750701,
    239493623,
    932500257,
    310797008,
    875485714,
    496860244,
    982229213,
    282030315,
    307853807,
    607323553,
    362738091,
    190642077,
    938100084,
    859369234,
    936106165,
    604750905,
    658085212,
    304675311,
    307691748,
    297328787,
    121011999,
    184538027,
    448384901,
    233428127,
    417511379,
    703410873,
    189077371,
    289224399,
    899664957,
    534408403,
    602132543,
    422134982,
    141466642,
    932703283,
    150956561,
    431395857,
    630974221,
    217573888,
    648800201,
    388473633,
    307800719,
    373749959,
    679372876,
    947898292,
    782922324,
    360563556,
    309222203,
    720960106,
    766138313,
    594926207,
    420320477,
    819184079,
    153076744,
    715071895,
    945585760,
    141925998,
    545866121,
    818243561,
    554826601,
    155867237,
    185820067,
    575428050,
    160316184,
    356462192,
    659483596,
    216526069,
    929582650,
    256565692,
    339040827,
    861427246,
    363935284,
    989676308,
    373184356,
    641463798,
    896719149,
    152090229,
    800782893,
    670087646,
    772301944,
    718132786,
    404369737,
    159998986,
    979675264,
    616118204,
)
PRIMARY = SEEDS[:48]
SENSITIVITY = SEEDS[48:72]
REPEAT = SEEDS[72:]

# Fresh long-run holdout, random.Random(783451226).sample(range(2000000000,2147483647),8).
PERSISTENCE = (
    2017627889,
    2049790587,
    2010995310,
    2067549853,
    2015111236,
    2133621417,
    2138644046,
    2146685910,
)

# Independent follow-up to exploratory high-diffusion runs on 85201..85204.
# random.Random(20261222001).sample(range(1000000001,1999999999),48)
DIFFUSION = (
    1092823699,
    1032763477,
    1369689045,
    1916768806,
    1620130959,
    1961358464,
    1372670742,
    1428791270,
    1724949437,
    1130490354,
    1659941249,
    1803589430,
    1582015668,
    1699163785,
    1969152828,
    1800792320,
    1951217139,
    1574734212,
    1916667012,
    1707621406,
    1982956570,
    1994865031,
    1568923590,
    1972491085,
    1597378075,
    1963504455,
    1922413453,
    1923914214,
    1590912112,
    1805050213,
    1009941367,
    1153819639,
    1205333636,
    1747526684,
    1532211078,
    1862115956,
    1891224593,
    1422931984,
    1866058286,
    1045694839,
    1711305944,
    1313847435,
    1712549924,
    1310334343,
    1861986506,
    1414635455,
    1603406186,
    1584296021,
)


@dataclass(frozen=True)
class Market(Run):
    pct: int = 60
    trend: int = 65
    holders: int = 0
    hold: bool = False
    freeze: bool = False
    premium: int = 0
    release_from: int = 0
    rush: int = 0
    short: bool = False
    ioc: bool = False
    rotate: bool = False
    fast_pct: int | None = None
    post: int = 50
    cap: int = 300
    budget: int = 100
    rush_from: int = 0
    exit_from: int = 0
    # Ex post identifier of the first eligible stock. Never passed to an agent.
    selected: int = -1

    @property
    def variant(self):
        return "chart-only" if self.case in ("diffuse", "jump") else super().variant

    def source(self):
        if self.case not in ("diffuse", "jump"):
            return super().source()
        neutral = replace(self, case="neutral").source()
        require(neutral.count("shocks = []") == 1, "unexpected neutral world")
        schedule = ",lag=60,ramp=550" if self.case == "diffuse" else ""
        return neutral.replace(
            "shocks = []", 'shocks = [{stock="S3",tick=500,delta=35' + schedule + "}]"
        )

    def args(self):
        args = super().args()
        if self.flows:
            args.append("--pressure-log")
        if self.holders:
            args += [
                "--holders-pct",
                self.holders,
                "--release",
                "hold" if self.hold else "sell",
            ]
            if self.freeze:
                args.append("--freeze-locked")
            if self.premium:
                args += ["--release-premium-bps", self.premium]
            if self.release_from:
                args += ["--release-from", self.release_from]
        if self.rush:
            args += [
                "--rush-pct",
                self.rush,
                "--rush-post-bps",
                self.post,
                "--rush-cap-bps",
                self.cap,
                "--rush-budget-pct",
                self.budget,
                "--rush-exit",
                "rotate" if self.rotate else "fast",
            ]
            if self.ioc:
                args.append("--rush-ioc")
            if self.fast_pct is not None:
                args += ["--rush-fast-pct", self.fast_pct]
            if not self.short:
                args.append("--rush-breakout")
            if self.rush_from:
                args += ["--rush-from", self.rush_from]
            if self.exit_from:
                args += ["--rush-exit-from", self.exit_from]
        return list(map(str, args))

    @property
    def files(self):
        return super().files + (("pressure.json",) if self.flows else ())

    @property
    def adaptive(self):
        payload = super().adaptive
        if self.holders or self.rush:
            payload["pressure"] = {
                "holders_pct": self.holders,
                "release": bool(self.holders and not self.hold),
                "release_from": self.release_from,
                "premium_bps": self.premium,
                "freeze": self.freeze,
                "rush_pct": self.rush,
                "post_bps": self.post if self.rush else 0,
                "cap_bps": self.cap,
                "budget_pct": self.budget,
                "ioc": self.ioc,
                "breakout": bool(self.rush and not self.short),
                "rush_from": self.rush_from,
                "fast_exit": bool(self.rush and not self.rotate),
                "fast_exit_from": self.exit_from or self.rush_from,
            }
            if self.fast_pct is not None:
                payload["pressure"]["fast_pct"] = self.fast_pct
        return payload


def main_arms(seed, case="fixed"):
    base = Market(seed, case, "original")
    rush = replace(base, arm="breakout", rush=100)
    return {
        "original": base,
        "hold": replace(base, arm="hold", holders=50, hold=True),
        "release": replace(base, arm="release", holders=50),
        "ioc": replace(rush, arm="ioc", ioc=True),
        "rotate": replace(rush, arm="rotate", rotate=True),
        "breakout": rush,
        "joint": replace(rush, arm="joint", holders=50),
    }


# Untouched markets for the end-of-run contrast found in the two long cohorts.
LATE_SEEDS = tuple(range(37100001, 37100017))
HORIZON_SEEDS = tuple(range(37200001, 37200011))


def jobs(plan, *, audit=False):
    if plan in ("core", "repeat"):
        for seed in PRIMARY if plan == "core" else REPEAT:
            yield from main_arms(seed).values()
    elif plan == "checks":
        sample = main_arms(85201)["joint"]
        yield replace(sample, arm="normal", flows=False)
        yield sample
        if audit:
            yield replace(sample, arm="audit", audit=True)
            yield replace(sample, arm="parallel", audit=True, threads=4)
        yield main_arms(sample.seed)["original"]
    elif plan == "timing":
        for i in range(3):
            arms = main_arms(85201 + i)
            for n in (1, 4):
                for name in (
                    ["original", "joint"] if i % 2 == 0 else ["joint", "original"]
                ):
                    yield replace(arms[name], arm=f"{name}{n}", threads=n, flows=False)
    elif plan == "sensitivity":
        for seed in SENSITIVITY:
            m = main_arms(seed)
            r = m["breakout"]
            yield m["original"]
            yield m["release"]
            yield r
            yield replace(r, arm="short", short=True)
            yield replace(r, arm="half", budget=50)
            yield replace(r, arm="small", rush=50)
            yield replace(r, arm="tight", cap=150)
            yield replace(r, arm="wide", cap=450)
            yield replace(r, arm="later", profit=300)
            yield replace(r, arm="noprofit", profit=0)
            yield replace(m["original"], arm="noexit", profit=0)
            yield replace(m["release"], arm="freeze", freeze=True)
            yield replace(m["release"], arm="few", holders=25)
            yield replace(m["release"], arm="many", holders=75)
    elif plan == "transfer":
        for seed in SENSITIVITY:
            for case in ("quiet", "flat", "step"):
                m = main_arms(seed, case)
                yield m["original"]
                yield m["breakout"]
                yield m["joint"]
    elif plan == "diffusion":
        for seed in DIFFUSION:
            for case in ("neutral", "jump", "diffuse"):
                m = main_arms(seed, case)
                yield m["original"]
                yield m["breakout"]
                if case == "diffuse":
                    yield m["ioc"]
                    yield m["rotate"]
                    yield m["joint"]
                    yield replace(m["breakout"], arm="noprofit", profit=0)
    elif plan == "depth":
        # Reassign the same 600 spread accounts, leaving the 600 potential
        # chasers and the other 2,800 ordinary accounts untouched.
        for seed in DIFFUSION:
            m = main_arms(seed, "diffuse")
            for pct in (0, 100):
                for arm in ("breakout", "ioc"):
                    yield replace(m[arm], arm=f"{arm}{pct}", makers=pct)
    elif plan == "horizon":
        # Same quiet, protected portfolios as the speed study. Keep attribution
        # for every stock and do not mix audit or verification runs into the ten.
        for seed in HORIZON_SEEDS:
            yield Market(
                seed, "quiet", "protect", ticks=15000, holders=50, hold=True, rush=100
            )
    elif plan == "late":
        for seed in LATE_SEEDS:
            for case in ("fixed", "quiet"):
                m = main_arms(seed, case)
                arms = (
                    m["breakout"],
                    replace(m["joint"], arm="protect", hold=True),
                    m["joint"],
                    replace(m["joint"], arm="switch", release_from=4000),
                )
                for arm in arms:
                    yield replace(arm, ticks=6000)
    elif plan == "long":
        for seed in SENSITIVITY[:8]:
            m = main_arms(seed)
            for name in ("original", "release", "breakout", "joint"):
                yield replace(m[name], ticks=6000)
    elif plan in ("participation", "persistence"):
        for seed in SENSITIVITY[:8] if plan == "participation" else PERSISTENCE:
            m = main_arms(seed)
            # Complete both four-arm comparisons on the original eight seeds;
            # run all eight arms for a new set of markets.
            if plan == "persistence":
                for name in ("original", "release", "breakout", "joint"):
                    yield replace(m[name], ticks=6000)
            yield replace(m["hold"], ticks=6000)
            yield replace(m["release"], arm="few", ticks=6000, holders=25)
            yield replace(m["joint"], arm="protect", ticks=6000, hold=True)
            yield replace(m["joint"], arm="quarter", ticks=6000, holders=25)
    else:
        raise ValueError(plan)


def validate_log(folder, m, u):
    series = read(folder / "pressure.json")
    bars = read(folder / "bars.json")["bars"]
    require(u["pressure_log"] and len(series) == 10, "expected pressure ledger")
    if m.fast_pct is not None or "fast" in u["cohorts"]:
        fast = u["cohorts"]["fast"]
        chasers = u["cohorts"]["chasers"]
        rate = m.fast_pct if m.fast_pct is not None else 0 if m.rotate else 100
        require(
            0 <= fast <= chasers
            and (rate != 0 or fast == 0)
            and (rate != 100 or fast == chasers),
            "invalid fast-exit assignment",
        )
    for n, p, eligible in (
        ("chasers", m.rush, m.pct * 10),
        ("holders", m.holders, 3000 - 10 * m.pct),
    ):
        count = u["cohorts"][n]
        require(
            0 <= count <= eligible
            and (p != 0 or count == 0)
            and (p != 100 or count == eligible),
            f"unexpected cohort {n}",
        )
    for col, log in zip(bars, series, strict=True):
        locked = qualified = basis = recovered = released = buy = out = 0
        for b, r in zip(col, log, strict=True):
            locked += r["entered"] - r["ended"]
            qualified += r["qualified"] - r["unqualified"]
            basis += r["qualified_basis_delta"]
            recovered += r["recovered"]
            released += r["release_filled"]
            buy += r["chase_filled"] + r["chase_passive"]
            out += r["sprint_filled"]
            require(
                0 <= qualified <= locked <= 402000
                and ((basis > 0) == (qualified > 0))
                and basis >= 0
                and released <= recovered
                and 0 <= r["recovered"] <= r["unqualified"]
                and r["recovered_age_qty"] >= 40 * r["recovered"],
                f"cost ledger {folder}",
            )
            sell = b["volume"] - r["buy_taker"]
            require(
                0 <= r["buy_taker"] <= b["volume"]
                and r["chase_filled"] <= min(r["buy_taker"], r["chase_offered"])
                and r["chase_passive"] <= sell
                and r["release_filled"] + r["sprint_filled"] <= sell
                and r["release_filled"] <= r["release_offered"]
                and r["sprint_filled"] <= r["sprint_offered"],
                "invalid execution totals",
            )
            require(
                r["release_floor"] >= 0
                and r["within_1pct"] + r["above_2pct"] <= r["release_filled"]
                and sum(r["release_to_" + g] for g in ("earners", "trend", "fade"))
                <= r["release_filled"]
                and r["chase_from_earners"] <= r["chase_filled"]
                and r["sprint_to_earners"] + r["sprint_to_fade"] <= r["sprint_filled"],
                "invalid buyer or cost",
            )
            require(
                not r["release_offered"]
                or (m.holders and not m.hold and b["end"] >= m.release_from),
                "early release",
            )
            require(
                not r["sprint_offered"]
                or (
                    m.rush
                    and not m.rotate
                    and m.fast_pct != 0
                    and b["end"] >= max(m.exit_from, m.rush_from)
                ),
                "early exit",
            )
            require(
                not r["chase_offered"] or (m.rush and b["end"] >= m.rush_from),
                "early buy",
            )
            require(
                not (m.ioc and r["chase_passive"])
                and r["two_sided"] <= r["samples"]
                and r["at_capacity"] <= r["rush_decisions"],
                "inconsistent book",
            )
        if m.threads == 1:
            require(out <= buy, "unfunded fast exit")


def validate_run(folder, m):
    u = verify(folder, m)
    if m.flows:
        validate_log(folder, m, u)
    return u


def verify_checks(out, rows):
    arms = ["normal", "joint"]
    if "fixed-audit-85201" in rows:
        arms.append("audit")
    for k in ECONOMIC:
        require(
            len({rows[f"fixed-{arm}-85201"]["hashes"][k] for arm in arms}) == 1,
            "attribution changed market",
        )
    if "audit" not in arms:
        return
    for k in ("pressure.json", "flows.json"):
        require(
            rows["fixed-joint-85201"]["hashes"][k]
            == rows["fixed-audit-85201"]["hashes"][k],
            "audit changed ledger",
        )


FORKS = {"forks": "core", "repeat-forks": "repeat"}
# Post-hoc mechanism tests. Keep the original paired experiment immutable.
BIDS = {"bids": "core", "repeat-bids": "repeat"}
BRANCHES = FORKS | BIDS


def forks(study, binary, plan):
    from dividend_pressure_metrics import anchor

    root = study / BRANCHES[plan]
    manifest = read(root / "manifest.json")
    require(
        manifest["binary"] == binary, "same executable required for paired histories"
    )
    for m in jobs(BRANCHES[plan]):
        if plan in BIDS and m.arm != "original":
            continue
        if m.arm not in ("hold", "rotate", "original"):
            continue
        check_files(root, manifest, m)
        hit = anchor(root / m.name, m.arm)
        if hit is None:
            continue
        i, s = hit
        t = (i + 1) * 20
        if plan in BIDS:
            on = replace(m, rush=100, rush_from=t, selected=s)
            yield replace(on, arm="penny", post=1)
            yield replace(on, arm="modest", post=25)
            yield replace(on, arm="slow", rotate=True)
            yield replace(on, arm="slowtake", rotate=True, ioc=True)
        elif m.arm == "hold":
            on = replace(m, arm="unlock", hold=False, release_from=t, selected=s)
            yield on
            yield replace(on, arm="premium", premium=200)
        elif m.arm == "rotate":
            yield replace(m, arm="fast", rotate=False, exit_from=t, selected=s)
        else:
            on = replace(m, arm="join", rush=100, rush_from=t, selected=s)
            yield on
            yield replace(on, arm="take", ioc=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--plan",
        choices=(
            "core",
            "repeat",
            "sensitivity",
            "transfer",
            "diffusion",
            "depth",
            "long",
            "late",
            "horizon",
            "participation",
            "persistence",
            "checks",
            "timing",
            *BRANCHES,
        ),
        required=True,
    )
    parser.add_argument("--exe", type=Path, default=DEFAULT)
    parser.add_argument("--workers", type=int, default=1)
    args = batch_options(parser, ("checks",))
    study = args.out.resolve()
    exe = args.exe.resolve(strict=True)
    binary = digest(exe)
    plans = list(
        forks(study, binary, args.plan)
        if args.plan in BRANCHES
        else jobs(args.plan, audit=args.audit)
    )
    batch(
        study,
        args.plan,
        plans,
        args.workers,
        exe,
        binary,
        validate_run,
        verify_checks,
        timeout=900 if args.plan == "horizon" else 120,
        audit=args.audit,
    )


if __name__ == "__main__":
    main()
