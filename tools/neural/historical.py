"""Search real 1-minute antecedents, then copy one observed continuation intact."""

import argparse
import csv
import json
import os
from collections import deque
from datetime import date
from functools import cached_property
from pathlib import Path

import numpy as np
from activity_data import SOURCE, digest, duckdb, segments
from retail_data import PLAN, ROOT
from retail_run import windows_build_budget

FIRST, SPLIT, LAST = 20220101, 20261001, 20261030
LOOK, AFTER, K = 24, 5, 8
CODES = ("v", "l", "pp", "p", "bu")
# Each channel has fixed total weight, independent of the number of columns.
WEIGHTS = {
    "volume": 0.20,
    "range": 0.20,
    "path": 0.23,
    "candle": 0.12,
    "flow": 0.15,
    "macd": 0.10,
}
MODES = ("shape", "activity", "random")
OUT = ROOT / "runs/retail-retrieval"


class TooFewDates(ValueError):
    """There are too few distinct earlier trading days to provide eight choices."""


class TooFewPatterns(TooFewDates):
    """Not enough prior dates carry every pattern seen in the latest prefix."""


def trading_date(text):
    if len(text) == 8 and text.isascii() and text.isdigit():
        try:
            date(int(text[:4]), int(text[4:6]), int(text[6:]))
            return int(text)
        except ValueError:
            pass
    raise argparse.ArgumentTypeError("expected a valid date in YYYYMMDD format")


def continuous(bars, last):
    """Simulator's opening convention. For measurement only. Raw copies retain gaps."""
    z = np.asarray(bars).copy()
    z[:, 0, 0] = last
    z[:, 1:, 0] = z[:, :-1, 3]
    z[:, :, 1] = np.maximum(z[:, :, 0], z[:, :, 1])
    z[:, :, 2] = np.minimum(z[:, :, 0], z[:, :, 2])
    return z


def events(past):
    """Pre-specified, overlapping past-only groups. No selection on follow-up outcomes."""
    c = past[:, -4:, 3]
    change = np.diff(c)
    v = past[:, -3:, 4]
    h = np.maximum(past[:, -3:, 1], c[:, :-1])
    l = np.minimum(past[:, -3:, 2], c[:, :-1])
    strong = 2 * np.abs(change).sum(1) >= (h - l).sum(1)
    return {
        "all": np.ones(len(c), dtype=bool),
        "run": strong & ((change > 0).all(1) | (change < 0).all(1)),
        "surge": (np.diff(v, axis=1) > 0).all(1) & (v[:, -1] >= 2 * v[:, 0]),
        "turn": (
            (change[:, 0] * change[:, 1] > 0)
            & (change[:, 1] * change[:, 2] < 0)
            & (2 * abs(change[:, 2]) >= abs(change[:, :2].sum(1)))
        ),
    }


def event_codes(past):
    """Bits distinguish rising/falling runs, volume surges, and up/down reversals."""
    e = events(past)
    direction = np.where(past[:, -1, 3] > past[:, -2, 3], 1, 2)
    return (direction * (e["run"] + 8 * e["turn"]) + 4 * e["surge"]).astype("u1")


def channels(raw):
    """Only the 24 CLOSED candles enter the distance. No next bar or date."""
    if raw.ndim != 3 or raw.shape[1:] != (LOOK, 5):
        raise ValueError(f"expected batches of {LOOK} completed OHLCV rows")
    z = continuous(raw.astype(float), raw[:, 0, 0])
    o, h, l, c, v = z.transpose(2, 0, 1)
    r = h - l
    scale = np.maximum(1, r.mean(1))
    d = c - o
    path = [(c[:, -1] - o[:, -j]) / (scale * np.sqrt(j)) for j in (1, 2, 3, 6, 12, 24)]
    path += [np.sign(d[:, -3:]).mean(1), (d[:, -1] - d[:, -2]) / scale]
    pos = (2 * c - h - l) / np.maximum(1, r)
    wick = [
        pos[:, -1],
        pos[:, -2],
        pos[:, -3],
        (pos[:, -3:] * 0.5).sum(1),
        d[:, -1] / np.maximum(1, r[:, -1]),
        r[:, -1] / scale,
    ]
    # Relative volumes, acceleration and three-bar expansion or contraction.
    lv = np.log1p(v)
    flow = [
        lv[:, -1] - lv[:, -2],
        lv[:, -2] - lv[:, -3],
        lv[:, -1] - lv[:, -3],
        lv[:, -3:].mean(1) - lv[:, -12:-3].mean(1),
        np.sign(np.diff(v[:, -3:], axis=1)).mean(1),
    ]
    # Short finite-history MACD (6,13,5), reset at the same first open on both sides.
    fast, slow, signal = o[:, 0], o[:, 0], np.zeros(len(raw))
    hist = []
    for price in c.T:
        fast = fast + (price - fast) * (2 / 7)
        slow = slow + (price - slow) * (2 / 14)
        dif = fast - slow
        signal += (dif - signal) * (2 / 6)
        hist.append((dif - signal) / scale)

    def levels(a):
        return [np.log1p(a[:, -j:].mean(1)) for j in (1, 4, 24)]

    return np.column_stack(
        [
            *levels(v),
            *levels(r),
            *path,
            *wick,
            *flow,
            dif / scale,
            hist[-1],
            hist[-3],
            hist[-6],
        ]
    )


