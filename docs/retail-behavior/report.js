"use strict";

const node = (id) => document.getElementById(id);
const fmt = (x, digits = 0) => x == null || !Number.isFinite(x) ? "—" :
  x.toLocaleString("zh-CN", { maximumFractionDigits: digits });
const signed = (x, digits = 0) => (x > 0 && Math.round(x * 10 ** digits) ? "+" : "") + fmt(x, digits);
const pct = (value, total) => total ? fmt(100 * value / total, 1) + "%" : "—";
const ci = (a, d = 0) => a.map((v) => signed(v, d)).join(" 至 ");
const total = (values) => values.reduce((x, y) => x + y, 0);
const color = (v) => v > 0 ? "up" : v < 0 ? "down" : "";
const money = (v, d) => '<span class="' + color(v) + '">' + signed(v, d) + '</span>';
const seedRange = (seeds) => seeds[0] + " 至 " + seeds.at(-1);
const up = "#b5452b", down = "#087462", gold = "#b57913", ink = "#265070";
const labels = {
  ambush: "远价承接", nudge: "承接后小推", fade: "一档承接", wait: "建仓等待",
  push: "建仓试推", follow: "顺势追单", random: "一档随机",
};
const anchors = { normal: "动态混合", live: "全用最新价", close: "全用前收盘价" };
const outcomeNames = { impact: "60 秒冲击", impact10: "10 秒冲击", mark: "60 秒账面", net: "平仓净收益" };
const view = { code: "all", crowd: "on", pair: "ambush", outcome: "impact" };
const charts = new Map();

function table(id, rows, featured = -1) {
  node(id).innerHTML = rows.map((row, i) => '<tr' + (i === featured ? ' class="featured"' : '') +
    '><td>' + row.join("</td><td>") + "</td></tr>").join("");
}

function figures(id, rows) {
  node(id).innerHTML = rows.map(([name, value, hint]) =>
    "<div><small>" + name + "</small><b>" + value + "</b><small>" + hint + "</small></div>").join("");
}

function plot(id, settings) {
  const el = node(id);
  if (!charts.has(id)) charts.set(id, echarts.init(el));
  const chart = charts.get(id);
  chart.resize();
  chart.setOption({
    animation: false,
    textStyle: { fontFamily: '"Segoe UI", "Microsoft YaHei", sans-serif', color: "#314f5c" },
    ...settings
  }, true);
  return chart;
}

const axes = {
  axisLine: { lineStyle: { color: "#cfdddf" } },
  axisTick: { show: false }, axisLabel: { color: "#526d7a", fontSize: 11 }
};
const valueAxis = { ...axes, type: "value", splitLine: { lineStyle: { color: "#e5eced" } } };
const tip = { trigger: "axis", confine: true, textStyle: { fontSize: 12 } };

function distribution(id, categories, values, counts, n) {
  plot(id, {
    grid: { top: 26, bottom: 12, left: 5, right: 18, containLabel: true },
    tooltip: { ...tip, formatter: ([p]) =>
      categories[p.dataIndex] + "<br>每局贡献 " + signed(p.value, 1) + " 点<br>开仓 " + fmt(counts[p.dataIndex]) + " 回合" },
    xAxis: { ...axes, type: "category", data: categories, axisLine: { onZero: false, show: false } },
    yAxis: { ...valueAxis, name: "点 / 局", nameGap: 10, nameLocation: "end", nameTextStyle: { align: "center" } },
    series: [{ type: "bar", barMaxWidth: 46, data: values.map((x) => ({
      value: x / n, itemStyle: { color: x > 0 ? up : down, borderRadius: x > 0 ? [3,3,0,0] : [0,0,3,3] }
    })) }]
  });
}

