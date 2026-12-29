"""Build an offline navigator for local league runs. No server or telemetry."""
import argparse
import json
from pathlib import Path

from .league import DOC, read, outcome, stress
from .league_report import audit, record, uncovered_zero


def card(d,root):
    r=d["round"]
    key=f"a{r:03}"
    seeds=d["seeds"]
    image=None
    for folder in (root/key).glob("*"):
        if ((folder/"comparison.png").exists() and (folder/"scores.json").exists() and
            read(folder/"scores.json")["seeds"]==seeds):
            image=(folder/"comparison.png").relative_to(root).as_posix()
            break
    x=record(d)
    cases=[]
    for seed,g,k in zip(seeds,d["samples"],d["impact"]):
        cases.append(dict(seed=str(seed), nav=[round(v/g["start"]*100,5) for v in g["daily_equity"]],
                          ret=outcome(g),fees=g["fees"]/100,vol=g["volume"],dd=g["max_drawdown"],
                          cost=g["exit_cost"]/100,left=g["exit_uncovered"],inventory=sum(g["closing_shares"]),
                          impact=k["price_gap"],stress=stress(g),zero=uncovered_zero(g)))
    return {**x,"image":image,"samples":cases,"groups":d["group_net"],"candles":d["candles"]}


def build(root):
    cards=[card(audit(read(p)),root) for p in sorted(DOC.glob("a[0-9][0-9][0-9].json"))]
    if not cards:
        raise ValueError("No admitted rounds")
    template=Path(__file__).with_suffix(".html").read_text(encoding="utf8")
    data=json.dumps(cards,ensure_ascii=False,allow_nan=False,separators=(",",":")).replace("<",r"\u003c")
    root.mkdir(exist_ok=True,parents=True)
    path=root/"overview.html"
    path.write_text(template.replace("/* CARDS */[]",data),encoding="utf8",newline="\n")
    print(path.resolve(),len(cards),"rounds",sum(d["image"] is not None for d in cards),"charts")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path,nargs="?",default=Path("runs/evo"))
    build(p.parse_args().root)
