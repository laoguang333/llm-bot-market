"""Draw actual tape candles and the multi-season switch response from v14 wind study data."""
import argparse
import csv
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch, Rectangle
from matplotlib.ticker import MaxNLocator

from plot_beast_base_prices import NAMES
from study_beast_wind_prices import CYCLE, OUT

UP, DOWN, FLAT = "#b93e3b", "#19735c", "#626e7c"
BLUE, SHADE, INK = "#205c9c", "#e5effa", "#233444"


def candles(rows, start, end, step):
    bars = []
    for x in range(start, end, step):
        group = [rows[t] for t in range(x, min(end, x+step)) if rows[t]["fills"]]
        if group:
            bars.append((x+(step-1)/2, group[0]["open_cents"]/100,
                         max(g["high_cents"] for g in group)/100,
                         min(g["low_cents"] for g in group)/100, group[-1]["close_cents"]/100,
                         sum(g["units"] for g in group)))
    return bars


def draw(ax, bars, step):
    for x, o, h, l, c, _ in bars:
        color = UP if c > o else DOWN if c < o else FLAT
        ax.vlines(x, l, h, color=color, lw=.95, zorder=3)
        if c == o:
            ax.hlines(c, x-step*.34, x+step*.34, color=color, lw=1.4, zorder=4)
        else:
            ax.add_patch(Rectangle((x-step*.34, min(c,o)), step*.68, abs(c-o),
                                   facecolor=color, edgecolor=color, linewidth=.6, zorder=4))
    ax.autoscale_view()
    ax.yaxis.set_major_locator(MaxNLocator(nbins=4))


def style(ax):
    ax.spines[["top","right","left"]].set_visible(False)
    ax.spines["bottom"].set_color("#b9c6d1")
    ax.tick_params(length=0, pad=5)
    ax.grid(axis="y", color="#d6dfe7", lw=.5, zorder=0)
    ax.set_axisbelow(True)


def title(fig, heading, caption):
    fig.text(.075, .969, heading, va="top", size=21, weight="bold", color=INK)
    fig.text(.075, .915, caption, va="top", size=10.5, color="#506174")


def overview(series, out, seed, start):
    fig, axes = plt.subplots(5, 1, figsize=(12,9), sharex=True)
    fig.subplots_adjust(left=.11,right=.98,top=.845,bottom=.074,hspace=.21)
    title(fig, "一轮换风，五个装备盘口", f"种子 {seed}  ·  2 tick 一根 K 线  ·  元 / 件，各行独立纵轴  ·  蓝底为本品种顺风")
    for i, (kind, ax) in enumerate(zip(CYCLE, axes)):
        a = start+i*24
        ax.axvspan(a-.5, a+23.5, color=SHADE, zorder=0)
        for edge in range(start+24,start+120,24):
            ax.axvline(edge-.5, color="#9fb3c9", lw=.7, ls=":")
        draw(ax, candles(series[kind],start,start+120,2),2)
        style(ax)
        ax.set_ylabel(NAMES[kind], rotation=0, labelpad=17, fontsize=14, weight="bold")
    ax = axes[-1]
    ax.set(xlim=(start-.7,start+119.7),xticks=range(start,start+120,12),xlabel="赛季 tick")
    fig.legend(handles=[Patch(color=UP,label="收高"),Patch(color=DOWN,label="收低")],
               loc="upper right",bbox_to_anchor=(.98,.965),frameon=False,ncol=2)
    fig.savefig(out, dpi=155)
    plt.close(fig)


