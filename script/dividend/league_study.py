"""Paired market-policy study. No strategy selection or per-strategy profitability target."""
import argparse
import csv
from pathlib import Path
from statistics import mean,median
from . import league as e
from .league_admit import RUN, name, receipt


def describe(m):
    g=m["groups"]
    d=g["D"]
    paths=[q["close_path"] for q in m["stocks"]]
    moves=[[b/a-1 for a,b in zip(p,p[1:]) if a and b] for p in paths]
    daily=[abs(x) for row in moves for x in row]
    follow=[a*b>0 for row in moves for a,b in zip(row,row[1:]) if a and b]
    opening=sum(x["initial_cash"] for x in g.values())
    paid=sum(x["fees"] for x in g.values())
    stock=lambda field:sum(d[field])/2_000_000
    cash=lambda field:d[field]/d["initial_cash"]
    return dict(**e.liquidity(m),
                start_day=mean(p[0] for p in paths)/100,
                day10=mean(p[9] for p in paths)/100,
                day20=mean(p[19] for p in paths)/100,
                daily_abs=mean(daily),daily_median=median(daily),
                daily_ge10=mean(x>=.10 for x in daily),
                daily_ge20=mean(x>=.20 for x in daily),
                daily_follow=mean(follow) if follow else 0,
                min_daily=min(x for p in paths for x in p if x)/100,
                max_daily=max(x for p in paths for x in p if x)/100,
                fees=paid,positive=d["positive_dividends"],negative=d["negative_dividends"],
                net_dividend=d["dividends"],net_cash=(d["dividends"]-paid)/opening,
                d_cash_retained=cash("cash"),
                d_stock_delta=stock("closing_shares")-stock("opening_shares"),
                d_participation=d["active"]/d["count"],
                net_market=sum(x["pnl"] for x in g.values())/sum(x["start"] for x in g.values()))


def find(root,r):
    d=e.read(receipt(r))
    for path in (root/name(r)).glob("*/scores.json"):
        scores=e.read(path)
        if scores["seeds"]==d["seeds"] and scores["passed"]:
            return path.parent
    raise FileNotFoundError(f"Specify the reproduction folder for A{r} using --reference")


def save(out,items):
    with out.open("w",encoding="utf8",newline="") as f:
        w=csv.DictWriter(f,fieldnames=list(items[0]),lineterminator="\n")
        w.writeheader()
        w.writerows({k:round(v,10) if isinstance(v,float) else v for k,v in row.items()} for row in items)


def pair_history(root, first, last, out):
    items=[]
    for r in range(first,last+1):
        ref=find(root,r)
        d=e.read(receipt(r))
        for s in d["seeds"]:
            for k in (r-1,r):
                m=e.load(ref,k,s,d["days"],rules=d["rules"])
                items.append(dict(admission=r,group_count=k,seed=s,amplitude=d["rules"]["amplitude"],
                                  center=d["rules"]["center"],**describe(m)))
    save(out,items)
    pairs=list(zip(items[::2],items[1::2]))
    for k in ("start_day","day10","day20","close","daily_ge10","daily_follow","two_sided",
              "fees","net_dividend","net_cash","d_cash_retained","d_stock_delta","volume"):
        diff=[b[k]-a[k] for a,b in pairs]
        print(k,round(mean(diff),6),"decreased",sum(v<0 for v in diff),"/",len(diff))


def study(r,ref,out,cases,exe,jobs,read_only):
    d=e.read(receipt(r))
    baseline=d["rules"]
    key=lambda z:f"{z['amplitude']}-{z['center']}"
    options=[baseline]
    for c in cases:
        a,b=map(int,c.split(":"))
        rules=dict(baseline,amplitude=a,center=b)
        if rules not in options:
            options.append(rules)
    if not read_only:
        out.mkdir(parents=True)
        e.write(out/"plan.json",dict(round=r,seeds=d["seeds"],rules=options))
        # Reuse the unchanged side, already run at admission. Match every
        # account's opening stake, calendar, decision order and clock.
        work=[(rules,s) for s in d["seeds"] for rules in options[1:]]
        e.parallel(work,jobs,lambda task:e.game(exe,out/key(task[0]),r,task[1],e.DAYS,rules=task[0]))
    rows=[]
    for opt in options:
        path=ref if opt==baseline else out/key(opt)
        for s in d["seeds"]:
            m=e.load(path,r,s,e.DAYS,rules=opt)
            if opt==baseline:
                sample=d["samples"][d["seeds"].index(s)]
                e.check(all(m["groups"][f"A{r}"][k]==v for k,v in sample.items()),"baseline mismatch")
            rows.append(dict(group_count=r,seed=s,amplitude=opt["amplitude"],center=opt["center"],
                             **describe(m)))
        items=rows[-len(d["seeds"]):]
        print(key(opt),{k:round(mean(x[k] for x in items),5) for k in
              ("close","daily_abs","daily_ge10","daily_ge20","daily_follow","net_cash","d_cash_retained",
               "two_sided","spread","depth","volume")})
    save(out/"study.csv",rows)


def chart(r,ref,out,case):
    import duckdb
    import numpy as np
    from .contest_charts import plot,read_bars
    from .market.history import Source
    d=e.read(receipt(r))
    seed=d["seeds"][0]
    amp,center=map(int,case.split(":"))
    alternative=dict(d["rules"],amplitude=amp,center=center)
    grids,titles=[],[]
    with duckdb.connect(config={"threads":2}) as con:
        for root,rules in ((ref,d["rules"]),(out/f"{amp}-{center}",alternative)):
            m=e.load(root,r,seed,d["days"],rules=rules)
            bars,_=read_bars(con,Source.read(root/f"{seed}-r{r}"),d["days"],m["stocks"])
            grids.append(bars[360])
            titles.append(f"幅度 {rules['amplitude']}　中心 {rules['center']}")
    plot(out/f"compare-{amp}-{center}.png",np.array(grids),d["days"],seed,r,panel_titles=titles)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("round",type=int)
    p.add_argument("out",type=Path)
    p.add_argument("--root",type=Path,default=RUN)
    p.add_argument("--from-round",type=int)
    p.add_argument("--reference",type=Path)
    p.add_argument("--cases",nargs="+",default=["58:50","42:40","42:50"])
    p.add_argument("--exe",type=Path,default=e.EXE)
    p.add_argument("--jobs",type=int,default=15)
    p.add_argument("--read-only",action="store_true")
    p.add_argument("--compare",metavar="AMPLITUDE:CENTER")
    a=p.parse_args()
    if a.compare:
        chart(a.round,a.reference or find(a.root,a.round),a.out,a.compare)
    elif a.from_round:
        pair_history(a.root,a.from_round,a.round,a.out)
    else:
        study(a.round,a.reference or find(a.root,a.round),a.out,a.cases,a.exe,a.jobs,a.read_only)


if __name__=="__main__":
    main()