function paired(stats) {
  const small = view.pair === "ambush";
  const trial = stats.paired[view.pair];
  const name = small ? "小推" : "试推";
  node("pair-rule").textContent = (small
    ? "远价承接至少 12 手，尝试追加两笔各 3 手。"
    : "顺势在一档建仓至少 18 手，尝试追加五笔各 24 手。") +
    "复制当时的持仓、成本、委托、市场和后续观察机会。两边均按规则止损或退出，跟踪至首次空仓，最长 240 秒。";
  if (!trial?.flat) {
    node("comparison").replaceChildren();
    node("delta-track").replaceChildren();
    node("paired-reading").textContent = "没有双方均完成平仓的样本。";
    return;
  }
  const m = trial.means, loss = trial.flat - trial.win - trial.tie;
  figures("comparison", [
    ["完成平仓的配对", fmt(trial.flat), "发起 " + fmt(trial.n) + " 对"],
    ["实际多成交", fmt(m.added, 2) + " 手", "10 秒价格差 " + signed(m.price, 2) + " 跳"],
    ["10 秒账面差", money(m.mark, 2), "已扣当时的交易费用"],
    ["最终净收益差", money(m.delta, 2), "95% 区间 " + ci(trial.ci.delta, 1)]
  ]);
  node("delta-track").innerHTML = '<div class="track">' +
    [trial.win, trial.tie, loss].map(k => '<span style="width:' + (100 * k / trial.flat) + '%"></span>').join("") +
    '</div><div class="key"><span class="up">改善 ' + pct(trial.win, trial.flat) +
    '　平均 ' + signed(trial.avg_win, 1) + '</span><span>持平 ' + pct(trial.tie, trial.flat) +
    '</span><span class="down">恶化 ' + pct(loss, trial.flat) + '　平均 ' + signed(trial.avg_loss, 1) + '</span></div>';
  const sideNote = [["多头", trial.sides.long], ["空头", trial.sides.short]].map(([name, s]) =>
    name + " " + signed(s.mean, 2) + " 点（" + fmt(s.n) + " 对）").join("，");
  const [lo, hi] = trial.ci.delta;
  const hint = lo > 0 ? "本组追加交易改善了净收益。" :
    hi < 0 ? "本组追加交易降低了净收益。" : "区间跨过零，这组实验无法确认追加交易有收益优势。";
  node("paired-reading").textContent = "同一底仓，等待平均 " + signed(m.quiet, 2) + " 点，" + name +
    "平均 " + signed(m.test, 2) + " 点，平均多付 " + fmt(m.fees, 2) + " 点费用。" + hint + "按底仓方向拆分，净收益差为" + sideNote + "。" +
    (view.crowd === "on" ? "前 10 秒，韭菜 bot 顺着试推方向的净成交相对等待盘变化了 " +
      signed(m.chase, 2) + " 手追单和 " + signed(m.stop, 2) + " 手止损。" : "");
}