def detail(series, out, seed, switch):
    kind = "Leopard"
    start, end = switch-24, switch+48
    bars = candles(series[kind],start,end,1)
    fig, axes = plt.subplots(2,1,figsize=(12,6.4),sharex=True,gridspec_kw={"height_ratios":[3,1]})
    fig.subplots_adjust(left=.09,right=.98,bottom=.11,top=.795,hspace=.07)
    title(fig, "基础豹的价格与成交量", f"种子 {seed}  ·  1 tick 一根 K 线  ·  红涨绿跌  ·  蓝底为豹顺风的 24 tick")
    for ax in axes:
        style(ax)
        ax.axvspan(switch-.5,switch+23.5,color=SHADE)
        for edge in (switch-.5, switch+23.5):
            ax.axvline(edge,color=BLUE,ls="--",lw=.9)
    ax, volume = axes
    for x, label in [(switch-12,"狮顺风"),(switch+12,"豹顺风"),(switch+36,"鼠顺风")]:
        ax.text(x,1.018,label,ha="center",va="bottom",color=BLUE,transform=ax.get_xaxis_transform())
    draw(ax,bars,1)
    ax.set_ylabel("成交价（元 / 件）")
    volume.bar([b[0] for b in bars],[b[-1] for b in bars],width=.72,
               color=[BLUE if switch<=b[0]<switch+24 else "#9caebe" for b in bars])
    volume.set(xlabel="赛季 tick",ylabel="成交件数",xticks=range(start,end,6),xlim=(start-.7,end-.3))
    volume.yaxis.set_major_locator(MaxNLocator(3,integer=True))
    fig.savefig(out,dpi=155)
    plt.close(fig)


def response(summary, out):
    fig, axes = plt.subplots(1,2,figsize=(12,5.4))
    fig.subplots_adjust(left=.08,right=.97,bottom=.21,top=.735,wspace=.26)
    title(fig,"换风前后，出场和价格的反应有多大", "五个种子  ·  每点覆盖 4 tick  ·  相对价格已扣除三个风向状态不变品种的同期变化")
    xs = list(range(len(summary)))
    for ax in axes:
        style(ax)
        ax.axvspan(1.5,7.5,color="#f0f5fa",zorder=0)
        ax.set(xticks=xs,xticklabels=["−8","−4","0","+4","+8","+12","+16","+20"],
               xlabel="窗口起点（距换风的 tick）", xlim=(-.2,7.25))
    for field, ax, label in [("rel_pct",axes[0],"相对价格变化（%）"),
                             ("wind_seats_pct",axes[1],"新顺风品种出场份额（%）")]:
        control = "calm_rel_pct" if field=="rel_pct" else "calm_seats_pct"
        ax.plot(xs,[float(r[field]) for r in summary],color=BLUE,marker="o",lw=2,label="风向加成开启")
        ax.plot(xs,[float(r[control]) for r in summary],color="#626a73",marker=".",ls="--",lw=1.6,label="加成归零对照")
        ax.set_title(label,loc="left",fontsize=12,weight="bold")
    axes[0].axhline(0,color="#8e9ba6",lw=.7)
    axes[1].legend(frameon=False,fontsize=9)
    fig.text(.08,.045,"价格取各次换风的中位数，基准为换风前 4 tick。出场份额以全部实际参赛席位为分母。",color="#526272",size=9)
    fig.savefig(out,dpi=155)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data",type=Path,default=OUT)
    parser.add_argument("--out",type=Path,default=OUT)
    parser.add_argument("--seed",type=int,default=81101)
    parser.add_argument("--start",type=int,default=3600,help="first tick of a 120-tick rotation")
    args = parser.parse_args()
    if args.start % 120:
        parser.error("--start must align with the start of a full rotation")
    args.out.mkdir(parents=True,exist_ok=True)
    plt.rcParams.update({"font.sans-serif":["Microsoft YaHei","Noto Sans CJK SC","DejaVu Sans"],
                         "axes.unicode_minus":False,"axes.labelcolor":INK,"xtick.color":INK,"ytick.color":INK})
    data = {k:{} for k in CYCLE}
    with (args.data/f"{args.seed}-wind-ticks.csv").open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            tick, kind = int(row.pop("tick")), row.pop("kind")
            data[kind][tick] = {k: int(v) if v else None for k,v in row.items()}
    if args.start < 0 or args.start + 119 not in data[CYCLE[0]]:
        parser.error("requested rotation is outside the season")
    overview(data,args.out/"wind-candles-five.png",args.seed,args.start)
    detail(data,args.out/"wind-candles-leopard.png",args.seed,args.start+48)
    with (args.data/"wind-summary.csv").open(encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f) if r["seed"]=="all" and r["role"]=="incoming"]
    response(rows,args.out/"wind-switch-response.png")


if __name__ == "__main__":
    main()
