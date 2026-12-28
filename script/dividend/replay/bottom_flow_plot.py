"""Plot the initial retest and subsequent response on the actual five-tick grid."""

import csv

import numpy as np

from script.dividend.replay.macd_plot import BLUE, GOLD, INK, RED, TEAL, candles_on, plt, style, tag
from script.dividend.analysis.episodes.s1_episode import DEST


def read(which, stock):
    with (DEST / f"bottom-{which}.csv").open(encoding="utf8") as f:
        return [
            r for r in csv.DictReader(f)
            if r["stock"] == stock and -35 <= int(r["offset"]) <= 60
        ]


def draw():
    fig = plt.figure(figsize=(14, 7.9), facecolor="white")
    fig.text(.05, .93, "二次探底后，原来的买家还在买吗？", weight="bold", size=22)
    fig.text(.05, .875, "每根 5 tick，零点为第二低点首次确认。浅黄色标出随后三根，底栏只统计确认时已经净买入的轮动户。", size=12)
    for j, stock in enumerate(("S1", "S2")):
        left = .065 + j * .49
        data = read("bars", stock)
        v = np.array([[int(r[k]) for k in ("open", "high", "low", "close", "volume")] for r in data])
        net = np.array([int(r["buyers"]) for r in read("flow", stock)])
        title = ("S1   恢复轮动买入的分支   ·   62 户", "S2   五股原局   ·   59 户")[j]
        fig.text(left, .804, title, weight="bold", size=14)
        fig.text(left+.405, .804, f"前三根  {sum(net[:3]):+,} 股", ha="right", color=BLUE if not j else GOLD)
        p, vol, flow = [fig.add_axes([left, y, .405, h]) for y, h in ((.449,.315),(.303,.118),(.115,.16))]
        candles_on(p, v)
        x = np.arange(len(v))
        for ax in (p, vol, flow):
            style(ax, len(v))
            ax.set_xlim(-.6, len(v)-.4)
            ax.axvspan(7.5, 10.5, color="#ffedb8", ec="none", zorder=-2)
            ax.axvline(7.5, lw=1, color=GOLD, ls="--")
        p.set_ylim(((21.91, 22.68), (29.37, 30.45))[j])
        p.axhline((22.02, 29.74)[j], color="#647887", lw=1, ls=":")
        if j:
            tag(p, 11, 29.57, "跌破 29.74", 44, -19)
            tag(p, 15, 29.95, "收回到 29.95", 9, 61)
        else:
            tag(p, 14, 22.03, "再探 22.03", 30, -16)
            tag(p, 18, 22.49, "收过 22.47", -36, 23)
        vol.bar(x, v[:,4], width=.72, color=np.where(v[:,3]>=v[:,0], RED, TEAL))
        vol.set_ylim(0,400)
        vol.set_yticks([0,150,300])
        flow.bar(x[8:], net, width=.72, color=np.where(net>0, BLUE, GOLD))
        flow.axhline(0, lw=.8, color=INK)
        flow.set_ylim(-105,105)
        flow.set_yticks([-80,0,80])
        flow.set_xticks([1,4,7,10,13,16,19], ["−30","−15","0","+15","+30","+45","+60"])
        flow.text(3.4, 39, "确认时分组", ha="center", color="#647887", size=10)
        for ax, title in zip((p,vol,flow), ("价格（元）","成交量（股）","原买家净买（股）")):
            ax.set_ylabel(title, size=10)
    fig.text(.05, .035, "蓝柱为净买，棕柱为净卖。虚点横线为此前实际最低价。两图来自不同路径，横轴均为自确认起的交易 tick。", size=11, color="#516979")
    fig.savefig(DEST / "bottom-flow.png", dpi=145)
    plt.close(fig)


if __name__ == "__main__":
    draw()
