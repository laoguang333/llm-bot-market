"""Reduce private-dividend runs to reproducible research tables and a standalone chart."""
from __future__ import annotations

import argparse
from collections import defaultdict
import csv
import json
from pathlib import Path
from statistics import mean, median

from dividend_lab import SEEDS, digest, validate


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def learning(folder):
    # Preserve the distinction between center > 0 and one realized payment > 0.
    timeline = defaultdict(lambda: [0] * 6)
    visibility = defaultdict(lambda: [0] * 3)
    with (folder / "learning.csv").open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            t, s, held, n = (int(row[k]) for k in ("tick", "stock_index", "held", "n"))
            c = row["cohort"]
            if t >= 100:
                v = visibility[held]
                v[0] += n
                v[1] += float(row["sum_abs_signal_error"])
                v[2] += float(row["sum_abs_error"])
            if s > 1:
                continue
            for label in (c, "all"):
                r = timeline[(s, label, t)]
                for i, k in enumerate(("n", "positive", "expects_positive", "wrong_sign",
                                       "sum_center", "sum_estimate")):
                    r[i] += float(row[k])
    trace = {}
    for (s, label, t), (n, p, e, w, center, estimate) in sorted(timeline.items()):
        trace.setdefault(f"S{s+1}-{label}", []).append(
            [t, round(p/n, 5), round(e/n, 5), round(w/n, 5), round(center/n, 3), round(estimate/n, 3)])
    return trace, {str(h): {"count": n, "signal_mae": err/n, "estimate_mae": est/n}
                   for h, (n, err, est) in visibility.items()}


def evaluate(folder, job):
    d = read(folder / "summary.json")
    validate(folder, d["earners"], job["name"].startswith("audit"))
    if any(digest(folder / f) != h for f, h in job["hashes"].items()):
        raise ValueError(f"raw result changed in {folder}")
    b = read(folder / "bars.json")["bars"]
    groups = d["groups"]
    def total(key):
        return sum(g[key] for g in groups.values())
    def excess(g):
        return 100 * (g["marked"]-g["hold_marked"]) / g["start"]
    stats = d["stocks"]
    quarter = d["ticks"] * 3 // 4
    end = [x for series in b for x in series if x["end"] >= quarter]
    if sum(v["trades"] for series in b for v in series) != d["trades"]:
        raise ValueError(f"{folder}: bar trade count")
    for series in b:
        for v in series:
            if sum(v[k] for k in ("net_early", "net_late", "net_resilient", "net_oracle", "net_chart")):
                raise ValueError(f"{folder}: nonzero group flow")
            if v["trades"]:
                if not (v["low"] <= min(v["open"], v["close"]) <= max(v["open"], v["close"]) <= v["high"]):
                    raise ValueError("bad trade prices")
            elif any(v[k] is not None for k in ("open","high","low","close")):
                raise ValueError("fake empty bar")
    gain = total("paid") - total("passive_paid")
    seats = d["seats"]
    out = {
        "variant": d["variant"], "seed": d["seed"], "ticks": d["ticks"], "earners": d["earners"],
        "threads": d["threads"], "engine_s": round(d["engine_seconds"], 5), "wall_s": round(job["wall"], 5),
        "ring_bytes": d["sample_capacity_bytes"], "audits": d["audits"], "audit_rows": d["audited_account_ticks"],
        "trades": d["trades"], "decisions": total("decisions"), "skips": total("skipped"),
        "rejects": total("rejects"), "liquidations": total("liquidations"), "bad_debt":total("bad_debt"),
        "late_active_pct": 100*mean(v["trades"] > 0 for v in end),
        "late_turnover": mean(s["last_quarter_turnover"] for s in stats),
        "turnover": mean(s["turnover"] for s in stats),
        "two_sided_pct": 100*sum(s["two_sided"] for s in stats) / sum(s["book_samples"] for s in stats),
        "average_depth": mean(s["mean_thinner_depth"] or 0 for s in stats),
        "payout_gain_yuan": gain/100, "fees_yuan": total("fees")/100,
        "net_yuan": (total("marked") - total("hold_marked"))/100,
        "tail_imbalance": sum(s["residual_abs_shares"] for s in seats),
        "cash_per_trader_yuan": {k: mean(r["cash_change"] for r in seats if r["group"]==k)/100
                                 for k in sorted({r["group"] for r in seats})},
        "excess_pct": {k:excess(v) for k,v in groups.items()},
        "hashes": job["hashes"],
    }
    if d["variant"] in ("base", "instant", "quiet", "fixed", "clear") and d["threads"]==1:
        out["stocks"] = []
        for st, series in zip(stats, b):
            prices = {v["end"]:v["close"] for v in series}
            def change(t1,t2):
                if prices[t1] and prices[t2]:
                    return round(100*(prices[t2]/prices[t1]-1), 5)
            out["stocks"].append({
                "name": st["stock"], "min_positive":st["min_positive"], "mark_cents":st["mark"],
                "longest_empty_bars":st["longest_empty_bars"], "last_trade":st["last_trade_tick"],
                "late_turnover":st["last_quarter_turnover"], "two_sided_pct":100*st["two_sided"]/st["book_samples"],
                "min_cents":min((v["low"] for v in series if v["low"]),default=None),
                "max_cents":max((v["high"] for v in series if v["high"]),default=None),
                "first100_pct":change(499,599), "shock_pct":change(499,1399), "recovery_pct":change(1399,1999),
                "net_500_599": [sum(v["net_"+g] for v in series if 500<=v["end"]<=599)
                                for g in ("early","late","resilient","oracle","chart")],
            })
    return out, b


