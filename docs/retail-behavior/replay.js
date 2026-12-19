"use strict";

const sample = evidence.example;
const bucket = (at) => Math.floor((at - 1) / 20);
const pad = x => String(x).padStart(2, "0");
function time(at) {
  const sec = Math.floor(at / 2);
  return [Math.floor(sec / 3600), Math.floor(sec / 60) % 60, sec % 60].map(pad).join(":") +
    (at % 2 ? ".5" : "");
}
function motive(e) {
  const buy = e.filled > 0;
  return ({
    chase: buy ? "追涨" : "追跌", stop: buy ? "空头止损" : "多头止损",
    bank: buy ? "空头止盈" : "多头止盈", margin: "保证金不足", rotate: "持仓到期减仓", quote: "普通报价"
  })[e.reason];
}
function receiptIndex(e) {
  if (!e.player_lots) return -1;
  return sample.trades.findIndex(t => t.start <= e.at && t.end >= e.at);
}

function tradeMarks(trade, side) {
  const bins = new Map();
  for (const [at, price, signed] of trade.events) {
    if (signed * side <= 0) continue;
    const bar = bucket(at);
    if (!bins.has(bar)) bins.set(bar, { qty: 0, amount: 0 });
    const k = bins.get(bar);
    k.qty += Math.abs(signed);
    k.amount += Math.abs(signed) * price;
  }
  return Array.from(bins, ([bar, fill]) => ({
    value: [bar, fill.amount / fill.qty, fill.qty]
  }));
}

function candles(trade) {
  const times = sample.bars.map((_, i) => time(i * 20));
  const start = Math.max(0, bucket(trade.start) - 26);
  const end = Math.min(times.length - 1, bucket(trade.end) + 26);
  const axis = { ...axes, type: "category", data: times, axisPointer: { show: true, label: { show: false } } };
  const marks = [1, -1].map(side => ({
    name: side > 0 ? "买入" : "卖出", type: "scatter", z: 6, symbol: "triangle",
    symbolRotate: side > 0 ? 0 : 180, symbolSize: 12,
    itemStyle: { color: side > 0 ? up : down, borderColor: "#fff", borderWidth: 1.5, opacity: 1 },
    label: {
      show: true, color: "#fff", backgroundColor: side > 0 ? up : down, borderRadius: 3,
      fontSize: 11, padding: [3,4], position: side > 0 ? "bottom" : "top",
      formatter: p => (side > 0 ? "买 " : "卖 ") + p.value[2]
    },
    data: tradeMarks(trade, side)
  }));
  const control = node("show-idle").checked ? [{
    name: "无玩家", type: "line", symbol: "none", data: sample.idle,
    lineStyle: { color: gold, width: 1.4, type: "dashed" }, itemStyle: { color: gold }
  }] : [];
  plot("candle", {
    legend: { top: 0, selectedMode: false, itemHeight: 10 },
    axisPointer: { link: [{ xAxisIndex: "all" }] },
    tooltip: { ...tip, formatter: rows => {
      const i = rows.find(r => r.seriesName === "模拟盘")?.dataIndex;
      if (i == null) return "";
      const [o,h,l,c,v] = sample.bars[i];
      const events = trade.events.filter(([at]) => bucket(at) === i);
      return times[i] + " 至 " + time((i + 1) * 20) +
        "<br>开 " + o + "　高 " + h + "<br>低 " + l + "　收 " + c + "<br>成交 " + fmt(v) +
        (control.length ? "<br>无玩家收盘 " + sample.idle[i] : "") +
        [1,-1].map(s => {
          const qty = total(events.map(f => f[2] * s > 0 ? Math.abs(f[2]) : 0));
          return qty ? "<br>" + (s > 0 ? "买入 " : "卖出 ") + qty + " 手" : "";
        }).join("");
    }},
    grid: [
      { top: 46, height: "48%", left: 63, right: 22 },
      { top: "69%", height: "13%", left: 63, right: 22 }
    ],
    xAxis: [
      { ...axis, gridIndex: 0, axisLabel: { show: false } },
      { ...axis, gridIndex: 1, axisLabel: { ...axes.axisLabel, hideOverlap: true } }
    ],
    yAxis: [
      { ...valueAxis, scale: true, gridIndex: 0, splitNumber: 4, minInterval: 1, boundaryGap: ["12%","12%"] },
      { ...valueAxis, scale: false, gridIndex: 1, splitNumber: 2, min: 0 }
    ],
    dataZoom: [
      { type: "inside", xAxisIndex: [0,1], startValue: start, endValue: end, minValueSpan: 8 },
      { type: "slider", xAxisIndex: [0,1], bottom: 0, height: 18, showDetail: false, brushSelect: false }
    ],
    series: [{
      name: "模拟盘", type: "candlestick", data: sample.bars.map(([o,h,l,c]) => [o,c,l,h]),
      itemStyle: { color: up, color0: down, borderColor: up, borderColor0: down }
    }, ...control, ...marks, {
      name: "成交量", type: "bar", data: sample.bars.map(([o,,,c,v]) => ({
        value: v, itemStyle: { color: c >= o ? up : down, opacity: 0.6 }
      })), xAxisIndex: 1, yAxisIndex: 1
    }]
  });
}

