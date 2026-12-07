"""Generate the report figure from archived results with Matplotlib."""
import json
from pathlib import Path
import sys

if sys.platform == "win32":
    from build_release import windows_build_budget
    windows_build_budget()

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import PercentFormatter
from matplotlib import font_manager

DOC = Path(__file__).resolve().parents[1]/"docs"
ink, gray, line = "#162e43", "#50677b", "#dce5eb"
teal, orange, blue = "#00796c", "#c44c1a", "#355cb1"


def chart(folder):
    def load(file):
        return json.loads((folder/file).read_text("utf8"))
    main = load("lab.json")
    queue = load("queue.json")
    sample = load("examples.json")
    for family in ("Microsoft YaHei", "Noto Sans CJK SC", "Source Han Sans SC", "SimHei"):
        if family in {f.name for f in font_manager.fontManager.ttflist}:
            plt.rcParams["font.family"] = family
            break
    plt.rcParams.update({"axes.unicode_minus":False, "font.size":11, "text.color":ink,
                         "xtick.color":gray, "ytick.color":gray, "axes.labelcolor":gray})
    fig, axes = plt.subplots(2,2,figsize=(14,9.2))
    fig.subplots_adjust(left=.084, right=.962, bottom=.11, top=.81, wspace=.28, hspace=.63)
    fig.text(.05,.935,"大额交易会扩大振幅，排队方式也会改变成交量",size=23,weight="bold")
    fig.text(.052,.875,"1,000 万股流通盘    /    目标净买入或净卖出 200 万股    /    5,000 tick    /    每组 32 个配对种子",size=12,color=gray)
    for ax in axes.flat:
        ax.spines[:].set_visible(False)
        ax.grid(axis="y",color=line,linewidth=.8)
        ax.tick_params(length=0,pad=6)
        ax.set_axisbelow(True)
    ax = axes[0,0]
    ax.set_title("01   同一种子下的三条价格路径",loc="left",pad=15,weight="bold")
    for p, label, color in [("idle","不交易",gray), ("pace","匀速买入",teal), ("adaptive","自适应买入",blue)]:
        r = next(r for r in sample if r["side"]=="Buy" and r["policy"]==p)
        series = [(t,100*(price/r["arrival"]-1)) for t,price,_ in r["series"] if t<=5000]
        xs, ys = zip(*series)
        ax.plot(xs,ys,label=label,color=color,lw=1.25)
    ax.legend(frameon=False,ncol=3,fontsize=10,loc="upper left",handlelength=1.4)
    ax.set_ylim(-2,9)
    ax.set_xlim(0,5000)
    ax.yaxis.set_major_formatter(PercentFormatter(100,decimals=0))
    ax.set_xlabel("距入场的 tick  ·  种子 48001，每 10 tick 采样")
    ax = axes[0,1]
    ax.set_title("02   全窗口平均振幅",loc="left",pad=15,weight="bold")
    for s,offset,color,label in [("Buy",-.18,teal,"建仓"),("Sell",.18,orange,"出货")]:
        rows = main["summaries"]
        vals = [next(r["range"] for r in rows if r["side"]==s and r["percent"]==20 and r["size"]==100 and not r["shock"]
                     and r["policy"]==p and r["half_width"]==150) for p in ("idle","adaptive","pace","sweep")]
        bars = ax.bar([i+offset for i in range(4)],vals,width=.33,color=color,label=label)
        ax.bar_label(bars,fmt="%.2f",padding=3,fontsize=10)
    ax.set_xticks(range(4),["不交易","自适应","匀速","扫单"])
    ax.set_ylim(0,15)
    ax.yaxis.set_major_formatter(PercentFormatter(100,decimals=0))
    ax.legend(frameon=False,ncol=2,loc="upper left",fontsize=10)
    ax.set_xlabel("逐笔最高价与最低价之差 ÷ 入场价")
    ax = axes[1,0]
    ax.set_title("03   放宽大户成交价，能多完成多少？",loc="left",pad=15,weight="bold")
    for s,color,label in [("Buy",teal,"建仓"),("Sell",orange,"出货")]:
        r = next(r for r in main["grid"] if r["side"]==s and r["percent"]==20 and r["ticks"]==5000)
        xs = main["plan"]["half_width"][:7]
        ax.plot(xs, r["fill"][:7], marker="o" if s=="Buy" else "s", ms=5, color=color, label=label)
    ax.set_xticks([0,10,25,50,75,100])
    ax.set_xlabel("扫单允许偏离入场价的上限（分，双向）")
    ax.legend(frameon=False,loc="lower right",ncol=2,fontsize=10)
    ax = axes[1,1]
    ax.set_title("04   全市场零振幅时，排队位置有多重要？",loc="left",pad=15,weight="bold")
    for s,offset,color,label in [("Buy",-.18,teal,"建仓"),("Sell",.18,orange,"出货")]:
        vals = [next(r["fill"][0] for r in queue["summaries"] if r["side"]==s and r["collar"]==0 and r["shock"]==50
                     and r["clip"]==clip and r["delay"]==delay) for clip,delay in [(None,0),(None,250),(10000,0),(10000,250)]]
        bars = ax.bar([i+offset for i in range(4)],vals,width=.33,color=color,label=label)
        ax.bar_label(bars,fmt="%.1f",padding=3,fontsize=10)
    ax.set_xticks(range(4),["整笔","整笔晚进","拆单","拆单晚进"])
    ax.set_xlabel("估值变化组  ·  晚进 250 tick，拆单每次 1 万股")
    for ax in axes[1]:
        ax.set_ylim(0,118)
        ax.set_yticks([0,25,50,75,100])
        ax.yaxis.set_major_formatter(PercentFormatter(100,decimals=0))
        ax.set_ylabel("平均任务完成比例")
    fig.text(.05,.025,"图 03 只约束大户，其他人自由成交。图 04 对所有人限价，撤销原挂单后重新排队。结果仅适用于本模拟。",color=gray,size=10)
    fig.savefig(folder/"overview.png", dpi=150)
    plt.close(fig)


if __name__ == "__main__":
    chart(Path(sys.argv[1]) if len(sys.argv)>1 else DOC/"liquidity-lab")
