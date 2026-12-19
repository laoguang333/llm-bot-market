"""Whole-seed resampling and common scenario checks."""

import json
import random
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from ..scenario import Scenario

REASONS = ("chase", "stop", "bank", "margin", "rotate", "quote", "passive")
REPETITIONS = 4000


@lru_cache(maxsize=8)
def draws(n):
    rng = random.Random(734891)
    return [rng.choices(range(n), k=n) for _ in range(REPETITIONS)]


def interval(items):
    """Ratio of totals, not the unweighted mean of within-seed ratios."""
    grouped = defaultdict(list)
    for seed, x in items:
        if x is not None:
            grouped[seed].append(x)
    if not grouped:
        return [None, None]
    values = [grouped[k] for k in sorted(grouped)]
    sizes = [len(v) for v in values]
    sums = [sum(v) for v in values]
    boot = sorted(
        sum(sums[i] for i in idx) / sum(sizes[i] for i in idx)
        for idx in draws(len(values))
    )
    return [boot[REPETITIONS // 40], boot[-REPETITIONS // 40 - 1]]


def records(directory):
    paths = sorted(Path(directory).glob("*.json"))
    if not paths:
        raise ValueError(f"no cases in {directory}")
    for path in paths:
        yield json.loads(path.read_bytes())


def check_scene(data, anchor="normal", execution="curve", handover=False):
    code, job = data["code"], data["job"]
    seed = job["seed"]
    if (
        data["minutes"] != 480
        or data["anchor"] != anchor
        or data["handover"] != handover
        or job != Scenario(code, seed, execution=execution).job(job["audit"])
    ):
        raise ValueError(f"different background or time horizon {code} {seed}")
    return code, seed
