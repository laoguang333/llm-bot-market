"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const fmt = (n, digits = 0) => n == null ? "—" : n.toLocaleString("zh-CN", {minimumFractionDigits: digits, maximumFractionDigits: digits});
  const percent = n => fmt(n * 100, 1) + "%";
  const offset = n => (n > 0 ? "+" : "") + n;
  const data = CURVES.example;
  const style = getComputedStyle(document.body);
  const color = n => style.getPropertyValue("--" + n).trim();
  const buy = color("red"), sell = color("green"), old = color("grey"), fresh = color("blue");
  const supply = echarts.init($("supply"), null, {renderer:"svg"});
  const impact = echarts.init($("impact"), null, {renderer:"svg"});
  const phase = echarts.init($("phase"), null, {renderer:"svg"});
  const axis = {
    axisLabel: {color: color("quiet"), fontSize: 11},
    axisLine: {lineStyle:{color:"#c7d4dc"}}, axisTick: {show:false},
    splitLine: {lineStyle: {color:"#e8edef", type:"dashed"}}
  };
  const standard = {
    animation: false, textStyle: {color:color("ink"), fontFamily:"Microsoft YaHei UI, sans-serif"},
    grid: {top:39, bottom:47, left:54, right:22},
    tooltip: {trigger:"axis", confine:true}
  };
  const controls = {clock: "1", fork:"idle", product: "p"};
  function buttons(key, items, change) {
    for (const [id,label] of Object.entries(items)) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = label;
      button.setAttribute("aria-pressed", controls[key] === id);
      button.addEventListener("click", () => {
        if (controls[key] === id) return;
        controls[key] = id;
        for (const b of $(key).children) b.setAttribute("aria-pressed", b === button);
        change();
      });
      $(key).appendChild(button);
    }
  }
  function fill(id, rows) {
    $(id).querySelector("tbody").replaceChildren(...rows.map(row => {
      const tr = document.createElement("tr");
      for (const text of row) {
        const td = document.createElement("td");
        td.textContent = text;
        tr.appendChild(td);
      }
      return tr;
    }));
  }
  const clock = () => data.clocks[controls.clock];
  function period() {
    $("time").max = clock().length - 1;
    $("time").value = Math.floor(clock().length / 2) - 1;
    $("px").value = 0;
    draw();
  }
  function draw() {
    const t = +$("time").value, c = clock(), f = CurveModel.frame(c, controls.fork, t);
    const {anchor, radius} = f;
    const px = $("px");
    px.min = -radius;
    px.max = radius;
    const x = +px.value;
    const at = f.at(anchor + x);
    const quantity = [
      ["整根可选量", f.total],["到此已释放", f.due],["到此已成交", f.used],
      ["此价累计上限", at.capacity],["此价剩余意愿", at.remaining]
    ];
    fill("lots", quantity.map(([name, row]) => [name, ...row.map(n => fmt(n))]));
    $("price").value = (anchor + x) + "　(" + offset(x) + " 跳)";
    $("elapsed").value = fmt((t + 1) / 2, 1) + " 秒 / " + fmt(c.length / 2) + " 秒";
    $("explain").textContent = "本周期以 " + anchor + " 为基准。远端至少让价 " +
      c.spec.curve.distance + " 跳。当前各档在自身限价处愿意成交已释放量的 " + f.pct + "%，按手向上取整。";
    const points = Array.from({length:2 * radius + 1}, (_,j) => f.at(anchor + j - radius));
    const labels = points.map((v,i) => String(i - radius));
    const series = ["买入剩余", "卖出剩余", "买入上限", "卖出上限"].map((name,i) => {
      const full = i >= 2, side = i % 2;
      return {name,type:"line", step:"end", showSymbol:false,
        data:points.map(v => full ? v.capacity[side] : v.remaining[side]),
        color:side ? sell : buy, z:full ? 2 : 3,
        lineStyle:full ? {type:"dashed", width:1.6, opacity:0.55} : {width:2.6},
        areaStyle:full ? undefined : {opacity:0.045}
      };
    });
    series[0].markLine = {
      silent:true,symbol:"none",lineStyle:{color:"#485f79",type:"dotted"},
      label:{formatter:"试价 " + (anchor+x),color:color("ink")},
      data:[{xAxis:String(x)}]
    };
    supply.setOption({
      ...standard,
      tooltip:{...standard.tooltip, formatter:items => {
        const j = items[0].dataIndex;
        return "价格 " + (anchor + j - radius) + "<br>" +
          items.map(it => it.marker + it.seriesName + "　" + fmt(it.value) + " 手").join("<br>");
      }},
      xAxis:{...axis,type:"category",data:labels,boundaryGap:false,name:"相对计划基准的价格（跳）",nameLocation:"middle",nameGap:30,
        axisLabel:{...axis.axisLabel,interval:(i,label) => Number(label) % Math.ceil(radius/5) === 0, hideOverlap:true}},
      yAxis:{...axis,type:"value",name:"手数",minInterval:1},
      series
    }, true);
  }
  $("source").textContent = "棕榈油 P · 种子 " + data.seed + " · 开局 " + data.minute + " 分钟后 · 两条路径共用起始计划";
  buttons("clock", ["10 秒", "1 分钟", "5 分钟", "30 分钟"], period);
  buttons("fork", {idle:"无干预",shock:"额外买入 " + data.shock + " 手"}, draw);
  $("time").oninput = $("px").oninput = draw;
  $("back").onclick = () => { $("time").stepDown(); draw(); };
  $("next").onclick = () => { $("time").stepUp(); draw(); };
  supply.getZr().on("click", e => {
    const p = [e.offsetX,e.offsetY];
    if (!supply.containPixel("grid", p)) return;
    const j = supply.convertFromPixel({seriesIndex:0}, p)[0];
    $("px").value = Math.round(j) + Number($("px").min);
    draw();
  });
  period();

  const codes = {p:"P 棕榈油",v:"V PVC",l:"L 塑料",pp:"PP 聚丙烯",bu:"BU 沥青"};
  const arms = {
    ioc50:"50 手 · 单次 IOC", ioc500:"500 手 · 单次 IOC",
    ioc5000:"5,000 手 · 单次 IOC", wide5000:"5,000 手 · 单次 IOC，放宽 50 跳",
    rest500:"500 手 · 余量排队 60 秒", pace500:"500 手 · 10 秒分批",
    pace2000:"2,000 手 · 60 秒分批", pace5000:"5,000 手 · 60 秒分批"
  };
  function choose(id, keys, refresh) {
    for (const k of keys) $(id).appendChild(new Option(arms[k], k));
    $(id).value = "pace500";
    $(id).onchange = refresh;
  }
  const market = () => CURVES.markets[controls.product];
  function orders() {
    const m = market(), key = $("arm").value;
    const a = m.tasks.orders[key], b = m.curve.orders[key];
    const at = (r,t) => r.path.find(p => p[0] === t)[1];
    const rows = [
      ["60 秒成交 · 手", a.final, b.final, 1], ["平均成本 · 跳", a.paid,b.paid,2],
      ["10 秒冲击 · 跳",at(a,10),at(b,10),2], ["60 秒冲击 · 跳",at(a,60),at(b,60),2]
    ];
    $("facts").replaceChildren(...rows.map(([t,x,y,d]) => {
      const cell = document.createElement("div");
      const label = document.createElement("small");
      label.textContent = t;
      cell.appendChild(label);
      for (const [n, name] of [[x,"old"],[y,"new"]]) {
        const value = document.createElement("strong");
        value.textContent = fmt(n,d);
        value.className = name;
        if (name === "new") cell.append(" → ");
        cell.appendChild(value);
      }
      return cell;
    }));
    impact.setOption({
      ...standard,
      tooltip:{...standard.tooltip,formatter:items => items[0].axisValue + " 秒后<br>" +
        items.map(it => it.marker + it.seriesName + "　" + fmt(it.value[1],2) + " 跳　" + fmt(it.value[2],1) + " 手").join("<br>")},
      xAxis:{...axis,type:"log",logBase:2,min:0.5,max:360,name:"下单后时间（秒，对数刻度）",nameLocation:"middle",nameGap:30,axisLabel:{...axis.axisLabel,hideOverlap:true}},
      yAxis:{...axis,type:"value",name:"冲击（跳）"},
      series:[a,b].map((r,i) => ({name:i?"供需曲线":"原版",type:"line",color:i?fresh:old,
        symbol:"circle",symbolSize:5,lineStyle:{width:2.5},data:r.path.map(p => [p[0],p[1],p[3]])}))
    },true);
    $("trial").textContent = codes[controls.product] + " · 原版 " + fmt(a.n) + " 次，曲线 " + fmt(b.n) +
      " 次。每局取 24 个时点、双向下单，缺对手方时跳过。默认限价向外 5 跳。冲击以同规则无玩家盘的最新价为基准，卖出方向翻正。成本按成交均价相对下单前中间价计算，不计手续费。曲线跟踪持有分支。";
  }
  function mechanism() {
    const v = market().parts[$("treatment").value];
    const mapping = {
      base:"原版", layers:"分层与展示量调整",
      price_time:"分层 + 价格时间曲线", recovery:"分层 + 成交后减量", curve:"三项一起启用"
    };
    $("design").textContent = codes[controls.product] + " · 每组 " + fmt(v.base[120].n) +
      " 次，从相同的半小时开头分支，后续使用同一组历史案例和计划手数，价格在各自市场重新锚定。";
    fill("parts",Object.entries(mapping).map(([key,label]) => [label, fmt(v[key][120].qty,1) + " 手",
      ...[20,120,720].map(t => fmt(v[key][t].impact,2) + " 跳")]));
  }
  function timing() {
    const arm = $("phase-arm").value;
    const m = CURVES.timing[controls.product];
    const keys = ["tasks", "curve", "elastic"];
    const sources = keys.map(key => m[key][arm]);
    const names = ["原版","供需曲线","有利价加快补单"];
    const diff = sources.map(rows => rows.find(row => row.second === 50).diff);
    $("phase-description").textContent = codes[controls.product] + " · 每个柱子为下单 60 秒后的平均价格冲击";
    $("phase-note").textContent = "第 50 秒开始相对整分钟开始，三组的冲击差依次为 " +
      diff.map(x => fmt(x,1) + " 跳").join("、") +
      "。从每个市场相同的分钟分别分支，只保留该规则下 12 个时点都有报价的分钟和方向。不同柱组等距排列。橙色方案只用于研究。";
    phase.setOption({
      ...standard,
      tooltip:{...standard.tooltip,axisPointer:{type:"shadow"},formatter:items => {
        const j = items[0].dataIndex;
        return "第 " + sources[0][j].second + " 秒开始<br>" + items.map(it => {
          const q = sources[it.seriesIndex][j];
          return it.marker + it.seriesName + "　" + fmt(q.impact,2) + " 跳　" + fmt(q.qty,1) + " 手 · " + q.n + " 次";
        }).join("<br>");
      }},
      xAxis:{...axis,type:"category",data:sources[0].map(row=>row.second + " 秒"),
        axisLabel:{...axis.axisLabel,hideOverlap:true},name:"下单时点（相对该分钟开头）",nameGap:30,nameLocation:"middle"},
      yAxis:{...axis,type:"value",name:"60 秒冲击（跳）"},
      series:sources.map((rows,i) => ({type:"bar",name:names[i],color:[old,fresh,"#b36f22"][i],
        data:rows.map(row => row.impact),barMaxWidth:21}))
    },true);
  }
  function comparison() {
    const m = market();
    const quotes = [m.tasks.quotes,m.curve.quotes,m.real];
    fill("natural",[
      ["一档手数中位数",q => fmt(q.depth.median)],
      ["一档手数 P99",q => fmt(q.depth.p99)],
      ["5 跳内手数中位数",q => fmt(q.band?.median)],
      ["单侧全簿中位数",q => fmt(q.all?.median)],
      ["半秒无成交",q => percent(q.blank)],
      ["穿过一跳后 1 秒内回原价",q => percent(q.return)]
    ].map(([label,get]) => [label,...quotes.map(get)]));
    fill("refill",[
      ["单次成交手数",r => fmt(r.orders.ioc5000.first,1)],
      ["扫空整侧",r => percent(r.orders.ioc5000.no_quote)],
      ["1 秒价带内有单",r => percent(r.sweep.refill[2].again)],
      ["1 秒价带内手数",r => fmt(r.sweep.refill[2].lots,1)],
      ["5 秒价带内手数",r => fmt(r.sweep.refill[10].lots,1)],
      ["500 与 5,000 手等量成交",r => percent(r.sweep.identical / r.sweep.n)]
    ].map(([label,get]) => [label,get(m.tasks),get(m.curve)]));
    orders();
    mechanism();
    timing();
  }
  buttons("product", codes, comparison);
  choose("arm", Object.keys(arms), orders);
  choose("treatment", ["ioc500","pace500","pace2000"],mechanism);
  choose("phase-arm", ["pace500","pace2000"],timing);
  comparison();
  const observer = new ResizeObserver(() => { supply.resize(); impact.resize(); phase.resize(); });
  observer.observe($("supply"));
  observer.observe($("impact"));
  observer.observe($("phase"));
})();