function performanceView(stats) {
  const a = stats.operators.ambush, b = stats.blocks;
  const on = view.crowd === "on", code = view.code === "all" ? "五品种" : view.code.toUpperCase();
  node("sample").textContent = code + " · " + a.n + " 局 / 方法 · 种子 " + seedRange(evidence.seeds);
  figures("overview", [
    ["平均每局净收益", money(a.mean), "95% 区间 " + ci(a.ci)],
    ["盈利局占比", pct(a.win, a.flat), fmt(a.win) + " 胜 / " + fmt(a.flat) + " 局平仓"],
    ["盈利回合占比", pct(a.positive, a.rounds), fmt(a.positive) + " 胜 / " + fmt(a.rounds) + " 回合"],
    ["最差一局", money(a.low), "最大盘中回撤 " + fmt(a.worst_dd, 1)]
  ]);
  const entries = Object.entries(stats.operators);
  table("strategies", entries.map(([k, r]) => [
    labels[k], money(r.mean), ci(r.ci), signed(r.median, 1), r.win + " / " + r.flat,
    signed(r.low), fmt(r.drawdown), fmt(r.fees)
  ]), entries.findIndex(([k]) => k === "ambush"));
  const sum = k => total(entries.map(([, r]) => r[k]));
  node("settlement").textContent = "每组从同一个开局独立运行。共 " + fmt(sum("n")) + " 局，未成交 " +
    sum("skipped") + " 局，期末带仓 " + sum("residual") + " 局，两类均不计入平仓收益。拒单 " +
    sum("rejected") + " 笔。回撤按盘中最新成交价计。";
  node("fee-note").textContent = "成本敏感性检查。远价承接有 " + pct(a.passive,a.lots) +
    " 的手数被动成交。如果保留每笔成交，仅把单边手续费从 0.5 点改为 1 点，平均每局变为 " +
    signed(a.double_fees) + " 点，95% 区间 " + ci(a.double_fees_ci) + "。";
  const controls = [["主验证", stats.direction], ["新样本", stats.reserve]];
  node("reserve-sample").textContent = "新增对照 · 新样本种子 " + seedRange(evidence.reserve_seeds);
  table("reserve", controls.flatMap(([source, r]) =>
    [["远价承接", r.fixed], ["远价随机", r.random]].map(([name, t]) =>
      [source + " · " + name, money(t.mean), ci(t.ci), t.win + " / " + t.flat, t.n, fmt(t.rounds), fmt(t.fees)])));
  node("reserve-reading").textContent = "按相同开局配对，远价承接相对远价随机的每局净收益差，" +
    controls.map(([name, r]) => name + " " + signed(r.mean) + " 点（" + r.n +
      " 对，95% 区间 " + ci(r.ci) + "）").join("，") + "。";
  node("interaction").textContent = "开启韭菜 bot 后，上述差值相对关闭时的变化，" +
    controls.map(([name, r]) => name + " " + signed(r.interaction.mean) + " 点（" +
      r.interaction.n + " 组，95% 区间 " + ci(r.interaction.ci) + "）").join("，") +
    "。这是两种手法相对表现的变化，不能把它当作从韭菜 bot 身上赚取的利润。";
  paired(stats);
  distribution("entry", ["0–9 秒","10–19","20–29","30–39","40–49","50–59"], a.pnl, a.entries, a.n);
  node("entry-note").textContent = "按首次成交所处的 10 秒归组，计入整个回合的净收益。最后 10 秒发出 " +
    pct(a.build_orders[5], total(a.build_orders)) + " 的开仓委托，产生 " + pct(a.entries[5], total(a.entries)) +
    " 的开仓回合，平均贡献 " + signed(a.pnl[5] / a.n, 1) + " 点 / 局。";
  distribution("blocks", ["0–2 时","2–4 时","4–6 时","6–8 时"], b.net, b.deals, 1);
  node("block-note").textContent = "按首次开仓时段归组。后 6 小时平均 " + signed(total(b.net.slice(1))) +
    " 点，95% 区间 " + ci(b.rest_ci) + "，其中 " + b.rest_win + " / " + b.n + " 局盈利。";
  node("conditions").textContent = "前 5 行只改变普通账户的报价基准或刷新时间。最后一行换回原版任务执行。每项均在预热后切换，保留已有仓位与挂单。收益差只比较双方都实际平仓的局。";
  const tests = Object.values(stats.stress);
  const skip = total(tests.map(t => t.skipped)), left = total(tests.map(t => t.residual));
  if (skip || left) node("conditions").textContent += "共 " + skip + " 局未成交，" + left + " 局期末带仓。";
  const variants = { ...anchors, shifted: "半分统一刷新", staggered: "分六批刷新", tasks: "原版任务执行" };
  table("stress", Object.keys(variants).map((key) => {
    const t = stats.stress[key];
    return [variants[key], money(t.net), ci(t.ci), key === "normal" ? "—" : signed(t.difference),
      key === "normal" ? "—" : ci(t.difference_ci),t.win + " / " + t.flat, t.n];
  }));
  const d = stats.differences.ambush, v = a.direct;
  node("direct").textContent = (on ?
    "主实验中，远价承接的 " + fmt(a.lots) + " 手双边成交里，有 " + fmt(total(Object.values(v))) + " 手（" +
    pct(total(Object.values(v)), a.lots) + "）直接对上行为账户，其中追单 " + fmt(v.chase) + " 手、止损 " +
    fmt(v.stop) + " 手、止盈 " + fmt(v.bank) + " 手。" : "关闭行为账户后，全部普通交易者沿用原有规则。") +
    "按种子配对，开启相对关闭平均变化 " + signed(d.mean) + " 点，95% 区间 " + ci(d.ci) +
    "。两种规则各自预热，开局盘口会不同。";
  node("behavior-panel").hidden = !on;
  if (on) {
    const rows = Object.entries(stats.crowd);
    table("account-results", rows.map(([k, r]) => [
      labels[k] || "无玩家", money(r.per_account, 2), fmt(r.fees, 2), pct(r.positive, r.accounts),
      money(r.net), k === "manual" ? "—" : money(r.delta), k === "manual" ? "—" : ci(r.ci)
    ]), rows.findIndex(([k]) => k === "ambush"));
    node("account-note").textContent = "远价承接组每局收盘时，行为账户多空持仓绝对值合计平均 " +
      fmt(stats.crowd.ambush.residual) + " 手。盯市差额还包括全市场后续价格变化对存量仓位的影响，无法直接当作转给操盘 bot 的钱。";
  }
  const o = evidence.opening;
  node("opening").textContent = "另用五品种 " + o.transfer.n + " 局复查开局。若开盘才把旧持仓交给韭菜 bot，" +
    "远价承接前两小时平均 " + signed(o.handover.quarters[0]) + " 点。让这批账户从预热期就参与，" +
    "前两小时平均 " + signed(o.transfer.quarters[0]) + " 点。上方主实验采用完整预热。";
}

