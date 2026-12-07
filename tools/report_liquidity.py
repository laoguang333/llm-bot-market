"""Summarize paired liquidity-lab trials without filtering unsuccessful worlds."""
from collections import defaultdict
import gzip
import json
from pathlib import Path
from statistics import mean, stdev
import sys


def interval(values):
    # Approximate 95% paired interval across independent simulation seeds.
    m = mean(values)
    h = 1.96 * stdev(values) / len(values)**0.5 if len(values) > 1 else None
    return [round(m, 4), round(m-h, 4) if h is not None else None,
            round(m+h, 4) if h is not None else None]


def metrics(r):
    d = 1 if r["side"] == "Buy" else -1
    p = r["arrival"]
    return dict(fill=100*r["net"]/(100000*r["percent"]), range=100*(r["high"]-r["low"])/p,
                rv=r["rv_pct"], move=d*100*(r["close"]-p)/p, after=d*100*(r["after"]-p)/p,
                path=100*r["path"]/p, volume=r["turnover"], net=r["net"], gross=r["gross"],
                people=r["counterparties"], cost=d*100*(r["cash_cents"]/r["net"]/p-1) if r["net"] else None)


def load(out):
    meta = json.loads((out/"run.json").read_text("utf8"))
    c = meta["plan"]
    groups = defaultdict(dict)
    traces = []
    with gzip.open(out/"worlds.jsonl.gz", "rt", encoding="utf8") as f:
        for line in f:
            r = json.loads(line)
            if r["trace"]:
                traces.append(r)
            arm = "collar" if "collars" in c else "half_width"
            key = tuple(r[k] for k in ("side", "percent", "ticks", "size_pct", "shock", "policy", arm))
            if "queue" in c:
                key = key[:-1] + (r["delay"],r["clip"],key[-1])
            g = groups[key]
            assert r["seed"] not in g
            g[r["seed"]] = dict(**metrics(r), done=r["finished"], arrival=r["arrival"])
    assert sum(map(len,groups.values())) == meta["worlds"]
    for g in groups.values():
        assert sorted(g) == list(range(c["first_seed"], c["first_seed"]+c["seeds"]))
    return meta, groups, traces


def summarize(out):
    meta, groups, traces = load(out)
    c = meta["plan"]
    if "collars" in c:
        tables = []
        for k, g in groups.items():
            side, pct, ticks, size, shock, policy, *queue, collar = k
            free = groups[k[:-1]+(-1,)]
            assert all(g[i]["arrival"] == free[i]["arrival"] for i in g)
            tables.append(dict(side=side, percent=pct, shock=shock, policy=policy, collar=collar,
                               **(dict(delay=queue[0], clip=queue[1]) if queue else {}),
                               completed=sum(bool(r["done"]) for r in g.values()),
                               fill=interval([r["fill"] for r in g.values()]),
                               delta_fill=interval([g[i]["fill"]-free[i]["fill"] for i in g]),
                               range=round(mean(r["range"] for r in g.values()), 4),
                               shares=round(mean(r["net"] for r in g.values())),
                               people=round(mean(r["people"] for r in g.values()))))
        (out/"summary.json").write_text(json.dumps(dict(**meta, summaries=tables), indent=2)+"\n","utf8")
        return
    wide = max(c["half_width"])
    main, deadline = c["main_percent"], c["main_ticks"]
    tables = []
    for key, g in groups.items():
        side, pct, ticks, size, shock, policy, width = key
        idle = groups[key[:5]+("idle", wide)]
        assert all(g[i]["arrival"] == idle[i]["arrival"] for i in g)
        if policy not in ("sweep", "fixed", "idle") or (pct, ticks) == (main, deadline):
            done = [r for r in g.values() if r["done"]]
            summary = {k: round(mean(r[k] for r in g.values()), 4)
                       for k in ("range","rv","fill","move","after","path","volume","people","net","gross")}
            deltas = {k: interval([g[i][k]-idle[i][k] for i in g])
                      for k in ("range","rv","move","after","volume")}
            tables.append(dict(side=side, percent=pct, ticks=ticks, size=size, shock=shock,
                               policy=policy, half_width=width, completed=len(done), **summary, delta=deltas,
                               cost_completed=round(mean(r["cost"] for r in done),4) if done else None))
    grid, comparisons = [], []
    for side in c["sides"]:
        for pct in c["target_percent"]:
            for ticks in c["ticks"]:
                k = (side,pct,ticks,100,0)
                arms = [groups[k+("sweep",w)] for w in c["half_width"]]
                queue = groups[k+("fixed",0)]
                completes = [sum(r["done"] is not None for r in arm.values()) for arm in arms]
                minimum = next((w for w,n in zip(c["half_width"],completes) if n >= 0.9*c["seeds"]),None)
                grid.append(dict(side=side, percent=pct, ticks=ticks, first_half_width=minimum,
                                 completed=completes, fill=[round(mean(r["fill"] for r in arm.values()),2) for arm in arms],
                                 fixed_completed=sum(bool(r["done"]) for r in queue.values()),
                                 fixed_fill=round(mean(r["fill"] for r in queue.values()),2)))
        for pct in (5, main):
            k = (side,pct,deadline,100,0)
            a, b = (groups[k+(p,wide)] for p in ("reverse","pulse"))
            both = [i for i in a if a[i]["done"] and b[i]["done"]]
            diffs = {name: interval([a[i][name]-b[i][name] for i in a])
                     for name in ("range","rv","gross","net","fill","people")}
            comparisons.append(dict(side=side, percent=pct, **diffs, both=len(both),
                                    cost=interval([a[i]["cost"]-b[i]["cost"] for i in both]) if both else None))
    result = dict(**meta, summaries=tables, grid=grid, reverse_minus_pulse=comparisons)
    (out/"summary.json").write_text(json.dumps(result,indent=2)+"\n","utf8")
    (out/"examples.json").write_text(json.dumps(traces,separators=(",",":"))+"\n","utf8")


if __name__ == "__main__":
    if sys.platform == "win32":
        from build_release import windows_build_budget
        windows_build_budget()
    summarize(Path(sys.argv[1]))
