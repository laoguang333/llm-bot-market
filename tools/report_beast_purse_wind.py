"""Pool observed fill delays and summarize the four matched purse/wind treatments."""
import argparse
import csv
import json
import math
import os
from collections import Counter, defaultdict
from statistics import mean, median, quantiles

from run_beast_purse_wind import DEFAULT


def quantile(hist, fraction):
    rank = math.ceil(sum(hist.values()) * fraction)
    seen = 0
    for value, count in sorted(hist.items()):
        seen += count
        if seen >= rank:
            return value


def execution(group, name):
    studies = [s[name] for s in group]
    hist = Counter()
    for record in studies:
        hist.update({int(k):v for k,v in record["histogram"].items()})
    def total(key):
        return sum(r[key] for r in studies)
    return dict(attempts=total("attempts"), complete=total("complete"),
                completed_pct=100*total("complete")/total("attempts"),
                within_four_pct=100*total("within_four")/total("four_tick_eligible"),
                p50=quantile(hist,0.50), p90=quantile(hist,0.90))


def summarize(group):
    a = [s["arena"] for s in group]
    b = [s["bids"] for s in group]
    late_tables = sum(x["late_tables"] for x in a)
    samples = sum(x["samples"] for x in b)
    result = dict(prize=group[0]["purse"], wind=group[0]["period"], seasons=len(group),
                  mean_purse=sum(x["purses"] for x in a)/100/sum(x["tables"] for x in a),
                  late_purse=sum(x["late_purses"] for x in a)/100/late_tables,
                  late_stake_per_seat=sum(x["late_stakes"] for x in a)/800/late_tables,
                  late_price=mean(s["late_price_cents"] for s in group)/100,
                  late_units=mean(s["late_units"] for s in group),
                  upgrades_per_1000_seats=125*sum(x["late_upgrades"] for x in a)/late_tables,
                  materials_per_1000_seats=125*sum(x["late_materials"] for x in a)/late_tables,
                  late_entry_levels="/".join(str(x["late_entry_level"]) for x in a),
                  samples=samples, upgraded=sum(x["upgraded"] for x in b),
                  fielded=sum(x["fielded"] for x in b),
                  upgraded_pct=100*sum(x["upgraded"] for x in b)/samples,
                  fielded_pct=100*sum(x["fielded"] for x in b)/samples)
    for name in ("bids","goals"):
        result.update({name+"_"+k:v for k,v in execution(group,name).items()})
    return result


def wind_response(group):
    switches = defaultdict(dict)
    for s in group:
        for row in s["wind"]:
            switches[s["seed"],row["switch"]][row["phase"]] = row
    rows = []
    for phase in range(5):
        points = [stages[phase] for stages in switches.values()]
        returns = []
        for stages in switches.values():
            before, now = stages[0], stages[phase]
            if all((before["price"],now["price"],*before["peers"],*now["peers"])):
                # Species price relative to its own baseline and the geometric return
                # of the three species whose wind status did not change at this boundary.
                control = mean(math.log(n/b) for n,b in zip(now["peers"],before["peers"]))
                returns.append(100*math.expm1(math.log(now["price"]/before["price"])-control))
        rows.append(dict(prize=group[0]["purse"], wind=group[0]["period"], phase=phase,
                         switches=len(points), priced_switches=len(returns),
                         relative_price_pct=median(returns) if returns else None,
                         relative_p25=quantiles(returns,n=4)[0],
                         relative_p75=quantiles(returns,n=4)[2],
                         units_pct=100*sum(p["units"] for p in points)/sum(p["all_units"] for p in points),
                         seat_pct=100*sum(p["seats"] for p in points)/sum(p["all_seats"] for p in points),
                         large_bids_pct=100*sum(p["bid_count"] for p in points)/sum(p["bid_count_all"] for p in points),
                         standing_bid_qty_pct=100*mean(p["bid_qty_share"] for p in points if p["bid_qty_share"] is not None),
                         upgrade_pct=100*sum(p["upgrades"] for p in points)/sum(p["all_upgrades"] for p in points)))
    return rows


def write_rows(path, records):
    with path.open("w",newline="",encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f,fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)


def chart(root, phases):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei","Noto Sans CJK SC","DejaVu Sans"]
    fig,axes = plt.subplots(1,3,figsize=(12,4.4),layout="constrained")
    phase_labels = ["前 8–5","前 4–1","后 0–3","后 4–7","当轮末 4"]
    for ax,field,title in zip(axes,["seat_pct","large_bids_pct","relative_price_pct"],
                               ["顺风品种出场份额（%）","顺风品种大额采购挂单份额（%）","相对其他品种的价格变化（%）"]):
        for prize in ("fixed","rising"):
            for wind in (24,48):
                group = [r for r in phases if r["wind"]==wind and r["prize"]==prize]
                label = ("固定奖金" if prize=="fixed" else "递增奖金") + f" · {wind} tick"
                color = "#176c79" if prize=="fixed" else "#b45429"
                ax.plot(range(5),[r[field] for r in group],label=label,
                        color=color,
                        linestyle="-" if wind==24 else "--",marker="o" if wind==24 else "s",
                        markersize=4)
                if field=="relative_price_pct":
                    offset = (0.05 if prize=="fixed" else -0.05) + (0.10 if wind==24 else -0.10)
                    ax.vlines([i+offset for i in range(5)],[r["relative_p25"] for r in group],
                              [r["relative_p75"] for r in group],color=color,alpha=.45,lw=1.0)
        ax.axvline(1.5,color="#89959a",lw=.9)
        ax.set_xticks(range(5),phase_labels)
        ax.set_title(title,fontsize=11)
        ax.grid(axis="y",alpha=.23)
        ax.spines[["top","right"]].set_visible(False)
    axes[0].legend(frameon=False,fontsize=8)
    axes[2].set_xlabel("线为中位数，竖线为中间 50% 的换风样本",fontsize=9)
    fig.suptitle("换风前后的参赛、采购挂单和成交价",fontsize=16)
    fig.savefig(root/"wind-response.png",dpi=160)
    plt.close(fig)


def main():
    from pathlib import Path
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,default=DEFAULT)
    args=parser.parse_args()
    if os.name=="nt":
        from build_release import windows_build_budget
        windows_build_budget()
    groups=defaultdict(list)
    for f in sorted(args.root.glob("*/purse-wind-study.json")):
        s=json.loads(f.read_bytes())
        groups[s["purse"],s["period"]].append(s)
    expected={(p,w) for p in ("fixed","rising") for w in (24,48)}
    if set(groups)!=expected or len({tuple(s["seed"] for s in g) for g in groups.values()})!=1:
        parser.error("four treatments with the same seeds are required")
    comparison=[summarize(groups[k]) for k in sorted(groups)]
    wind=[r for k in sorted(groups) for r in wind_response(groups[k])]
    write_rows(args.root/"comparison.csv",comparison)
    write_rows(args.root/"wind-response.csv",wind)
    chart(args.root,wind)


if __name__=="__main__":
    main()