SIZES = (3, 3, 8, 6, 5, 4)
BOUNDARIES = np.cumsum((0, *SIZES))
ACTIVITY = int(BOUNDARIES[2])
LEVELS = (2, 5)  # 24-bar mean volume and true range
ANCHOR_WEIGHT = 3


def eligible(segment, after):
    """Indices of the first follow-up bar, with no internal session or contract gap."""
    ix = np.arange(LOOK, len(segment) - after + 1)
    return ix[segment[ix - LOOK] == segment[ix + after - 1]]


def observed_grid(past):
    """Observed spacing of prices in a prefix, invariant to level shifts. Zero if flat."""
    prices = past[:, :, :4].reshape(len(past), -1)
    return np.gcd.reduce(np.diff(prices, axis=1), axis=1)


def clock(minute):
    # Exchange minute labels use the trading day, measured from 18:00.
    t = (int(minute) + 18 * 60) % 1440
    return f"{t // 60:02}:{t % 60:02}"


def load_tape(code, first=FIRST, last=LAST):
    path = SOURCE / f"{code}.parquet"
    meta = json.loads((ROOT / f"models/retail-v2/{code}.fit.json").read_text())["data"]
    if meta["snapshot"] != PLAN["snapshot"] or digest(path) != meta["sha256"]:
        raise ValueError(f"wrong snapshot for {code}")
    with duckdb.connect(config={"threads": 1}) as db:
        a = db.execute(
            """select day, minute, contract, decision_day,
            raw_open, raw_high, raw_low, raw_close, volume_source
            from read_parquet(?) where day between ? and ? order by day, minute""",
            [str(path), first, last],
        ).fetchnumpy()
    if not (a["decision_day"] < a["day"]).all():
        raise ValueError("contract choice is not prior-day")
    segment = segments(a)[0]
    raw = np.column_stack(
        [
            a[k]
            for k in ("raw_open", "raw_high", "raw_low", "raw_close", "volume_source")
        ]
    )
    if not np.allclose(raw, np.rint(raw), atol=1e-6, rtol=0):
        raise ValueError("expected whole price ticks and lots")
    return Tape(
        code,
        a["day"],
        a["minute"],
        a["contract"],
        segment,
        np.rint(raw).astype("i8"),
        meta["sha256"],
    )


def validate(bars):
    o, h, l, c, v = bars.T
    if not (
        (h >= np.maximum(o, c)) & (l <= np.minimum(o, c)) & (v >= 0) & (l > 0)
    ).all():
        raise ValueError("invalid OHLCV rows")


class Tape:
    def __init__(self, code, day, minute, contract, segment, raw, sha):
        validate(raw)
        self.code, self.day, self.minute, self.contract = code, day, minute, contract
        self.segment, self.raw, self.sha = segment, raw, sha

    def past(self, ix):
        return self.raw[ix[:, None] + np.arange(-LOOK, 0)]

    def describe(self, index):
        return {
            "day": int(self.day[index]),
            "contract": str(self.contract[index]),
            "time": clock(self.minute[index]),
            "minute": int(self.minute[index]),
        }

    def query(self, day, time):
        ix = [
            i for i in np.flatnonzero(self.day == day) if clock(self.minute[i]) == time
        ]
        if (
            len(ix) != 1
            or ix[0] < LOOK - 1
            or self.segment[ix[0]] != self.segment[ix[0] - LOOK + 1]
        ):
            raise ValueError(
                f"need {LOOK} consecutive closed bars ending at {day} {time}"
            )
        return ix[0] + 1


