"use strict";

const fmt = (value, digits = 0) =>
  value.toLocaleString("zh-CN", {maximumFractionDigits: digits});
const signed = (v, d = 0) => (v > 0 && Math.round(v * 10 ** d) ? "+" : "") + fmt(v, d);
const pct = (v) => fmt(100 * v, 1) + "%";
const pp = (v) => signed(v * 100, 1) + " 个百分点";
const duration = (s) => s < 60 ? s + " 秒" : s / 60 + " 分钟";
const clock = (t) => [Math.floor(t / 360), Math.floor(t / 6) % 60, t % 6 * 10]
  .map((v) => String(v).padStart(2, "0")).join(":");
const sum = (rows, i) => rows.reduce((a, row) => a + row[i], 0);
const delta = (rows) => rows.at(-1)[3] - rows[0][0];
const armNames = {
  early: "急涨后，暂停追涨买入",
  buy_chase: "暂停新增追涨买入",
  recent_exits: "暂缓刚追入者的自愿卖出",
  long_stops: "暂缓全部行为多头止损",
  sell_chase: "暂停追跌开空",
};

// Each stored row ends at the given boundary. Re-anchor the view to the
// signal, keeping future bars and all alternate paths out of the hidden view.
function groupBars(sample, before, step, reveal, compare) {
  const raw = sample.bars;
  const path = reveal ? sample.forks[compare] : null;
  const rows = [];
  for (let i = 0; i < (reveal ? raw.length : before); i += step) {
    const part = raw.slice(i, i + step);
    const end = i + step - before;
    const out = {
      time: clock(sample.at + end),
      sec: end * 10, start: part[0][0], end: part.at(-1)[3],
      high: Math.max(...part.map(r => r[1])), low: Math.min(...part.map(r => r[2])),
      volume: sum(part, 4), bid: sum(part, 5), chase: sum(part, 6),
      short: sum(part, 7), stop: sum(part, 8), profit: sum(part, 9),
      cover: sum(part, 10), background: sum(part, 11), ordinary: sum(part, 12),
      crowd: sum(part, 13), sold: sum(part, 14), alternative: null,
    };
    if (path && end >= 0 && end <= path.length) {
      out.alternative = end === 0 ? out.end : path[end - 1];
    }
    rows.push(out);
  }
  return rows;
}

function read(row) {
  const d = row.end - row.start;
  const change = signed(d) + " 跳（" + signed(d / row.start * 100, 2) + "%）";
  return [row.time, "开 " + fmt(row.start), "高 " + fmt(row.high), "低 " + fmt(row.low),
    "收 " + fmt(row.end), change, "成交 " + fmt(row.volume) + " 手"].join("　");
}