def reduce_runs(roots):
    results, snapshots, traces, visibility = {}, {}, {}, {}
    sources = {}
    for root in roots:
        manifest = read(root / "manifest.json")
        plan = manifest["plan"]
        sources[plan] = {k:v for k,v in manifest.items() if k!="jobs"}
        for job in manifest["jobs"]:
            name = job["name"]
            if name in results:
                raise ValueError(f"duplicate experiment {name}")
            folder = root / name
            row, bars = evaluate(folder, job)
            results[name] = row
            if name.startswith("audit-"):
                trace, signal = learning(folder)
                if name=="audit-base":
                    traces = trace
                visibility[name] = signal
            elif row["seed"]==SEEDS[0] and row["threads"]==1 and row["ticks"]==2000:
                if row["variant"]=="base":
                    snapshots["ohlc"] = [[[v[k] for k in ("open","high","low","close","volume")]
                                         + [round(v["positive_fraction"]*1000),round(v["positive_sample_fraction"]*1000)]
                                         for v in series] for series in bars]
                if row["variant"] in ("instant","quiet","clear"):
                    snapshots[row["variant"]] = [[v["close"] for v in series] for series in bars]
    return {"inputs":sources,"runs":results,"visibility":visibility}, snapshots, traces


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("roots", nargs="+",type=Path)
    p.add_argument("--out",type=Path,required=True)
    args=p.parse_args()
    records, charts, traces = reduce_runs(args.roots)
    args.out.mkdir(exist_ok=True, parents=True)
    (args.out / "results.json").write_text(json.dumps(records,ensure_ascii=False,indent=1)+"\n",encoding="utf-8")
    rows = records["runs"]
    for arm in sorted({r["variant"] for r in rows.values()}):
        group=[r for k,r in rows.items() if r["variant"]==arm and k==f"{arm}-{r['seed']}"]
        if not group:
            continue
        print(arm,len(group),*(round(mean(g[k] for g in group),4) for k in
              ("late_turnover","late_active_pct","two_sided_pct","payout_gain_yuan","fees_yuan","net_yuan")),
              {k:round(mean(g["excess_pct"][k] for g in group),4) for k in group[0]["excess_pct"]})
    for n in (4000,10000):
        bench=[r for k,r in rows.items() if k.startswith("bench-") and r["earners"]==n]
        if bench:
            print("bench",n,*(round(median(r[k] for r in bench),4) for k in ("engine_s","wall_s")))
    if traces and charts:
        template = Path(__file__).with_name("dividend_plot.html").read_text(encoding="utf-8")
        payload=json.dumps({"charts":charts,"learning":traces},separators=(",",":"))
        (args.out / "index.html").write_text(template.replace("__DATA__",payload),encoding="utf-8")


if __name__=="__main__":
    main()