class Library:
    """Exhaustive Euclidean search. First keep one best row per eligible day."""

    def __init__(self, tape, before=SPLIT, grid=None, since=FIRST):
        self.tape = tape
        self.before = min(before, SPLIT)
        self.since = since
        self.grid = grid
        ix = eligible(tape.segment, AFTER)
        self.ix = ix[
            (tape.day[ix + AFTER - 1] < self.before)
            & (tape.day[ix - LOOK] >= self.since)
        ]
        if grid is not None:
            keep = np.empty(len(self.ix), bool)
            for i in range(0, len(self.ix), 8192):
                part = slice(i, i + 8192)
                keep[part] = observed_grid(tape.past(self.ix[part])) == grid
            self.ix = self.ix[keep]
        self.days, self.starts = np.unique(tape.day[self.ix], return_index=True)
        self.ends = np.r_[self.starts[1:], len(self.ix)]
        if len(self.days) < K:
            raise TooFewDates("too few prior dates")
        x = np.empty((len(self.ix), sum(SIZES)))
        for i in range(0, len(x), 8192):
            part = slice(i, i + 8192)
            x[part] = channels(tape.past(self.ix[part]))
        self.center, self.sigma = x.mean(0), x.std(0).clip(1e-6)
        self.factor = np.sqrt(
            np.repeat(list(WEIGHTS.values()), SIZES) / np.repeat(SIZES, SIZES)
        )
        self.x = self.transform(x)
        self.norm = {
            j: np.einsum("ij,ij->i", self.x[:, :j], self.x[:, :j])
            for j in (ACTIVITY, sum(SIZES))
        }
        self.anchor_norm = ANCHOR_WEIGHT * (self.x[:, LEVELS] ** 2).sum(1)

    def transform(self, x):
        return np.clip((x - self.center) / self.sigma, -5, 5) * self.factor

    @cached_property
    def patterns(self):
        codes = np.empty(len(self.ix), dtype="u1")
        for i in range(0, len(codes), 8192):
            part = slice(i, i + 8192)
            codes[part] = event_codes(self.tape.past(self.ix[part]))
        return codes

    def find(self, past, mode="shape", used=None, rng=None, anchor=None, strict=False):
        """Return tape indices, group distances and day slots in ascending distance."""
        if mode not in MODES:
            raise ValueError(mode)
        if strict and mode != "shape":
            raise ValueError("strict pattern matching requires --mode shape")
        n = len(past)
        if used is None:
            used = np.empty((n, 0), dtype=int)
        if len(self.days) - used.shape[1] < K:
            raise TooFewDates("too few distinct dates left")
        limit = ACTIVITY if mode == "activity" else sum(SIZES)
        query = self.transform(channels(past))
        if strict:
            requested = event_codes(past)[:, None]
        if anchor is not None:
            # An extra distance to the opening regime. Dates and continuations
            # stay out of the query. Random controls ignore this term.
            opening = self.transform(channels(anchor))[:, LEVELS]
        pieces, dates = [], []
        for i in range(0, n, 64):
            part = slice(i, i + 64)
            q = query[part]
            rows = np.arange(len(q))[:, None]
            if mode == "random":
                if rng is None:
                    raise ValueError("random control needs a seeded generator")
                daily = rng.random((len(q), len(self.days)))
            else:
                # Dropping the query norm is valid only for sorting within a row.
                if anchor is not None:
                    q = q.copy()
                    q[:, LEVELS] += ANCHOR_WEIGHT * opening[part]
                dist = q[:, :limit] @ self.x[:, :limit].T
                dist *= -2
                dist += self.norm[limit]
                if anchor is not None:
                    dist += self.anchor_norm
                if strict and requested[part].any():
                    need = requested[part]
                    # A simultaneous surge and a reversal require BOTH. No
                    # constraint is added when the input carries no event.
                    dist[(self.patterns & need) != need] = np.inf
                daily = np.minimum.reduceat(dist, self.starts, axis=1)
            daily[rows, used[part]] = np.inf
            if strict and (np.isfinite(daily).sum(1) < K).any():
                raise TooFewPatterns(
                    "fewer than eight earlier days with the same patterns"
                )
            chosen = np.argsort(daily, axis=1, kind="stable")[:, :K]
            if mode == "random":
                best = rng.integers(self.starts[chosen], self.ends[chosen])
            else:
                best = np.array(
                    [
                        [
                            self.starts[j] + d[self.starts[j] : self.ends[j]].argmin()
                            for j in ids
                        ]
                        for d, ids in zip(dist, chosen, strict=True)
                    ]
                )
                del dist
            pieces.append(best)
            dates.append(chosen)
        rank = np.concatenate(pieces)
        diff = (self.x[rank] - query[:, None]) ** 2
        if anchor is not None and mode != "random":
            diff[:, :, LEVELS] += (
                ANCHOR_WEIGHT * (self.x[rank][:, :, LEVELS] - opening[:, None]) ** 2
            )
        diff[:, :, limit:] = 0
        breakdown = np.add.reduceat(diff, BOUNDARIES[:-1], axis=2)
        return self.ix[rank], breakdown, np.concatenate(dates)