function studyPage(data) {
  const el = id => document.getElementById(id);
  const up = "#bb482e", down = "#087767", ink = "#284862", gold = "#bf7f15";
  const chart = echarts.init(el("chart"), null, {renderer: "canvas"});
  const cases = new Map(data.cases.map(s => [[s.code, s.seed, s.at].join("-"), s]));
  let horizon = 60, step = 1, view = [];
  const figures = (id, pairs) => {
    el(id).innerHTML = pairs.map(([label, value, cls]) =>
      '<div><small>' + label + '</small><b class="' + (cls || "") + '">' + value + '</b></div>').join("");
  };
  const press = (id, field, active) => {
    for (const b of el(id).querySelectorAll("button")) {
      b.setAttribute("aria-pressed", String(b.dataset[field] === String(active)));
    }
  };
  el("lead").textContent = fmt(data.games) + " 局无玩家模拟，记录 " + fmt(data.signals)
    + " 段创出新高的上涨。追涨暂停后，回落和继续上涨都能自然出现。";
  for (const code of Object.keys(data.products)) {
    if (code !== "all") el("market").add(new Option(code.toUpperCase(), code));
  }
  for (const h of data.seconds) {
    const b = document.createElement("button");
    b.dataset.h = h;
    b.textContent = duration(h);
    b.onclick = () => { horizon = h; showRates(); };
    el("horizon").append(b);
  }
  function showRates() {
    press("horizon", "h", horizon);
    const groups = data.products[el("market").value];
    const i = data.seconds.indexOf(horizon);
    const a = groups[0].rows[i];
    el("title").textContent = "追涨归零 " + duration(horizon) + "后";
    figures("values", [
      ["低于信号价", pct(a.down), "down"],
      ["吐回至少一半涨幅", pct(a.half)],
      ["回到起涨价或更低", pct(a.full)],
      ["平均价格变化", signed(a.change, 2) + " 跳", a.change < 0 ? "down" : "up"],
    ]);
    el("bars").innerHTML = groups.map(({n, rows}, j) => {
      const {down: fall, flat} = rows[i];
      const width = (v, name) => '<span style="width:' + (v * 100) + '%" title="' + name + pct(v)
        + '">' + (v > 0.18 ? name + " " + pct(v) : "") + '</span>';
      return '<div><b>' + (j ? "追涨延续" : "追涨归零") + '</b>　' + fmt(n) + ' 次</div>'
        + '<div class="distribution">' + width(fall, "下跌") + width(flat, "持平")
        + width(1 - fall - flat, "上涨") + '</div>';
    }).join("");
    el("note").textContent = "灰色为持平。归零组持平 " + pct(a.flat) + "，延续组持平 "
      + pct(groups[1].rows[i].flat) + "。回吐按前一分钟总涨幅计算，只看指定时刻的收盘价。";
    const m = data.matched;
    if (!m.difference) {
      el("matched").textContent = "这份样本没有足够的同组对照。";
      return;
    }
    const [v, l, u] = m.difference.down60;
    el("matched").textContent = "五品种按品种、分钟内时点、两段涨幅、前段追涨量和成交量分组对照。"
      + "在可比的 " + fmt(m.n[0]) + " 次归零和 " + fmt(m.n[1]) + " 次延续中，一分钟后下跌的比例差为 "
      + pp(v) + "（95% 区间 " + signed(l * 100, 1) + " 至 " + pp(u) + "）。";
    const more = data.activity?.difference;
    if (more) {
      const [v, l, h] = more.down60;
      el("matched").textContent += "再对齐后段成交量和开仓机会，下跌比例差为 " + pp(v)
        + "（" + signed(l * 100, 1) + " 至 " + pp(h) + "）。";
    }
    el("matched").textContent += "这两项对照均按归零减延续计算，使用全部品种和固定的一分钟观察期。";
  }
  el("market").onchange = showRates;
  showRates();

  const firstSeed = data.cases[0].seed;
  const firstCount = data.cases.filter(s => s.seed === firstSeed).length;
  el("archive").textContent = "种子 " + firstSeed + " 的 " + firstCount + " 段行情，另加 "
    + (cases.size - firstCount) + " 段";
  for (const [key, sample] of cases) {
    el("event").add(new Option(sample.seed + "　" + sample.code.toUpperCase() + "　" + clock(sample.at), key));
  }
  for (const key of Object.keys(armNames)) {
    if (key !== "early") el("overlay").add(new Option(armNames[key], key));
  }
  function choose(key) {
    el("event").value = key;
    press("examples", "case", key);
    draw();
  }
  for (const b of el("examples").children) {
    b.disabled = !cases.has(b.dataset.case);
    b.dataset.caption = b.textContent;
    b.onclick = () => choose(b.dataset.case);
  }
  for (const b of el("period").children) {
    b.onclick = () => { step = Number(b.dataset.step); draw(); };
  }
  el("event").onchange = () => choose(el("event").value);
  el("future").onchange = el("overlay").onchange = el("reset").onclick = () => draw();

  function showPositions() {
    const s = cases.get(el("event").value);
    const reveal = el("future").checked && Boolean(s.risk && data.risk);
    el("risk").hidden = el("risk-link").hidden = !reveal;
    el("positions").replaceChildren();
    el("population").textContent = el("exposure").textContent = "";
    if (!reveal) return;
    const scope = el("scope").value;
    const rows = scope === "clip" ? s.risk : data.risk[scope];
    if (!rows) {
      el("population").textContent = "本次样本中没有这一类事件。";
      return;
    }
    const one = rows["60"];
    const group = scope === "clip" ? s.code.toUpperCase() + " · " + s.seed + " · " + clock(s.at)
      : fmt(one.n) + " 个片段合计" + (scope === "all" ? "" : "，按事后表现分组");
    el("population").textContent = group + "。只追踪信号时仍在手的 " + fmt(one.initial)
      + " 手追涨多仓。平仓后再次入场不计入。";
    for (const [time, row] of Object.entries(rows)) {
      const tr = document.createElement("tr");
      if (time === "60") tr.className = "featured";
      const values = [row.held, row.unseen, row.loss, row.stop, row.sold, row.stop_filled];
      tr.innerHTML = "<td>" + (time === "0" ? "信号时" : duration(Number(time))) + "</td>" +
        values.map(v => "<td>" + fmt(v) + "</td>").join("");
      el("positions").append(tr);
    }
    el("exposure").textContent = "第一分钟内实际申报止损 " + fmt(one.stop_asked) + " 手，成交 "
      + fmt(one.stop_filled) + " 手。如果在第 60 秒给每个仍持仓的账户一次决策机会，共会报出 "
      + fmt(one.stop) + " 手止损单" + (one.stop ? "，其中 " + fmt(one.stop_unseen)
      + " 手来自信号后一次决策机会也没有的账户。" : "。");
  }
  el("scope").onchange = showPositions;

  function draw() {
    const s = cases.get(el("event").value);
    const reveal = el("future").checked;
    el("overlay").disabled = !reveal;
    const compare = reveal && el("overlay").value;
    const t = data.before;
    const start = s.bars.slice(t - 6, t - 3);
    const finish = s.bars.slice(t - 3, t);
    const next = s.bars.slice(t, t + 6);
    const price = finish.at(-1)[3];
    const after = delta(next);
    for (const b of el("examples").children) {
      const item = cases.get(b.dataset.case);
      b.textContent = reveal || !item ? b.dataset.caption : item.code.toUpperCase() + " · " + clock(item.at);
    }
    press("period", "step", step);
    figures("sequence", [
      ["前 30 秒申报 / 成交", sum(start,5) + " / " + sum(start,6) + " 手"],
      ["后 30 秒申报 / 成交", sum(finish,5) + " / " + sum(finish,6) + " 手"],
      ["前一分钟涨幅", signed(price - start[0][0]) + " 跳", "up"],
      ["后一分钟价格变化", reveal ? signed(after) + " 跳" : "已隐藏", !reveal || !after ? "" : after > 0 ? "up" : "down"],
    ]);
    let text = "局内 " + clock(s.at) + " 信号价 " + fmt(price) + "，本轮追涨者还持有 " + s.held + " 手。";
    if (reveal) {
      const net = sum(next,11);
      text += "随后一分钟，四周期背景主动" + (net < 0 ? "净卖 " : "净买 ") + Math.abs(net) + " 手，行为账户追跌开空 "
        + sum(next,7) + " 手，多头止损 " + sum(next,8) + " 手。这一分钟里，前面追涨买入的账户合计卖出 "
        + sum(next,14) + " 手，其中止损 " + s.stopped + " 手。";
      if (compare) {
        const gap = s.forks[compare][5] - next.at(-1)[3];
        text += "蓝色虚线是同一市场的副本。前 60 秒" + armNames[compare] + "，一分钟后相对自然盘 "
          + signed(gap) + " 跳。副本只跟踪 3 分钟。";
      }
    } else {
      text += "已截断后续价格和所有干预曲线。";
    }
    el("interpret").textContent = text;
    showPositions();
    view = groupBars(s, t, step, reveal, compare);
    el("reading").textContent = read(view.find(x => x.sec === 0));
    const linked = [0, 1, 2, 3];
    const signal = {
      symbol: "none", silent: true, animation: false,
      lineStyle: {type:"dashed",color:gold,width:1.5},
      label: { show: false }, data:[{xAxis:"0"}],
    };
    const bar = (name, index, field, color, mark = false) => ({
      name, type: "bar", xAxisIndex: index, yAxisIndex: index,
      data: view.map(r => r[field]), itemStyle: {color}, barMaxWidth: 15, barGap: "6%",
      markLine: mark ? signal : undefined,
    });
    const priceBars = {
      name: "自然盘", type: "candlestick", data: view.map(r => [r.start, r.end, r.low, r.high]),
      itemStyle: {color: up, color0: down, borderColor: up, borderColor0: down},
      markLine: signal, barMaxWidth: 18,
    };
    const layers = [
      priceBars, bar("追涨申报",1,"bid","#afc6d6"), bar("追涨成交",1,"chase",up),
      bar("追跌开空",2,"short",down), bar("多头止损",2,"stop","#c58b2d"),
      {name:"本轮追涨者退出", type:"scatter", xAxisIndex:2, yAxisIndex:2, symbolSize:7,
        itemStyle:{color:"#7347a9",opacity:1}, z:5, data:view.map(r => r.sold || null)},
      bar("背景净买",3,"background",p => p.value > 0 ? up : down,true),
    ];
    // A mark attached to a grouped bar is offset from the candle centre.
    for (const axis of [1,2]) layers.push({
      type:"line", data:[], xAxisIndex:axis, yAxisIndex:axis,
      markLine:signal, silent:true, tooltip:{show:false},
    });
    if (compare) layers.push({
      name: "副本收盘价", type:"line", data:view.map(r=>r.alternative),symbol:"none",
      lineStyle:{color:"#2f64cb",type:"dashed",width:2}, z:6,
    });
    const grids = [[30,163], [235,51], [322,51], [408,56]];
    const labels = ["自然盘 · 价格"+ (compare ? "　{alt|┄ 副本}" : ""), "{bid|■} 追涨申报　{buy|■} 追涨成交 · 手",
      "{sell|■} 追跌开空　{stop|■} 多头止损　{own|●} 同批退出 · 手", "四周期背景净买 · 手"];
    function tooltip(points) {
      const row = view[points[0]?.dataIndex];
      if (!row) return "";
      const copy = row.alternative == null ? "" : "<br>副本收盘 " + fmt(row.alternative);
      return "<b>" + row.time + "　" + signed(row.sec) + " 秒</b><br>收盘 " + fmt(row.end)
        + "　成交 " + fmt(row.volume) + " 手" + copy + "<br>追涨申报 / 成交　" + row.bid + " / " + row.chase
        + "<br>追跌开空 / 多头止损　" + row.short + " / " + row.stop
        + "<br>多头止盈 / 空头止损　" + row.profit + " / " + row.cover
        + "<br>本轮追涨者退出　" + row.sold
        + "<br>背景主动净买　" + signed(row.background)
        + "<br>普通账户主动净买　" + signed(row.ordinary)
        + "<br>行为账户主动净买　" + signed(row.crowd);
    }
    chart.setOption({
      animation:false, textStyle:{fontFamily:"Segoe UI, Microsoft YaHei, sans-serif",color:ink},
      tooltip:{trigger:"axis",confine:true,formatter:tooltip,transitionDuration:0,
        textStyle:{fontSize:12}, axisPointer:{type:"line", snap:true}},
      axisPointer:{link:[{xAxisIndex:"all"}], lineStyle:{color:"#647c89"}},
      grid:grids.map(([top,height])=>({left:58,right:20,top,height})),
      title:labels.map((text,i)=>({text,left:5,top:grids[i][0]-29,
        textStyle:{color:ink,fontWeight:500,fontSize:12,rich:{
          bid:{color:"#afc6d6"},buy:{color:up},sell:{color:down},
          stop:{color:"#c58b2d"},alt:{color:"#2f64cb"},own:{color:"#7347a9"},
        }}})),
      xAxis:linked.map(i=>({
        type:"category", gridIndex:i, data:view.map(r=>String(r.sec)), boundaryGap:true,
        axisLabel:{show:i===3, fontSize:11, color:ink, hideOverlap:true,
          formatter:v=>v==="0" ? "信号" : signed(Number(v))+"s"},
        axisLine:{show:true,lineStyle:{color:"#dce4e5"},onZero:false}, axisTick:{show:false},
      })),
      yAxis:linked.map(i=>({
        type:"value",gridIndex:i,scale:i===0, splitNumber:i===0?4:2, minInterval:1,
        axisLabel:{color:"#667b89",fontSize:11},splitLine:{lineStyle:{color:"#ecf0f0"}},
      })),
      dataZoom:[
        {type:"inside",xAxisIndex:linked,zoomOnMouseWheel:"ctrl",minValueSpan:2,filterMode:"none"},
        {type:"slider",xAxisIndex:linked,showDetail:false,showDataShadow:false,bottom:4,left:58,right:18,height:21,minValueSpan:2,filterMode:"none"},
      ],
      series:layers,
    }, true);
  }
  chart.on("updateAxisPointer", p => {
    const row = view[p.axesInfo?.[0]?.value];
    if (row) el("reading").textContent = read(row);
  });
  new ResizeObserver(() => chart.resize()).observe(el("chart"));
  choose(cases.has("p-420001-2232") ? "p-420001-2232" : cases.keys().next().value);
  el("pairedInfo").textContent = fmt(data.pairedGames)
    + " 局同盘对照。第一行在追涨活跃时分支，未要求后来出现背离。其余各行在背离已经出现后分别分支，彼此独立。";
  const cell = ([v, a, b], scale, d) =>
    "<td>" + signed(v*scale,d) + (scale === 1 ? " 跳" : " 个百分点")
    + "<small>（" + signed(a*scale,d) + " 至 " + signed(b*scale,d) + "）</small></td>";
  for (const [key, name] of Object.entries(armNames)) {
    const item = data.trials[key], h = item.h;
    const tr = document.createElement("tr");
    tr.innerHTML = "<td><b>" + name + "</b><small>" + (key === "early" ? "急涨时" : "背离后")
      + " · " + h + " 秒</small></td><td>" + fmt(item.n) + "</td><td>" + fmt(item.removed[0],2)
      + " 手</td>" + cell(item["diff"+h],1,2) + cell(item["down"+h],100,1) + cell(item.diff180,1,2);
    el("effects").append(tr);
  }
}

if (typeof document !== "undefined") studyPage(study);
if (typeof module !== "undefined") module.exports = {clock, groupBars, read};
