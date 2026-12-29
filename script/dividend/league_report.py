"""Rebuild cumulative admission tables from immutable receipts, without running new games."""
import argparse
import csv
from pathlib import Path
from statistics import mean

from .league import DOC, read, check, outcome, stress, digest, policy


def audit(row):
    r=row["round"]
    check(row["passed"] and row["source_sha256"]==digest(policy(r)),f"A{r} source")
    check(all(g["count"]==8 and g["start"]==(1920000 if r%4==0 else 9600000)
              for g in row["samples"]), f"A{r} stake")
    check(mean(map(outcome,row["samples"]))==row["stats"]["net"] and
          mean(map(stress,row["samples"]))==row["stats"]["stressed"],f"A{r} score")
    check(row["group_net"][f"A{r}"]==row["stats"]["net"],f"A{r} group")
    return row


def uncovered_zero(g):
    return (g["pnl"] - max(0, g["exit_cost"]) - g["exit_uncovered_mark"]) / g["start"]


def record(d):
    r=d["round"]
    samples=d["samples"]
    impact=d["impact"]
    stats=d["stats"]
    shapes=[c for c in d["candles"] if c["width"]==360]
    mean_g=lambda key:mean(g[key] for g in samples)
    mean_i=lambda key:mean(i[key] for i in impact)
    before=lambda key:mean(i["before"][key] for i in impact)
    after=lambda key:mean(i["after"][key] for i in impact)
    return dict(round=r, strategy=d["strategy"], stake=mean_g("start")//8,
                dividend_accounts=3600-(r-20)*8, variant=d["variant"],
                route="+".join(k for k in ("leader","quality") if d[k]), **stats,
                market=d["market"], strongest=d["best"], previous=d["group_net"][d["best"]],
                fees=mean_g("fees"), trades=mean_g("trades"),
                volume=mean_g("volume"), taker_volume=mean_g("taker_volume"),
                cash_change=mean_g("cash_change"), cash=mean_g("cash"),
                stock=mean(sum(g["closing_shares"]) for g in samples),
                exit_uncovered=mean_g("exit_uncovered"), exit_cost=mean_g("exit_cost"),
                uncovered_zero=mean(map(uncovered_zero,samples)),
                uncovered_zero_worst=min(map(uncovered_zero,samples)),
                trade_share=mean_i("trade_share"), volume_share=mean_i("volume_share"),
                taker_share=mean_i("taker_share"), cash_share=mean_i("cash_share"),
                stock_share=mean_i("stock_share"), price_gap=mean_i("price_gap"),
                close_pre=before("close"),close_post=after("close"),
                spread_pre=before("spread"),spread_post=after("spread"),
                depth_pre=before("depth"),depth_post=after("depth"),
                two_sided_pre=before("two_sided"),two_sided_post=after("two_sided"),
                empty_pre=shapes[0]["empty"], empty_post=shapes[1]["empty"],
                flat_pre=shapes[0]["flat"],flat_post=shapes[1]["flat"],
                reversal_pre=shapes[0]["reversal"],reversal_post=shapes[1]["reversal"],
                review=d["review"])


def save(path,rows):
    with path.open("w",encoding="utf8",newline="") as file:
        w=csv.DictWriter(file,fieldnames=list(rows[0]),lineterminator="\n")
        w.writeheader()
        w.writerows({k:f"{v:.10g}" if isinstance(v,float) else v for k,v in row.items()} for row in rows)


def export(out):
    rows=[audit(read(p)) for p in sorted(DOC.glob("a[0-9][0-9][0-9].json"))]
    check(rows and [d["round"] for d in rows]==list(range(21,21+len(rows))), "round sequence")
    seeds=[s for d in rows for attempt in [d,*d["previous_attempts"]] for s in attempt["seeds"]]
    check(len(seeds)==len(set(seeds)), "reused verification seed")
    out.mkdir(parents=True,exist_ok=True)
    records=[record(d) for d in rows]
    save(out/"admissions.csv",records)
    keys=[f"A{i}" for i in range(1,rows[-1]["round"]+1)]
    save(out/"returns.csv",[dict(round=d["round"],market=d["market"],D=d["group_net"]["D"],
                                **{k:d["group_net"].get(k) for k in keys}) for d in rows])
    lines=[f"# A21 至 A{rows[-1]['round']} 的入场成绩", "",
           f"保留原 20 种，本阶段通过 {len(rows)} 种。每行来自该轮自己的 5 个未见种子，使用 30 天独立对照。"
           "不同轮的行情和对手阵容会变化，不能将本表当作同一场排名。","",
           "[逐项指标](admissions.csv) 包含退出、费用、现金、库存、风险、价格路径、双边覆盖和 K 线复核。"
           "[各组同场净收益](returns.csv) 的空白项为尚未入场。货币为分，收益和占比为小数，五股末价以元计。"
           "点击策略名可查看种子、逐局净值与开发记录。退出压力后采用未覆盖库存折价 10% 的入场口径。"
           "详细表的 uncovered_zero 和 uncovered_zero_worst 额外给出未覆盖库存全损时的均值与最差局，这项敏感性检查不改变入场判据。","",
           "|轮次|策略|资金|净收益|同场市场|超持有|盈利局|夏普|最深回撤|退出压力后|成交量占比|价格路径差|",
           "|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for x in records:
        r=x["round"]
        stake="小额" if r%4==0 else "常规"
        lines.append(f"|{r}|[{x['strategy']}](a{r:03}.json)|{stake}|{x['net']:.2%}|{x['market']:.2%}|"
                     f"{x['excess']:.2%}|{x['positive']}/5|{x['sharpe']:.2f}|{x['worst_dd']:.2%}|"
                     f"{x['stressed']:.2%}|{x['volume_share']:.3%}|{x['price_gap']:.2%}|")
    (out/"results.md").write_text("\n".join(lines)+"\n",encoding="utf8",newline="\n")
    print(f"{len(rows)} admissions verified through A{rows[-1]['round']}, {len(seeds)} unique seeds")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("out",nargs="?",type=Path,default=DOC)
    export(p.parse_args().out)