def rollout(
    library, past, width, steps, mode, seed, nearest=False, anchor=False, strict=False
):
    """Each draw comes from one date. Never condition the next search on held-out bars."""
    if width not in (1, AFTER) or not 1 <= steps <= 480:
        raise ValueError("width must be 1 or 5 and steps 1..480")
    if len(library.days) < K + (steps - 1) // width:
        raise TooFewDates("too few distinct dates for the requested continuation")
    if library.grid is not None and (observed_grid(past) != library.grid).any():
        raise ValueError("initial price spacing does not match the library")
    rng = np.random.default_rng(seed)
    n = len(past)
    tape = library.tape
    path = np.empty((n, LOOK + steps, 5), dtype="i8")
    path[:, :LOOK] = past
    used = np.empty((n, 0), dtype=int)
    draws = []
    for at in range(0, steps, width):
        m = min(width, steps - at)
        ids, cost, slots = library.find(
            path[:, at : at + LOOK],
            mode,
            used,
            rng,
            past if anchor and at > 0 and mode != "random" else None,
            strict,
        )
        rank = np.zeros(n, int) if nearest else rng.integers(K, size=n)
        selection = np.arange(n), rank
        source = ids[selection]
        used = np.column_stack([used, slots[selection]])
        offset = path[:, at + LOOK - 1, 3] - tape.raw[source - 1, 3]
        copied = tape.raw[source[:, None] + np.arange(m)]
        copied[:, :, :4] += offset[:, None, None]
        path[:, at + LOOK : at + LOOK + m] = copied
        draws.append((at, m, ids, cost, rank, offset))
    return path[:, LOOK:], draws


def describe(library, past, bars, draws, j=0, top=K):
    """A self-contained explanation. Source OHLCV stays at the original price level."""
    tape = library.tape
    result = {
        "code": tape.code,
        "snapshot": PLAN["snapshot"],
        "sha256": tape.sha,
        "candidates": len(library.ix),
        "before": library.before,
        "since": library.since,
        "grid": library.grid,
        "days": len(library.days),
        "past": past[j].tolist(),
        "bars": bars[j].tolist(),
        "decisions": [],
    }
    for at, m, ids, cost, rank, offset in draws:
        candidates = []
        for r in sorted(set(range(top)) | {int(rank[j])}):
            t = ids[j, r]
            candidates.append(
                {
                    "rank": r + 1,
                    "source": tape.describe(t),
                    "last": tape.describe(t - 1),
                    "first": tape.describe(t - LOOK),
                    "raw": tape.raw[t - LOOK : t + m].tolist(),
                    "cost": cost[j, r].round(8).tolist(),
                }
            )
        result["decisions"].append(
            {
                "start": at,
                "length": m,
                "rank": int(rank[j]) + 1,
                "shift": int(offset[j]),
                "matches": candidates,
            }
        )
    return result


def lookup(
    library,
    prefix,
    origin,
    mode,
    width,
    steps,
    seed,
    nearest=False,
    anchor=False,
    strict=False,
):
    """Search a single query, keeping all provenance and the eight ranked matches."""
    if library.before > origin["day"]:
        raise ValueError("library includes dates on or after the query")
    values, draws = rollout(
        library, prefix[None], width, steps, mode, seed, nearest, anchor, strict
    )
    validate(values[0])
    result = describe(library, prefix[None], values, draws)
    result.update(
        origin=origin,
        mode=mode,
        seed=seed,
        nearest=nearest,
        anchor=anchor,
        strict=strict,
        width=width,
        channels=list(WEIGHTS),
    )
    return result


