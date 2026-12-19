"""The public jobs for the four-clock market. Uses only the standard library.

One scaling table, one job schema and one set of live presets. All values
passed into Rust are checked there, including cross-field constraints.
"""

import json
import os
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
BIN = ROOT / "target/release" / ("retail-lab.exe" if os.name == "nt" else "retail-lab")
MODELS = ROOT / "models"
BOOK = ROOT / "runs/retail-cohorts/book"
SCALE = json.loads((ROOT / "docs/retail-acceptance/scale.json").read_text("utf8"))
CODES = tuple(SCALE)
MODES = ("parent", "quantile", "rolling")
EXECUTIONS = ("tasks", "curve")
OPERATORS = (
    "manual",
    "random",
    "wait",
    "push",
    "follow",
    "fade",
    "ambush",
    "nudge",
    "far_random",
)
WARM_MINUTES = 30 * 156
FUNDING = 1.05
DOSE = 1

# Keep explicit zeroes for switches like timed_pct or supply_pct. False
# flags and missing options must stay absent for archived job comparisons.
_OPTIONS = (
    "policy",
    "timed_pct",
    "execution",
    "clock_weights",
    "volume_clock",
    "burst_pct",
    "deadline_ticks",
    "supply_pct",
    "display_pct",
    "history",
    "coupling",
    "shock",
    "participation",
    "activity_response",
    "quote_floor",
    "live_quotes",
)
_FLAGS = (
    "frontload",
    "plan_detail",
    "rephase",
    "excess_only",
    "retail_activity",
    "paired",
)


def spec(code, arm, seed, side, args):
    s = SCALE[code]
    # One quarter of the old population, rounded to an integral cohort. Do
    # not subtract a test trader's future volume from its counterparties.
    retail = (
        0
        if arm in ("short", "multi")
        else 4000 * max(1, round(s["population"] / 16000))
    )
    size = s["doses"][args.dose - 1]
    return {
        "seed": seed,
        "short": arm == "short",
        "retail": retail,
        "makers": 2 if arm in ("maker", "private") else 0,
        "private": arm == "private",
        "background_bps": round(10000 * (1 - retail / s["population"])),
        "direction": side,
        "dose": size,
        "capital": round(size * 5 * 1000 * args.funding),
        "warm": args.warm,
        "audit": args.audit,
        "idle_only": args.idle_only,
        **{k: v for k in _OPTIONS if (v := getattr(args, k, None)) is not None},
        **{k: True for k in _FLAGS if getattr(args, k, False)},
    }


def variant(coupling, execution="recover", pct=None, weights=None, response=4):
    """Background search and execution arguments shared by cohort trials."""
    return {
        "history": "follow",
        "participation": "relative",
        "live_quotes": 100,
        "quote_floor": 50,
        "execution": execution,
        "coupling": None if coupling == "free" else coupling,
        "activity_response": response or None,
        "timed_pct": pct,
        "clock_weights": weights,
    }


def sessions(
    clock="rolling",
    pct=None,
    pace=True,
    mode="adaptive",
    response=4,
    weights=None,
    timed=15,
    execution="tasks",
    supply=None,
    extra=False,
    ticks=None,
    display=None,
):
    return {
        **variant(
            mode,
            execution,
            timed if execution in EXECUTIONS else None,
            weights,
            response,
        ),
        "volume_clock": clock,
        "burst_pct": pct,
        "excess_only": extra,
        "supply_pct": supply,
        "display_pct": display,
        "deadline_ticks": ticks,
        "rephase": pace,
    }


def preset(mode, execution="tasks"):
    return sessions(mode, 150, extra=True, execution=execution)


def flags(options):
    """Represent shared options in the legacy experiment CLI, preserving zero."""
    out = []
    for key, value in options.items():
        if value is not None and value is not False:
            out.append("--" + key.replace("_", "-"))
            if value is not True:
                out.extend(value if isinstance(value, (tuple, list)) else [value])
    return out


@dataclass(frozen=True)
class Scenario:
    code: str = "p"
    seed: int = 111001
    mode: str = "parent"
    execution: str = "tasks"
    crowd: bool = False
    operator: str = "manual"

    def __post_init__(self):
        if self.code not in CODES or self.mode not in MODES:
            raise ValueError("未知的品种或成交量方案")
        if self.execution not in EXECUTIONS:
            raise ValueError("未知的背景执行方案")
        if type(self.crowd) is not bool or self.operator not in OPERATORS:
            raise ValueError("未知的账户或操盘方案")
        if type(self.seed) is not int or not 1 <= self.seed <= 2**31 - 1:
            raise ValueError("种子须为 1 到 2147483647 的整数")

    def roles(self):
        if self.crowd or self.operator != "manual":
            return {"roles": {"crowd": self.crowd, "operator": self.operator}}
        return {}

    def opening(self, audit=False):
        job = self.job(audit)
        return {"job": job, **self.roles()} if self.roles() else job

    def job(self, audit=False):
        args = SimpleNamespace(
            dose=DOSE,
            funding=FUNDING,
            warm=WARM_MINUTES,
            audit=audit,
            idle_only=True,
            policy="retrieval",
            **preset(self.mode, self.execution),
        )
        return spec(self.code, "private", self.seed, 1, args)
