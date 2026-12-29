"""Fixed league evaluator. Independently verify a saved pair or reproduce a round."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from math import sqrt
from pathlib import Path
from statistics import mean, stdev
import subprocess
import time

DOC = Path("docs/dividend/research/league")
BASE = Path("crates/bots/src/dividend_lab/contest")
EXE = Path("target/aris/release/dividend-lab")
DAYS = 30
N = 5
DEV = (811, 812, 813)
SHORT = 4
RULES = dict(founders=20, amplitude=58, center=40, order="shuffle")
KEYS = ("count start pnl marked cash cash_change excess opening_shares closing_shares fees "
        "active trades volume notional taker_volume taker_notional exit_volume exit_cost "
        "exit_fees exit_uncovered exit_uncovered_mark exit_uncovered_by_stock max_drawdown "
        "daily_equity").split()


def write(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1, allow_nan=False) + "\n",
                    encoding="utf8", newline="\n")


def read(path):
    return json.loads(path.read_bytes())


def check(test, why):
    if not test:
        raise ValueError(why)


def policy(r):
    return BASE / "independent" / f"a{r:03}.rs"


def digest(path):
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def game(exe, root, r, seed, days, trial=None, rules=RULES, extra=()):
    key = f"{seed}-r{r}"
    path = root / key
    cmd = [str(exe), "--league", str(r), "--founders", str(rules["founders"]),
           "--league-order", rules["order"], "--league-amplitude", str(rules["amplitude"]),
           "--league-center", str(rules["center"]), "--seed", str(seed), "--threads", "1",
           "--ticks", str(days*1200), "--output", "summary" if trial is not None else "market",
           "--out", str(path), *extra]
    if trial is not None:
        cmd.extend(["--trial", str(trial)])
    root.mkdir(parents=True, exist_ok=True)
    log = root / (key + ".log")
    with log.open("xb") as file:
        result = subprocess.run(cmd, stdout=file, stderr=subprocess.STDOUT)
    if result.returncode:
        raise RuntimeError(str(log) + ": " + log.read_text(errors="replace")[-900:])
    return load(root, r, seed, days, trial, rules)


def load(root, r, seed, days, trial=None, rules=RULES):
    d = read(root / f"{seed}-r{r}" / "summary.json")
    m, l, c = d["contest_metrics"], d["league"], d["settings"]
    check((d["seed"], d["contest_round"], d["accounts"], d["ticks"], d["calendar_ticks"],
           d["threads"], l.get("trial"), l["founders"], l["shuffle"]) ==
          (seed, r, 4000, days*1200, 600000, 1, trial, rules["founders"], rules["order"]=="shuffle"),
          "wrong game identity")
    check(c["centers"] == [rules["center"]]*5 and c["five"]["regimes"]["amplitude"] == rules["amplitude"]
          and c["five"]["rights"] == {"pct": 60, "tenure": 12000}, "economic regime")
    check(all(v == 0 or v == [0]*5 for v in m["checks"].values()), "ledger or information error")
    groups = m["groups"]
    check(set(groups) == {"D", *(f"A{i}" for i in range(1, r+1))}, "membership")
    g0, rights = groups["D"], m["rights"]
    n = 4000-20*l["founders"]-8*(r-20)
    check(g0["count"] == n and rights["opening"] == rights["closing"] == [round(.6*n)]*5,
          "eligibility")
    check(min(rights["swaps"]) > 0 and g0["positive_dividends"] > 0 and g0["negative_dividends"] < 0,
          "rotation or dividend sign")
    check(sum(g["initial_cash"] for g in groups.values()) == 2_400_000_000 and
          [sum(g["opening_shares"][i] for g in groups.values()) for i in range(5)] == [400000]*5,
          "endowment")
    for key, g in groups.items():
        nav = g["daily_equity"]
        check(len(nav)==days+1 and nav[0]==g["start"] and nav[-1]==g["marked"] and
              g["marked"]-g["start"]==g["pnl"], "return accounting")
        if key != "D":
            k = int(key[1:])
            count = rules["founders"] if k<=20 else 8
            stake = count*(20 if k>20 and k%4==0 else 100)
            check(g["count"]==count and g["opening_shares"]==[stake]*5 and
                  g["initial_cash"]==6000*stake and g["dividends"]==g["passive_dividends"]==0,
                  f"role {key}")
    return m


def parallel(work, jobs, fn):
    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=min(jobs,len(work))) as pool:
        results = list(pool.map(fn, work))
    print(f"{len(work)} games in {time.monotonic()-start:.1f}s, {min(jobs,len(work))} workers",flush=True)
    return results


def risk(rows):
    returns = [b/a-1 for g in rows for a,b in zip(g["daily_equity"],g["daily_equity"][1:])]
    downside = sqrt(mean(min(0,x)**2 for x in returns))
    vol = stdev(returns)
    num = mean(returns)*sqrt(252)
    return dict(sharpe=num/vol if vol else 0, sortino=num/downside if downside else None,
                mean_dd=mean(g["max_drawdown"] for g in rows),
                worst_dd=max(g["max_drawdown"] for g in rows))


def outcome(g):
    return g["pnl"]/g["start"]


def stress(g):
    return (g["pnl"]-max(0,g["exit_cost"])-.10*g["exit_uncovered_mark"])/g["start"]


def overview(rows):
    return dict(net=mean(map(outcome, rows)), positive=sum(g["pnl"]>0 for g in rows),
                excess=mean(g["excess"]/g["start"] for g in rows),
                stressed=mean(map(stress,rows)), **risk(rows))


def liquidity(m):
    stocks = m["stocks"]
    return dict(two_sided=sum(s["two_sided"] for s in stocks)/sum(s["book_samples"] for s in stocks),
                spread=mean(s["mean_spread_cents"] for s in stocks),
                depth=mean(s["mean_thinner_depth"] for s in stocks),
                volume=sum(s["volume"] for s in stocks),
                close=mean(s["close_path"][-1] for s in stocks)/100)


def impact(before, after, key):
    groups = after["groups"]
    g = groups[key]
    a,b = liquidity(before),liquidity(after)
    paths = [abs(x-y)/max(1,x) for s,t in zip(before["stocks"],after["stocks"])
             for x,y in zip(s["close_path"], t["close_path"]) if x and y]
    return dict(before=a, after=b, price_gap=mean(paths), trade_share=g["trades"]/sum(
                    z["trades"] for z in groups.values())*2,
                volume_share=g["volume"]/b["volume"], taker_share=g["taker_volume"]/b["volume"],
                cash_share=g["cash"]/sum(z["cash"] for z in groups.values()),
                stock_share=sum(g["closing_shares"])/2_000_000)


def gate(stats, rows, market, best):
    problems = []
    if stats["net"]<=0 or stats["stressed"]<=0:
        problems.append("profit after fees and exit stress")
    if stats["mean_dd"]>.20 or stats["worst_dd"]>.35:
        problems.append("drawdown")
    for g in rows:
        delta = sum(g["closing_shares"])-sum(g["opening_shares"])
        if g["active"]<6 or g["trades"]<100 or (g["volume"]-abs(delta))//2<g["count"]*10:
            problems.append("two-way activity")
            break
    leader = stats["net"] > max(best,market) and stats["positive"]>=3
    quality = (stats["positive"]>=4 and stats["sharpe"]>=1.5 and
               (stats["sortino"] is None or stats["sortino"]>=2) and stats["excess"]>0)
    if not (leader or quality):
        problems.append("neither leader nor quality")
    return dict(passed=not problems, problems=problems, leader=leader, quality=quality)


def score(r, seeds, pairs):
    check(len(set(seeds))==len(pairs)==len(seeds)==N and not set(DEV).intersection(seeds), "holdout")
    key = f"A{r}"
    tables = [b["groups"] for a,b in pairs]
    rows = [t[key] for t in tables]
    stats = overview(rows)
    rates = {k:mean(outcome(t[k]) for t in tables)
             for k in ["D",*(f"A{i}" for i in range(1,r+1))]}
    market = mean(sum(u["pnl"] for u in t.values())/sum(u["start"] for u in t.values()) for t in tables)
    best = max((k for k in rates if k!=key), key=rates.get)
    result = gate(stats,rows,market,rates[best])
    return dict(round=r,seeds=seeds,days=DAYS,stats=stats,market=market,best=best,group_net=rates,
                **result, samples=[{k:g[k] for k in KEYS} for g in rows],
                impact=[impact(a,b,key) for a,b in pairs],
                swaps=[b["rights"]["swaps"] for a,b in pairs])


def charts(root,r,seeds,pairs):
    from script.dividend.contest_charts import collect, plot
    games = {f"{s}-r{k}":{"stocks":m["stocks"]} for s,pair in zip(seeds,pairs)
             for k,m in zip((r-1,r),pair)}
    report = dict(round=r,seeds=seeds,ticks=DAYS*1200,games=games)
    write(root/"report.json", report)
    records, bars, days = collect(root,report)
    plot(root/"comparison.png",bars,days,seeds[0],r)
    return [i for i in records if i["seed"]=="mean"]


def verify(root,r,seeds,rules,jobs,exe=None):
    work = [(i,s) for s in seeds for i in (r-1,r)]
    if exe:
        parallel(work,jobs,lambda p:game(exe,root,*p,DAYS,rules=rules))
    pairs = [[load(root,i,s,DAYS,rules=rules) for i in (r-1,r)] for s in seeds]
    d = score(r,seeds,pairs)
    d["rules"] = rules
    d["candles"] = charts(root,r,seeds,pairs)
    write(root/"scores.json",d)
    print(d["round"],d["passed"],d["problems"],d["stats"],"market",d["market"],
          d["best"],d["group_net"][d["best"]], flush=True)
    return d


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("round",type=int)
    p.add_argument("root",type=Path)
    p.add_argument("--jobs",type=int,default=10)
    p.add_argument("--exe",type=Path,default=EXE)
    p.add_argument("--read-only",action="store_true")
    a=p.parse_args()
    d=read(DOC/f"a{a.round:03}.json")
    check(digest(policy(a.round))==d["source_sha256"], "policy changed")
    obtained=verify(a.root,a.round,d["seeds"],d["rules"],a.jobs,None if a.read_only else a.exe)
    for k in ("stats","group_net","samples","impact","passed"):
        check(d[k]==obtained[k], f"failed to reproduce {k}")
    print("Reproduced",a.round)


if __name__=="__main__":
    main()