function alignmentView(stats) {
  const names = { aligned: "整分统一刷新", shifted: "半分统一刷新", staggered: "分六批刷新" };
  const experiments = Object.entries(names);
  const timing = stats.alignment;
  const rows = timing.aligned.points;
  plot("alignment", {
    color: [ink, gold, down],
    legend: { itemWidth: 14, itemHeight: 7, textStyle: { fontSize: 12 } },
    grid: { left: 10, top: 62, right: 16, bottom: 8, containLabel: true },
    xAxis: { ...axes, type: "category", axisLine: { onZero: false }, data: rows.map(p => p.sec + " 秒") },
    yAxis: { ...valueAxis, name: "跳" },
    tooltip: { ...tip, formatter: points => points[0].name + "入场 · 60 秒冲击" +
      points.map(p => "<br>" + p.marker + p.seriesName + "　" + signed(p.value, 2) + " 跳").join("") },
    series: experiments.map(([k, name]) => ({
      type: "bar", name, barMaxWidth: 26, data: timing[k].points.map(p => ({
        value: p.impact, itemStyle: { borderRadius: [3,3,0,0] },
        label: { show: p.sec === ({aligned:50, shifted:20})[k],
          position: "top", color: up, fontWeight: "bold", formatter: fmt(p.impact, 1) }
      }))
    }))
  });
  table("shifts", experiments.map(([k, name]) => {
    const t = timing[k], impact = sec => fmt(t.points.find(p => p.sec === sec).impact, 2);
    return [name, impact(20), impact(50), signed(t.peak,2), ci(t.peak_ci,2)];
  }));
  const statsText = experiments.map(([k, name]) => {
    const peak = timing[k].points.reduce((a, b) => a.impact > b.impact ? a : b);
    return name + "在第 " + peak.sec + " 秒入场时冲击最大（" + fmt(peak.impact, 2) + " 跳）";
  });
  node("shift-reading").textContent = statsText.join("，") +
    "。这六个时点只能比较刷新规则对短期冲击的影响。其余同步因素仍有普通账户信号、活跃度和背景计划。";
  table("natural", experiments.map(([k, name]) => {
    const t = stats.natural[k];
    const rest = t.after.filter((_, i) => i !== 0 && i !== 3);
    const mean = total(rest.map(r => r.abs * (r.n - r.missing))) / total(rest.map(r => r.n - r.missing));
    return [name, fmt(t.after[0].abs,3),fmt(t.after[3].abs,3),fmt(mean,3),fmt(t.other.abs,3),fmt(t.all.big_pct,3) + "%"];
  }));
  const overall = stats.natural.aligned.all;
  node("natural-note").textContent = "每局统计最后 456 分钟，远离边界指每个 10 秒区间的后 8 秒。每种规则 " +
    fmt(overall.n) + " 个半秒时隙。缺少双边报价的时隙分别为 " +
    experiments.map(([k]) => fmt(stats.natural[k].all.missing)).join("、") + " 个。";
}