def main():
    if os.name == "nt":
        windows_build_budget()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("code", choices=CODES)
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--day", type=trading_date, help="Trading day YYYYMMDD")
    source.add_argument(
        "--csv",
        type=Path,
        help="Chronological completed open,high,low,close,volume rows",
    )
    p.add_argument("--time", help="Last CLOSED minute label HH:MM")
    p.add_argument(
        "--as-of", type=trading_date, help="Mandatory trading date of the last CSV bar"
    )
    p.add_argument("--steps", type=int, default=5)
    p.add_argument("--width", type=int, choices=(1, AFTER), default=AFTER)
    p.add_argument("--seed", type=int, default=105001)
    p.add_argument(
        "--since",
        type=trading_date,
        default=FIRST,
        help="First eligible source day YYYYMMDD",
    )
    p.add_argument("--mode", choices=MODES, default="shape")
    p.add_argument("--nearest", action="store_true", help="Always take the first match")
    p.add_argument(
        "--strict",
        action="store_true",
        help="Require matching runs, volume surges and reversals when present",
    )
    p.add_argument(
        "--anchor",
        action="store_true",
        help="Retain the opening volume and range as search criteria after the first draw",
    )
    p.add_argument(
        "--same-grid",
        action="store_true",
        help="Match the observed price spacing of the initial prefix",
    )
    p.add_argument("--output", type=Path, default=OUT / "case.json")
    a = p.parse_args()
    if (a.csv and (not a.as_of or a.time)) or (
        a.day is not None and (not a.time or a.as_of is not None)
    ):
        p.error("supply --day with --time, or --csv with --as-of")
    if not 1 <= a.steps <= 60:
        p.error("choose 1..60 output bars")
    if a.since < FIRST or a.since >= min(a.as_of or a.day, SPLIT):
        p.error(
            f"--since must be at least {FIRST} and earlier than the query and {SPLIT}"
        )
    if not 0 <= a.seed < 2**32:
        p.error("choose a seed between 0 and 4294967295")
    if a.strict and a.mode != "shape":
        p.error("--strict requires --mode shape")
    try:
        result = run_query(a)
    except (ValueError, OSError, OverflowError, csv.Error) as err:
        p.error(str(err))
    a.output.parent.mkdir(exist_ok=True, parents=True)
    a.output.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False), "utf8")
    print(
        a.code,
        result["origin"],
        "candidates",
        result["candidates"],
        "dates",
        result["days"],
    )
    print(
        "start  rank  trade_day  contract  source_time  offset  OHLCV (first copied row)"
    )
    for d in result["decisions"]:
        s = d["matches"][d["rank"] - 1]["source"]
        print(
            d["start"] + 1,
            d["rank"],
            s["day"],
            s["contract"],
            s["time"],
            d["shift"],
            result["bars"][d["start"]],
        )
    print(a.output)


def run_query(a):
    tape = load_tape(a.code)
    if a.csv:
        with a.csv.open(encoding="utf-8-sig", newline="") as f:
            rows = deque(csv.DictReader(f), maxlen=LOOK)
        if len(rows) < LOOK:
            raise ValueError(
                f"CSV needs at least {LOOK} closed consecutive one-minute candles"
            )
        fields = ("open", "high", "low", "close", "volume")
        try:
            prefix = np.array([[int(r[k]) for k in fields] for r in rows], dtype="i8")
        except (KeyError, TypeError, ValueError) as err:
            raise ValueError(
                "CSV requires integer columns " + ",".join(fields)
            ) from err
        validate(prefix)
        origin = {"day": a.as_of, "file": a.csv.name}
    else:
        t = tape.query(a.day, a.time)
        prefix = tape.raw[t - LOOK : t]
        origin = tape.describe(t - 1)
    grid = int(observed_grid(prefix[None])[0]) if a.same_grid else None
    if grid == 0:
        raise ValueError("flat input has no observed price spacing, omit --same-grid")
    library = Library(tape, origin["day"], grid, a.since)
    return lookup(
        library,
        prefix,
        origin,
        a.mode,
        a.width,
        a.steps,
        a.seed,
        a.nearest,
        a.anchor,
        a.strict,
    )


if __name__ == "__main__":
    main()