function renderReplay() {
  const index = Number(node("trade").value);
  const t = sample.trades[index], f = t.events;
  node("prev").disabled = !index;
  node("next").disabled = index === sample.trades.length - 1;
  candles(t);
  figures("round", [
    ["第 " + (index+1) + " 回合 · " + (f[0][2] > 0 ? "先买" : "先卖"), fmt(total(f.map(e => Math.max(0, e[2])))) + " 手", time(t.start) + " 开仓"],
    ["持仓时长", fmt((t.end-t.start)/2, 1) + " 秒", time(t.end) + " 退出"],
    ["本回合净收益", money(t.net), "双边费用 " + fmt(t.fees) + " 点"],
    ["全局净收益", money(sample.account.net), fmt(sample.trades.length) + " 回合 · 期末空仓"]
  ]);
  table("prints", f.map(([at, price, signed, passive]) => [
    time(at), signed > 0 ? "买入" : "卖出", fmt(price), Math.abs(signed),
    passive ? "被动成交" : "主动成交", fmt(Math.abs(signed) / 2, 1)
  ]));
  const examples = [...sample.examples].sort((a,b) => a.at - b.at);
  const linked = examples.filter(e => receiptIndex(e) === index);
  const receipt = linked.map(e => time(e.at) + "，账户 " + e.account +
    (e.before ? " 原有 " + Math.abs(e.before) + " 手" + (e.before > 0 ? "多头仓位" : "空头仓位") + "，成本 " + fmt(e.cost,2) : " 原来空仓") +
    "。因" + motive(e) + (e.filled > 0 ? "买入" : "卖出") + Math.abs(e.filled) +
    " 手，均价 " + fmt(e.price,2) + "，其中 " + e.player_lots + " 手与操盘 bot 成交。");
  node("receipt").textContent = receipt.length ? receipt.join(" ") :
    "该回合没有落入下方的抽样记录。可以点击表内时间查看有对手方记录的回合。";
  table("examples", examples.map(e => {
    const idx = receiptIndex(e);
    const at = idx < 0 ? time(e.at) : '<button data-index="' + idx + '">' + time(e.at) + "</button>";
    return [at,e.account,motive(e),signed(e.before),fmt(e.cost,2),fmt(e.mark),signed(e.filled),signed(e.after),e.player_lots];
  }));
  for (const b of node("examples").querySelectorAll("button")) {
    b.closest("tr").classList.toggle("featured", Number(b.dataset.index) === index);
  }
}

function setupReplay() {
  const choose = node("trade");
  for (const [idx,t] of sample.trades.entries()) {
    choose.add(new Option("第 " + (idx + 1) + " 回合　" + time(t.start) + "　" + signed(t.net), idx));
  }
  const first = sample.examples.find(e => e.reason === "stop" && e.before < 0 && e.player_lots > 0);
  choose.selectedIndex = first ? receiptIndex(first) : 0;
  choose.addEventListener("change", renderReplay);
  node("show-idle").addEventListener("change", renderReplay);
  node("prev").addEventListener("click", () => { choose.selectedIndex--; renderReplay(); });
  node("next").addEventListener("click", () => { choose.selectedIndex++; renderReplay(); });
  node("examples").addEventListener("click", event => {
    const b = event.target.closest("button[data-index]");
    if (!b) return;
    choose.selectedIndex = Number(b.dataset.index);
    renderReplay();
    node("trade").scrollIntoView({ block: "start" });
  });
}

document.addEventListener("DOMContentLoaded", start);
