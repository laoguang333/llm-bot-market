"""Independent replay of the v3 search. Used for auditing and held-out scoring.

The query exposes only the closed prefix and prior plan. A parent's candidates
are represented by row ids. Only after a row has been picked may its proxy
labels influence allocations. A new root set is drawn at a break in the tape.
"""

from dataclasses import dataclass

import numpy as np
from cohort_book import FIRST, KEY, NEXT, RAW, read_bank
from horizon_run import loads
from ladder_replay import allocation
from plan_stats import BARS
from retrieval_book import K, keys, search
from trajectory_audit import closed, group, projection, rejection, validate_envelope
from trajectory_book import HISTORY, MAX_CHAIN, WIDTH
from trajectory_report import TIMES
from trajectory_score import d2, relative_scale


class Archive:
    def __init__(self, folder, code):
        model = loads((folder / f"{code}.json").read_bytes())
        assert (
            model["code"] == code
            and model["version"] == 3
            and model["split"] == 20261001
        )
        self.folder = folder
        self.code = code
        self.heads = model["heads"]
        self.tables, self.curves = zip(
            *(read_bank(folder, code, i, h) for i, h in enumerate(self.heads)),
            strict=True,
        )
        self.children = [None]
        for i in range(1, 4):
            fine = self.tables[i - 1]
            ids = [self.tables[i][:, FIRST]]
            for _ in range(BARS[i] // BARS[i - 1] - 1):
                ids.append(fine[ids[-1], NEXT])
            link = np.column_stack(ids)
            assert (link >= 0).all()
            self.children.append(link)


def ranking(q, query, table, curves, head):
    roots = np.asarray(head["root_ids"], "i4")
    ids, compact = search(
        q,
        table[roots, KEY],
        table[roots, 0],
        np.array(head["centers"]),
        np.array(head["labels"]),
        WIDTH,
    )
    rows = np.where(ids >= 0, roots[ids], -1)
    macd = np.empty_like(compact)
    for start in range(0, len(rows), 512):
        sl = slice(start, start + 512)
        diff = curves[rows[sl]].astype("i4") - query[sl, None]
        macd[sl] = np.einsum("ijk,ijk->ij", diff, diff)
    cost = compact.astype("i8") + macd // 8
    sort = np.lexsort((rows, cost), axis=1)
    return (
        np.take_along_axis(rows, sort, axis=1),
        np.take_along_axis(cost, sort, axis=1),
        macd,
    )


@dataclass
class Observations:
    q: np.ndarray
    curve: np.ndarray
    previous: np.ndarray
    atr: np.ndarray
    restart: np.ndarray


class Picker:
    def __init__(self, archive, i, observations):
        self.archive = archive
        self.i = i
        self.obs = observations
        self.table = archive.tables[i]
        self.curves = archive.curves[i]
        self.best, self.cost, self.baseline = ranking(
            observations.q,
            observations.curve,
            self.table,
            self.curves,
            archive.heads[i],
        )

    def distance(self, t, vals):
        a = (self.table[vals, KEY] - self.obs.q[t]).astype("i4")
        b = self.curves[vals].astype("i4") - self.obs.curve[t]
        return (a * a).sum(-1) + (b * b).sum(-1) // 8

    def carry(self, t, last, age, cutoff):
        if self.obs.restart[t] or age >= MAX_CHAIN:
            return -1
        row = self.table[last]
        nxt = row[NEXT]
        if nxt < 0 or rejection(row[3:8], self.obs.previous[t], self.obs.atr[t - 1]):
            return -1
        return int(nxt) if self.distance(t, nxt) <= cutoff else -1

    def candidates(self, t, parents):
        links = self.archive.children[self.i + 1]
        j = t % (BARS[self.i + 1] // BARS[self.i])
        rows = links[list(parents), j]
        cost = self.distance(t, rows)
        order = np.lexsort((rows, cost))
        return tuple(rows[order].tolist()), cost[order].tolist(), j

    def select(self, mode, ranks, parent=None, logged=None, follow=True):
        """One shared query per observation, a separate cursor for every draw."""
        i = self.i
        n, paths = ranks.shape
        ids = np.zeros((n, paths), dtype="i4")
        ages = np.ones_like(ids)
        reopen = np.zeros_like(ids, dtype=bool)
        aligned = np.zeros_like(reopen)
        pools = [] if mode != "free" and i > 0 else None
        local = mode != "free" and i < 3
        size = (0, 8, 16, 24)[i]
        days = self.table[:, 0]
        for t in range(n):
            cutoff = 2 * self.cost[t, K - 1]
            base = tuple(v for v in self.best[t].tolist() if v >= 0)
            cache = {}
            carries = {}
            add = []
            populated = {}
            for s, rank in enumerate(ranks[t].tolist()):
                carry = -1
                expected = None if logged is None else logged[t][2]
                if follow and not self.obs.restart[t]:
                    state = (ids[t - 1, s], ages[t - 1, s])
                    if state not in carries:
                        carries[state] = self.carry(t, *state, cutoff)
                    carry = carries[state]
                # The very first log can inherit an unlogged warm-up case.
                if t == 0 and expected and expected["search"]["reason"] == "continue":
                    carry = expected["row"]
                choice = carry if carry >= 0 else base[rank]
                universe = base
                reason = "continue" if carry >= 0 else None
                if local:
                    p = parent[t // (BARS[i + 1] // BARS[i])][s]
                    source = (
                        p[:1] if mode in ("shared", "adaptive") else tuple(sorted(p))
                    )
                    if source not in cache:
                        cache[source] = self.candidates(t, source)
                    candidates, scores, offset = cache[source]
                    linked = self.archive.children[i + 1][p[0], offset]
                    eligible = sum(x <= cutoff for x in scores)
                    universe = candidates
                    deviation = None
                    if mode == "adaptive" and offset:
                        previous = self.archive.children[i + 1][p[0], offset - 1]
                        deviation = rejection(
                            self.table[previous, 3:8],
                            self.obs.previous[t],
                            self.obs.atr[t - 1],
                        )
                    if mode == "shared" or (
                        mode == "adaptive" and eligible and not deviation
                    ):
                        choice = linked
                        reason = "shared"
                    elif mode == "adaptive" or (not eligible and mode == "flex"):
                        choice = base[rank]
                        universe = base
                        reason = "reopen"
                        reopen[t, s] = True
                    elif carry in candidates[:eligible]:
                        choice = carry
                    else:
                        width = min(3, eligible or len(candidates))
                        choice = candidates[rank * width // K]
                        reason = "nested"
                    aligned[t, s] = choice == linked
                    if expected:
                        via = (
                            None
                            if reopen[t, s]
                            else next(
                                a
                                for a in source
                                if self.archive.children[i + 1][a, offset] == choice
                            )
                        )
                        assert expected["search"]["link"] == {
                            "parent_row": p[0],
                            "via": via,
                            "offset": offset,
                            "aligned_row": linked,
                            "options": len(source),
                            "best2": scores[0],
                            **({"deviation": deviation} if deviation else {}),
                        }
                ids[t, s] = choice
                if reason == "continue":
                    ages[t, s] = (
                        expected["search"]["age"]
                        if t == 0 and expected
                        else ages[t - 1, s] + 1
                    )
                if expected:
                    log = expected["search"]
                    assert expected["row"] == choice and log["age"] == ages[t, s], (
                        i,
                        t,
                        choice,
                        expected,
                    )
                    assert (
                        reason == log["reason"]
                        if reason
                        else log["reason"]
                        not in ("continue", "nested", "reopen", "shared")
                    )
                    assert (
                        log["fresh_row"] == base[rank]
                        and log["fresh2"] == self.cost[t, rank]
                    )
                    assert (
                        log["baseline_macd2"] == self.baseline[t, rank]
                        and log["cutoff2"] == cutoff
                    )
                if pools is not None:
                    key = (choice, universe)
                    if key not in populated:
                        pool = (
                            choice,
                            *(v for v in universe if days[v] != days[choice]),
                        )[:size]
                        populated[key] = pool
                    add.append(populated[key])
            if pools is not None:
                pools.append(add)
        return ids, pools, ages, reopen, aligned


def common_scale(archive, i, selected, own_scale, parent):
    # The chosen half-hour fixes the total activity profile; subclocks
    # retain their independent case and its proportions. All values in lots.
    source = selected
    anchor = own_scale
    if i != 3:
        parent_rows, parent_anchor = parent
        n = BARS[i + 1] // BARS[i]
        positions = np.arange(len(selected))
        clock = (positions % n).reshape((-1,) + (1,) * (selected.ndim - 1))
        source = archive.children[i + 1][parent_rows[positions // n], clock]
        anchor = parent_anchor[positions // n]
    table = archive.tables[i]
    common = table[source, 7].astype("i8")
    local = table[selected, 7].astype("i8")
    mixed = (own_scale * local + 3 * common * anchor + 2 * local) // (
        4 * np.maximum(local, 1)
    )
    return np.where(local > 0, mixed.clip(2500, 40000), own_scale), (source, anchor)


def halfhour_shape(volumes):
    v = np.asarray(volumes, dtype=np.int64)
    n = np.maximum(1, v.sum(-1, keepdims=True))
    return (v * 1_000_000 + n // 2) // n


def rank_scale(source, target):
    """One training distribution per product. Ties take their midrank."""
    values, counts = np.unique(np.asarray(source, dtype="i8"), return_counts=True)
    target = np.sort(np.asarray(target, dtype="i8").ravel())
    assert len(values) and len(target) and values[0] >= 0 and target[0] >= 0
    rank = 2 * counts.cumsum() - counts
    result = target[(rank * len(target)) // (2 * counts.sum())]
    result[values == 0] = 0
    return dict(zip(values.tolist(), result.tolist(), strict=True))


def parent_scale(segments, archive):
    minute_ids = archive.children[2][archive.children[3]]
    training = np.concatenate([s["volume"] for s in segments])
    return rank_scale(archive.tables[1][minute_ids, 7], training)


def trace_blocks(segments, histories, clock, archive):
    scale = parent_scale(segments, archive) if clock == "quantile" else None
    blocks = [
        (i, j)
        for i, s in enumerate(segments)
        for j in range(0, len(s["volume"]) // 60 * 60, 30)
    ]
    result = []
    for _, _, parent in histories[3]:
        row = parent["row"]
        ids = archive.children[2][archive.children[3][row]].ravel()
        actual = archive.tables[1][ids, 7].astype("i8")
        assert actual.shape == (30,) and actual.sum() == parent["ohlcv"][4]
        if clock in ("parent", "quantile"):
            result.extend(
                (row, j, int(v) if scale is None else scale[int(v)], None)
                for j, v in enumerate(actual)
            )
            continue
        first = parent["session"]["pool_start"]
        n = len(blocks)
        assert 0 <= first < n
        idx = first
        if clock == "matched":
            ids = (first + np.arange(min(n, 16)) * n // min(n, 16)) % n
            samples = np.stack(
                [segments[i]["volume"][j : j + 30] for i, j in (blocks[k] for k in ids)]
            )
            dist = np.abs(halfhour_shape(samples) - halfhour_shape(actual)).sum(1)
            idx = ids[dist.argmin()]
        k, j = blocks[idx]
        result.extend((k, t, segments[k]["volume"][t], first) for t in range(j, j + 30))
    return result


def audit_calendar(histories, clock, archive, pct=0, excess_only=False):
    """Tie every subperiod back to the same pre-split public activity stream."""
    info = loads((archive.folder / f"{archive.code}.sessions.json").read_bytes())
    assert info["code"] == archive.code and info["split"] == 20261001
    segments = info["segments"]
    training = np.concatenate([s["volume"] for s in segments])
    median = int(np.partition(training, len(training) // 2)[len(training) // 2])
    if excess_only:
        median *= 2
    fixed = (
        trace_blocks(segments, histories, clock, archive)
        if clock in ("parent", "quantile", "sampled", "matched")
        else None
    )
    minutes = []
    positions = []
    for minute, (_, _, case) in enumerate(histories[1]):
        a = case["session"]
        i, j = a["segment"], a["offset"]
        if fixed is not None:
            assert fixed[minute] == (i, j, a["volume"], a.get("pool_start"))
        else:
            seg = segments[i]
            assert seg["day"] < info["split"] and seg["volume"][j] == a["volume"]
        assert a["following"] is None
        if clock == "aligned":
            if minute % 60 == 0:
                assert j % 60 == 0 and len(seg["volume"]) >= j + 60
            else:
                assert positions[-1] == (i, j - 1)
        elif minute and clock == "rolling":
            k, m = positions[-1]
            if m + 1 < len(segments[k]["volume"]):
                assert (k, m + 1) == (i, j)
            else:
                assert j == 0
        positions.append((i, j))
        minutes.append(a["volume"])
    for width, records in zip(BARS, histories, strict=True):
        for n, (_, _, case) in enumerate(records):
            t = n * width // 6
            k = max(1, width // 6)
            a = case["session"]
            i, j = positions[t]
            assert (a["segment"], a["offset"]) == (i, j)
            if fixed is not None:
                assert a.get("pool_start") == fixed[t][3]
            cut = (
                t
                + (
                    30
                    if clock in ("parent", "quantile")
                    else len(segments[i]["volume"])
                )
                - j
            )
            if t + k <= len(minutes):
                assert a["volume"] == sum(minutes[t : t + k])
                expected = sum(
                    v + (max(0, v - median) * pct + 50) // 100
                    for v in minutes[t : t + k]
                )
                assert a.get("adjusted", a["volume"]) == expected
                assert a["following"] == (positions[cut][0] if cut < t + k else None)


def display_sizes(raw, case, job, bps):
    current = case.get("participation_bps", 10_000)
    if "session" in case:
        prior = case["session"]["local_bps"]
        pct = job.get("display_pct", job.get("supply_pct", 100))
        current = ((100 - pct) * prior + pct * current + 50) // 100
    scaled = (current * bps + 5000) // 10000
    return [max(1, (int(v) * scaled + 5000) // 10000) for v in raw[20:22]]


def audit_search(rows, job, archive):
    """From closed candles alone, recover global and linked candidate lists."""
    histories = group(rows)
    weights = allocation(job)
    if job.get("volume_clock"):
        audit_calendar(
            histories,
            job["volume_clock"],
            archive,
            job.get("burst_pct", 0),
            job.get("excess_only", False),
        )
    stats = {}
    parent = activity = None
    mode = job.get("coupling", "free")
    for i in reversed(range(4)):
        records = histories[i]
        bars, lines = closed(records)
        z, query = projection(bars, lines)
        head = archive.heads[i]
        table = archive.tables[i]
        q = keys(z, head["center"], head["multiplier"])
        spans = np.lib.stride_tricks.sliding_window_view(bars[:, 1] - bars[:, 2], 20)
        atr = np.maximum(20, spans[HISTORY - 20 :].sum(1))
        obs = Observations(q, query, bars[HISTORY - 1 :], atr, np.arange(len(atr)) == 0)
        picker = Picker(archive, i, obs)
        ranks = np.array([[c["search"]["fresh_rank"] - 1] for _, _, c in records])
        ids, parent, ages, reopen, aligned = picker.select(
            "free" if mode == "volume" else mode,
            ranks,
            parent,
            records,
            job["history"] == "follow",
        )
        selected = ids[:, 0]
        bank = table[selected]
        compact = d2(q, bank[:, KEY])
        curve = d2(query, archive.curves[i][selected])
        if job.get("participation") == "relative":
            expected = relative_scale(q, bank[:, KEY], head["turnover"])
            if mode == "volume":
                expected, activity = common_scale(
                    archive, i, selected, expected, activity
                )
                source, anchor = activity
                assert np.array_equal(
                    np.column_stack([source, table[source, 7], anchor]),
                    [case["search"]["activity"] for _, _, case in records],
                )
            if job.get("volume_clock"):
                assert np.array_equal(
                    expected, [c["session"]["local_bps"] for _, _, c in records]
                )
            else:
                assert np.array_equal(
                    expected, [case["participation_bps"] for _, _, case in records]
                )
        for t, (past, spec, case) in enumerate(records):
            row = bank[t]
            assert (
                row[0] == case["day"]
                and f"{archive.code}{row[1]:04d}" == case["contract"]
                and row[2] == case["ms"]
            )
            assert (
                row[3:8].tolist() == case["ohlcv"]
                and row[RAW][:16].reshape(4, 4).sum(0).tolist() == case["proxy"]
            )
            assert (
                case["search"]["compact2"] == compact[t]
                and case["search"]["macd2"] == curve[t]
            )
            assert spec["display"] == display_sizes(row[RAW], case, job, weights[i])
            assert spec["atr20"] == atr[t] and spec["radius20"] == min(
                atr[t], 2 * row[8]
            )
            if job.get("execution") == "recover":
                validate_envelope(past, spec, case, int(row[8]))
        stats[TIMES[i]] = {
            "n": len(ids),
            "continued": int((ages > 1).sum()),
            "same_parent": int(aligned.sum()),
            "reopen": int(reopen.sum()),
            "out_of_band": int(
                (compact + curve // 8 > 2 * picker.cost[:, K - 1]).sum()
            ),
        }
    return stats