function timingView(stats) {
  alignmentView(stats);
  const m = view.outcome, modes = stats.clock, normal = modes.normal;
  const first = normal.points[0], late = normal.points.find(p => p.sec === 50);
  const moneyAxis = m === "net" || m === "mark", unit = moneyAxis ? "点" : "跳";
  node("clock-sample").textContent = "每个时点、每种规则 " + fmt(first.n) + " 次 · 种子 " + seedRange(evidence.clock_seeds);
  figures("timing-numbers", [
    ["动态混合 · 0 秒入场", fmt(first.impact, 2) + " 跳", "60 秒后相对无干预盘"],
    ["动态混合 · 50 秒入场", fmt(late.impact, 2) + " 跳", "平均成交 " + fmt(late.qty, 1) + " 手"],
    ["50 秒入场 · 账面", money(late.mark), "持有满 60 秒，还未平仓"],
    ["50 秒入场 · 实收", money(late.net), "成功退出 " + fmt(late.flat) + " / " + fmt(late.n) + " 次"]
  ]);
  plot("clock", {
    color: [ink, down, gold],
    grid: { left: 9, top: 62, right: 24, bottom: 12, containLabel: true },
    legend: { icon: "roundRect", itemHeight: 4, itemWidth: 16, textStyle: { fontSize: 12 } },
    xAxis: { ...axes, type: "category", data: normal.points.map(p => p.sec + " 秒"), boundaryGap: false, axisLine: { onZero: false } },
    yAxis: { ...valueAxis, name: unit, nameGap: 12 },
    tooltip: { ...tip, formatter: (rows) => rows[0].name + "入场 · " + outcomeNames[m] +
      rows.map(p => "<br>" + p.marker + p.seriesName + "　" + signed(p.value, 2) + " " + unit).join("") },
    series: Object.entries(anchors).map(([k, name]) => ({
      name, type: "line", symbol: "circle", symbolSize: 6,
      data: modes[k].points.map(p => p[m] ?? null), lineStyle: { width: k === "normal" ? 3 : 2 }
    }))
  });
  node("clock-reading").textContent = (moneyAxis
    ? "账面用第 60 秒的最新价估算。平仓从此时开始，只计实际入场且退完的样本。"
    : "冲击沿下单方向计正，采用同一时刻、同一报价规则下有单和无单的最新价之差。") +
    "动态混合下，0 秒和 50 秒入场的成本分别为 " + fmt(first.cost, 2) + " 与 " + fmt(late.cost, 2) +
    " 跳 / 手（相对干预前最新价，未计费）。50 秒入场，平仓盈利 " + fmt(late.won) + " / " + fmt(late.flat) + " 次。";
  const { buy, sell } = normal.late_sides;
  node("clock-reading").textContent += "分方向看，50 秒开始买入 / 卖出，平均 60 秒冲击分别为 " +
    fmt(buy.impact, 2) + " / " + fmt(sell.impact, 2) + " 跳，平均平仓收益 " +
    signed(buy.net) + " / " + signed(sell.net) + " 点。";
  table("anchors", Object.entries(anchors).map(([key, name]) => {
    const v = modes[key], latePoint = v.points.find(p => p.sec === 50);
    return [name, fmt(v.points[0].impact, 2), fmt(latePoint.impact, 2), signed(v.delta, 2), ci(v.ci, 2),
      total(v.points.map(p => p.residual)) + " / " + fmt(total(v.points.map(p => p.n)))];
  }), 0);
  table("sizes", [100,250,500].map(n => {
    const r = n === 500 ? normal : stats.sizes[n];
    return [n,fmt(r.points[0].qty,1),fmt(r.points.find(p => p.sec === 50).qty,1),
      signed(r.delta,2),ci(r.ci,2),fmt(r.full) + " / " + fmt(r.points[0].n),signed(r.full_delta,2)];
  }));
  node("clock-relative").textContent = "全用最新价后，50 秒与 0 秒的冲击差相对动态混合改变 " +
    signed(modes.live.relative, 2) + " 跳，95% 区间 " + ci(modes.live.relative_ci, 2) +
    "。动态混合下，两次均完整成交 500 手的 " + fmt(normal.full) + " 对，冲击差为 " +
    signed(normal.full_delta, 2) + " 跳。这个子集受成交难易影响。";
}

function show() {
  const id = ["timing","replay"].includes(location.hash.slice(1)) ? location.hash.slice(1) : "performance";
  for (const s of document.querySelectorAll("main > section")) s.hidden = s.id !== id;
  for (const a of document.querySelectorAll("nav a")) {
    if (a.hash === "#" + id) a.setAttribute("aria-current","page");
    else a.removeAttribute("aria-current");
  }
  node("filters").hidden = id === "replay";
  const panel = evidence.study[view.code][view.crowd];
  if (id === "replay") renderReplay();
  if (id === "timing") timingView(panel);
  if (id === "performance") performanceView(panel);
}

function start() {
  for (const key of Object.keys(view)) {
    const buttons = document.querySelectorAll("button[data-" + key + "]");
    const mark = () => buttons.forEach(b => b.setAttribute("aria-pressed", String(b.dataset[key] === view[key])));
    for (const b of buttons) b.addEventListener("click", () => {
      view[key] = b.dataset[key];
      mark();
      show();
    });
    mark();
  }
  setupReplay();
  window.addEventListener("hashchange", () => {
    show();
    window.scrollTo(0, 0);
  });
  window.addEventListener("resize", () => {
    for (const [id, chart] of charts) if (node(id).clientWidth) chart.resize();
  });
  show();
}
