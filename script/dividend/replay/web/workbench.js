"use strict";

const $ = (id) => document.getElementById(id);
const config = JSON.parse($("config").textContent);
const s = {
  run: 0,
  stock: config.stock,
  mode: "row",
  focus: 1,
  compare: config.periods[1],
  ma: false,
  volume: true,
  macd: true,
  preset: config.presets[0],
  signal: 11,
  flow: "net",
  kind: "hits",
  t: 0,
};
const game = () => config.runs[s.run];
const widthName = (w) => periodName(game(), w);
const wide = matchMedia("(min-width:1041px)");
const press = (el, x) => el.setAttribute("aria-pressed", String(x));
const badge = (n) => '<span class="' + direction(n) + '">' + sign(n) + "</span>";
const groups = {
  rotation: "轮动户",
  spread: "价差户",
  carry: "收息户",
  discount: "折价户",
  flow: "订单流户",
  fade: "反转户",
  trend: "趋势户",
  maker: "做市户",
  oracle: "全知席",
  chart: "看盘席",
  fund_north: "北辰",
  fund_south: "回澜",
  fund_tide: "潮汐",
  sma: "双均线",
  turtle: "海龟",
  pairs: "配对",
  bollinger: "布林带",
  shield: "防守户",
};
let data,
  widths = [],
  loading = 0,
  drawRequest = 0,
  messageTimer,
  inspection = null;
const cache = new Map();
const details = new Map();

function toast(message) {
  clearTimeout(messageTimer);
  $("toast").textContent = message;
  $("toast").hidden = false;
  messageTimer = setTimeout(() => ($("toast").hidden = true), 2600);
}

function detail(w) {
  if (!details.has(w)) details.set(w, Replay.details(game(), data.book, w));
  return details.get(w);
}

function active(i) {
  s.focus = i;
  panels.forEach((p) => p.el.classList.toggle("active", p.index === i));
}

function hover(origin, t = s.t) {
  if (!data || loading) return;
  for (const p of panels) p.showTime(t, origin);
  $("hovertext").textContent = origin ? "光标 T" + t + " · 单击定位" : "各周期共用回放时刻";
}

function select(i) {
  active(i);
  s.compare = panels[i].width;
  schedule();
}

const panels = config.periods.map(
  (width, i) =>
    new CandlePanel($("board"), i, width, {
      seek,
      activate: active,
      select,
      redraw: schedule,
      hover,
      expand: (i) => {
        s.mode = s.mode === "focus" ? s.previousLayout || "row" : "focus";
        select(i);
      },
    }),
);

function label(person, short = false) {
  const [account, generation, role] = data.book.people[person];
  const name = Object.hasOwn(groups, role) ? groups[role] : "";
  const id = "#" + Number(account) + (generation == null ? "" : " · " + Number(generation) + "代");
  return short ? name || id : name + "<em>" + id + "</em>";
}

function compare() {
  const g = game(),
    w = s.compare,
    rows = data.series[w].rows;
  const k = w === 1 && !Replay.covers(data.book, s.t) ? -1 : Replay.lastIndex(rows, s.t);
  $("compare").value = String(w);
  const columns = rows.slice(Math.max(0, k - 1), k + 1);
  const col = (tag, fn) =>
    "<tr><td>" +
    tag +
    "</td>" +
    columns.map((r) => "<td>" + fn(r, detail(w).get(r[0])) + "</td>").join("") +
    "</tr>";
  const low = (r, event) => {
    const x = event?.low;
    return x
      ? '<button class="' +
          direction(x.qty) +
          '" data-low="' +
          r[0] +
          '" title="查看 T' +
          x.tick +
          ' 的首笔最低价成交">' +
          price(r[3]) +
          (x.qty > 0 ? " 买" : " 卖") +
          "</button>"
      : price(r[3]);
  };
  const hit = columns.some((r) => detail(w).has(r[0]));
  const rowsHtml = [
    col("开 / 高", (r) => price(r[1]) + " / " + price(r[2])),
    col("最低价", low),
    col("收盘", (r) => price(r[4])),
    col("成交量", (r) => number(r[5])),
    col("轮动净买", (r) => badge(r[7])),
    col("三家净买", (r) => badge(Replay.funds(r))),
  ];
  if (hit) {
    rowsHtml.push(col("主动买 / 卖", (_, x) => (x ? number(x.buy) + " / " + number(x.sell) : "—")));
    rowsHtml.push(col("轮动 → 三家", (_, x) => number(x?.toFunds)));
    rowsHtml.push(col("三家 → 轮动", (_, x) => number(x?.toRotation)));
  }
  $("comparison").innerHTML =
    k < 0
      ? '<div class="nodata">这个周期尚无已收的成交柱。</div>'
      : "<table><thead><tr><th>收线时刻</th>" +
        columns
          .map((r) => {
            const d = Replay.interval(g, r[0], w).size;
            return "<th>T" + r[0] + (d < w ? " · " + d + " tick" : "") + "</th>";
          })
          .join("") +
        "</tr></thead><tbody>" +
        rowsHtml.join("") +
        "</tbody></table>";
  $("context").textContent = hit
    ? "点最低价回到该价的首笔成交。末两行只统计两组之间的直接成交，单位为股。"
    : "净买入包含主动和被动成交。只统计已收线，缺少逐笔覆盖时不推算对手。";
  return columns.at(-1);
}

function fallback(r) {
  $("ledgerTitle").textContent = "分组净买入";
  $("listing").hidden = true;
  $("tradetime").textContent = r ? widthName(s.compare) + " · T" + r[0] + " 止" : "";
  const g = game(),
    b = data.book;
  let note = "本局没有逐笔记录，无法还原主动方、挂单方和报价变化。";
  if (b) note = "逐笔覆盖 T" + b.first + " 至 T" + b.last + "。当前时刻不在覆盖范围。";
  else if (g.book) note = "本次逐笔摘录仅覆盖 " + g.book.symbols.join("、") + "。";
  let chart = "";
  if (r) {
    const fields = [
      ["轮动户", r[7]],
      ["三家合计", Replay.funds(r)],
      ["潮汐", r[8]],
      ["北辰", r[9]],
      ["回澜", r[10]],
    ];
    const max = Math.max(1, ...fields.map(([, n]) => Math.abs(n ?? 0)));
    chart = fields
      .map(
        ([name, n]) =>
          '<div class="netrow"><span>' +
          name +
          '</span><div class="track"><span class="fill ' +
          (n >= 0 ? "pos" : "neg") +
          '" style="width:' +
          (48 * Math.abs(n ?? 0)) / max +
          '%"></span></div><span class="val nums">' +
          badge(n) +
          "</span></div>",
      )
      .join("");
  }
  $("trades").innerHTML = chart + '<div class="flowfoot"></div>';
  $("trades").lastChild.textContent = note;
  if (b) {
    const jump = document.createElement("button");
    jump.textContent = "前往逐笔窗口";
    jump.onclick = () => seek(s.t < b.first ? b.first : b.last);
    $("trades").append(jump);
  }
}

function ledger(r) {
  const b = data.book,
    mark = !inspection && game().marks.find((m) => m.stock === s.stock && m.close === s.t);
  const t = mark?.tick ?? s.t;
  if (!Replay.covers(b, t)) return fallback(r);
  const changes = s.kind === "quotes";
  const events = b.events[t] || [];
  const trades = events.filter((a) => a[1] === "hit");
  const visible = changes ? events.filter((a) => a[6] !== a[7]) : trades;
  const selected = inspection
    ? trades.find((a) => a[0] === inspection.seq)
    : mark
      ? trades.find((a) => a[2] === mark.price)
      : null;
  $("ledgerTitle").textContent = mark ? "低点成交" : "当期逐笔";
  $("listing").hidden = false;
  for (const btn of $("listing").children) press(btn, btn.dataset.kind === s.kind);
  $("tradetime").textContent =
    "T" +
    t +
    " · " +
    trades.length +
    " 笔" +
    (trades.length ? " · 末笔 " + price(trades.at(-1)[2]) + " 元" : "");
  const buy = trades.reduce((a, x) => a + Math.max(0, x[3]), 0);
  const sell = trades.reduce((a, x) => a + Math.max(0, -x[3]), 0);
  let lead = "";
  if (selected) {
    const [, , px, q, actor, maker] = selected;
    lead =
      '<div class="tradefocus"><span class="focuspx">' +
      price(px) +
      " 元</span><span>" +
      label(actor, true) +
      '</span><b class="' +
      direction(q) +
      '">' +
      (q > 0 ? "主动买" : "主动卖") +
      " " +
      Math.abs(q) +
      ' 股</b><span class="muted">对手 ' +
      label(maker, true) +
      '</span><button class="push" id="switch-time">' +
      (inspection ? "返回对照 T" + inspection.returnTo : "查看 T" + t) +
      "</button></div>";
  }
  const headers = changes
    ? ["序号", "变化", "委托价", "股", "行为方", "同侧最优报价"]
    : ["序号", "方向", "价 / 元", "股", "主动方", "挂单方"];
  const quote = (p) => (p ? price(p) : "空");
  const lines = visible.map((e) => {
    const [seq, kind, px, q, a, m, before, after] = e;
    const tag = { post: "挂", cancel: "撤", pull: "批撤", hit: "吃" }[kind];
    const side = changes ? tag + (q > 0 ? "卖单" : "买单") : q > 0 ? "主动买" : "主动卖";
    const last = changes ? quote(before) + " → " + quote(after) : label(m);
    return (
      "<tr" +
      (e === selected ? ' class="selected"' : "") +
      '><td class="nums">' +
      seq +
      '</td><td class="' +
      direction(changes && kind !== "hit" ? -q : q) +
      '">' +
      side +
      '</td><td class="nums">' +
      price(px) +
      '</td><td class="nums">' +
      number(Math.abs(q)) +
      "</td><td>" +
      label(a) +
      "</td><td>" +
      last +
      "</td></tr>"
    );
  });
  const empty = changes ? "该 tick 没有改变最优报价的事件。" : "该 tick 在覆盖范围内，没有成交。";
  const table = lines.length
    ? '<div class="records"><table><thead><tr>' +
      headers.map((h) => "<th>" + h + "</th>").join("") +
      "</tr></thead><tbody>" +
      lines.join("") +
      "</tbody></table></div>"
    : '<div class="nodata">' + empty + "</div>";
  $("trades").innerHTML =
    lead +
    table +
    '<p class="footnote">主动买 ' +
    number(buy) +
    " 股 · 主动卖 " +
    number(sell) +
    " 股 · " +
    (changes ? "吃卖单为主动买，吃买单为主动卖" : "方向按主动方标识") +
    (b.roles ? "" : " · 部分账户未记录角色") +
    "</p>";
  const target = $("trades").querySelector(".selected");
  if (target) {
    const box = $("trades").querySelector(".records");
    box.scrollTop = target.getBoundingClientRect().top - box.getBoundingClientRect().top - 76;
  }
  if (selected)
    $("switch-time").onclick = () => {
      if (inspection) seek(inspection.returnTo);
      else inspect(t, selected[0]);
    };
}

function profile(g) {
  $("calendar").textContent = g.period ? g.opened + " tick / 日" : "连续交易";
  $("hours").textContent =
    (g.period
      ? "每天 " + g.period + " tick，前 " + g.opened + " 个开市，随后休市 " + (g.period - g.opened) + " 个。"
      : "本局连续交易。") +
    "本页覆盖 T" +
    g.first +
    " 至 T" +
    g.last +
    "。" +
    (g.hasBars ? "行情以 " + g.base + " tick 记录。" : "本局没有行情文件。") +
    (g.cut ? "导出已截断，未嵌入后续行情和案例标注。" : "本页用于局后复盘，允许向后查看。");
  $("coverage").textContent = g.book
    ? "逐笔覆盖 " +
      g.book.symbols.join("、") +
      " 的 T" +
      g.book.first +
      " 至 T" +
      g.book.last +
      "，仅保留成交与最优报价变化。" +
      (g.bookRevision ? "逐笔来自同局复演，原局与复演版本分别列在来源中。" : "")
    : "本页不含逐笔。未记录的项目不作推断。";
  $("finger").textContent = [
    "目录 " + g.source,
    "行情版本 " + (g.revision || "未标注"),
    "摘要 SHA-256 " + g.hash,
    g.bookRevision ? "逐笔复演版本 " + g.bookRevision : "",
    g.bookHash ? "摘录 SHA-256 " + g.bookHash : "",
  ]
    .filter(Boolean)
    .join("\n");
  $("provenance").textContent = [
    g.level,
    g.threads + " 线程",
    number(g.accounts) + " 户",
    "种子 " + g.seed,
    g.audit ? "审计局" : "普通局",
    g.revision?.slice(0, 8),
  ]
    .filter(Boolean)
    .join(" · ");
}

function controls() {
  const g = game();
  const anchors = $("anchors");
  anchors.replaceChildren();
  for (const m of g.marks.filter((m) => m.stock === s.stock)) {
    const btn = document.createElement("button");
    btn.dataset.t = m.close;
    btn.textContent = m.label;
    btn.title = "查看 T" + m.tick + " 的成交和 T" + m.close + " 已收的 60 tick K 线";
    btn.onclick = () => {
      s.compare = config.periods[1];
      panels[1].width = s.compare;
      panels[1].reset();
      active(1);
      seek(m.close);
    };
    anchors.appendChild(btn);
  }
  anchors.hidden = !anchors.children.length;
  const stride = Number($("stride").value) || config.periods[0];
  $("stride").replaceChildren();
  for (const w of [...new Set([...config.periods, g.opened, 1])]) {
    if (w) $("stride").add(new Option(widthName(w), String(w)));
  }
  if ([...$("stride").options].some((o) => Number(o.value) === stride)) $("stride").value = stride;
  $("compare").replaceChildren();
  for (const w of widths) $("compare").add(new Option(widthName(w), String(w)));
  if (!widths.includes(s.compare)) s.compare = widths[1] ?? widths[0];
  for (const p of panels) {
    if (!widths.includes(p.width)) p.width = widths[p.index] ?? widths[0];
    p.reset();
    p.configure(g, widths, s.stock);
  }
  for (const opt of $("flow").options) {
    opt.disabled =
      (opt.value === "aggressive" && !data.book) || (opt.value === "direct" && !data.book?.roles);
    if (opt.disabled && s.flow === opt.value) s.flow = "net";
  }
  $("scrub").min = Replay.elapsed(g, g.first);
  $("scrub").max = Replay.elapsed(g, g.last);
  $("from").textContent = "T" + g.first;
  $("to").textContent = "T" + g.last;
}

function setLayout(mode) {
  if (mode !== "focus") s.previousLayout = mode;
  s.mode = mode;
  schedule();
}
function draw() {
  drawRequest = 0;
  if (!data || loading) return;
  const g = game();
  const layout = !wide.matches && s.mode === "row" ? "column" : s.mode;
  $("day").textContent = g.period
    ? "第 " + Replay.day(g, s.t) + " 日 · " + (1 + (s.t % g.period)) + " / " + g.opened + " tick"
    : "回放时刻";
  $("time").textContent = "T" + s.t;
  $("scrub").value = Replay.elapsed(g, s.t);
  if (document.activeElement !== $("tval")) $("tval").value = s.t;
  $("prev").disabled = s.t === g.first;
  $("next").disabled = s.t === g.last;
  for (const btn of $("anchors").children) press(btn, +btn.dataset.t === s.t);
  for (const btn of $("layout").children) press(btn, btn.dataset.layout === layout);
  $("board").dataset.mode = layout;
  for (const key of ["ma", "volume", "macd"]) press($(key), s[key]);
  $("param").disabled = !s.macd;
  $("param").value = config.presets.indexOf(s.preset);
  $("flow").value = s.flow;
  $("hovertext").textContent = "各周期共用回放时刻";
  s.highlight = inspection || g.marks.find((m) => m.stock === s.stock && m.close === s.t);
  active(s.focus);
  for (const p of panels) {
    p.el.hidden = s.mode === "focus" && s.focus !== p.index;
    if (!p.el.hidden) p.paint(g, s, data.series[p.width], detail(p.width));
  }
  const current = compare();
  ledger(current);
  const w = Number($("stride").value);
  const next = Replay.advance(g, s.t, 1, w);
  $("cuttext").textContent = inspection
    ? "正在查看低点成交 T" + s.t
    : s.highlight
      ? "低点成交 T" + s.highlight.tick + " · 60 tick 收线 T" + s.highlight.close
      : s.t < g.last
        ? widthName(w) + " 下一步 T" + next
        : "已到导出区间末尾";
}
function schedule() {
  if (!drawRequest) drawRequest = requestAnimationFrame(draw);
}
function clearInspection() {
  if (inspection) {
    panels[0].width = inspection.oldWidth;
    s.focus = inspection.oldFocus;
    inspection = null;
  }
}
function seek(t) {
  const g = game();
  if (!Replay.open(g, t)) {
    toast("请在 T" + g.first + " 到 T" + g.last + " 之间选择开市时刻");
    $("tval").value = s.t;
    return;
  }
  clearInspection();
  s.t = t;
  $("tval").value = t;
  panels.forEach((p) => (p.shift = 0));
  schedule();
}
function inspect(t, seq) {
  const returnTo = inspection?.returnTo ?? s.t;
  seek(t);
  const trade = data.book.events[t].find((x) => x[0] === seq);
  inspection = { seq, returnTo, tick: t, price: trade[2], oldWidth: panels[0].width, oldFocus: s.focus };
  panels[0].width = 1;
  s.kind = "hits";
  active(0);
  schedule();
}
function step(dir, fine = false) {
  seek(Replay.advance(game(), s.t, dir, fine ? 1 : Number($("stride").value)));
}
function reset() {
  clearInspection();
  Object.assign(s, {
    ma: false,
    volume: true,
    macd: true,
    flow: "net",
    kind: "hits",
    focus: 1,
    mode: "row",
    previousLayout: "row",
    preset: config.presets[0],
    signal: 11,
    compare: config.periods[1],
  });
  panels.forEach((p, i) => {
    p.width = config.periods[i];
    p.reset();
  });
  $("stride").value = config.periods[0];
  controls();
  seek(game().at);
}
function showSummary(g) {
  $("summary").innerHTML =
    "<h2>本局仅保存了结算汇总</h2><p>没有行情或逐笔可供绘图。下一局使用默认 market 档位即可查看多周期行情。</p>" +
    "<table><thead><tr><th>股票</th><th>成交笔数</th><th>收盘价 / 元</th></tr></thead><tbody>" +
    g.summary
      .map((r, i) => "<tr><td></td><td>" + number(r.trades) + "</td><td>" + price(r.close) + "</td></tr>")
      .join("") +
    "</tbody></table>";
  $("summary")
    .querySelectorAll("tbody tr")
    .forEach((el, i) => (el.firstChild.textContent = g.summary[i].stock));
}

let version = 0;
async function loadStock(index, stock, t) {
  const request = (loading = ++version);
  clearInspection();
  const g = config.runs[index],
    j = g.symbols.indexOf(stock);
  s.run = index;
  s.stock = stock;
  s.t = t;
  profile(g);
  $("source").value = String(index);
  $("symbols").replaceChildren();
  $("symbols").hidden = !!g.summary;
  for (const name of g.symbols) {
    const btn = document.createElement("button");
    btn.textContent = name;
    press(btn, name === stock);
    btn.onclick = () => {
      if (name !== s.stock) loadStock(index, name, s.t);
    };
    $("symbols").append(btn);
  }
  $("desk").hidden = true;
  $("summary").hidden = !g.summary;
  $("status").hidden = !!g.summary;
  $("status").textContent = "正在读取 " + stock + " 的本地行情…";
  data = null;
  if (g.summary) {
    showSummary(g);
    loading = 0;
    return;
  }
  try {
    const key = "data-" + index + "-" + j;
    const result = cache.get(key) ?? (await Replay.unpack($(key).textContent));
    if (request !== loading) return;
    cache.set(key, result);
    if (cache.size > 2) cache.delete(cache.keys().next().value);
    data = result;
    details.clear();
    widths = [...new Set([...config.periods, g.opened, g.base, 1])].filter((w) => data.series[w]);
    controls();
    $("desk").hidden = false;
    $("status").hidden = true;
    loading = 0;
    draw();
  } catch (error) {
    if (request !== version) return;
    loading = 0;
    $("status").hidden = false;
    $("status").textContent = "无法读取内嵌行情。请使用支持 gzip 解压的现代浏览器。" + error.message;
    console.error(error);
  }
}

config.runs.forEach((g, i) => {
  const short = g.name.length > 22 ? g.name.slice(0, 21) + "…" : g.name;
  const opt = new Option(i + 1 + " · " + short, String(i));
  opt.title = g.name + " · " + g.source;
  $("source").add(opt);
});
config.presets.forEach((p, i) => $("param").add(new Option(p.join(" / "), String(i))));
$("source").onchange = (e) => {
  const i = Number(e.target.value),
    g = config.runs[i];
  loadStock(i, g.symbols.includes(s.stock) ? s.stock : config.stock, g.at);
};
$("comparison").onclick = (e) => {
  const btn = e.target.closest("[data-low]");
  if (!btn) return;
  const t = Number(btn.dataset.low),
    x = detail(s.compare).get(t).low;
  inspect(x.tick, x.seq);
};
$("compare").onchange = (e) => {
  s.compare = Number(e.target.value);
  ledger(compare());
};
$("flow").onchange = (e) => {
  s.flow = e.target.value;
  schedule();
};
$("param").onchange = (e) => {
  s.preset = config.presets[Number(e.target.value)];
  s.signal = 11 + 3 * Number(e.target.value);
  schedule();
};
for (const key of ["volume", "macd", "ma"])
  $(key).onclick = () => {
    s[key] = !s[key];
    schedule();
  };
for (const b of $("layout").children) b.onclick = () => setLayout(b.dataset.layout);
for (const b of $("listing").children)
  b.onclick = () => {
    s.kind = b.dataset.kind;
    ledger(compare());
  };
$("jump").onsubmit = (e) => {
  e.preventDefault();
  const raw = $("tval").value.trim().replace(/^T/i, "");
  seek(/^\d+$/.test(raw) ? Number(raw) : NaN);
  $("tval").blur();
};
$("scrub").oninput = (e) => seek(Replay.wall(game(), Number(e.target.value)));
$("stride").onchange = schedule;
$("prev").onclick = () => step(-1);
$("next").onclick = () => step(1);
$("reset").onclick = reset;
$("guide").onclick = () => $("help").showModal();
$("done").onclick = () => $("help").close();
window.addEventListener("keydown", (e) => {
  if (
    !data ||
    loading ||
    $("help").open ||
    e.altKey ||
    e.ctrlKey ||
    e.metaKey ||
    e.target.matches("input,select,textarea")
  )
    return;
  if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
    e.preventDefault();
    step(e.key === "ArrowRight" ? 1 : -1, e.shiftKey);
  }
  if (e.key === "Escape" && s.mode === "focus") setLayout(s.previousLayout || "row");
});
new ResizeObserver(schedule).observe($("board"));
window.addEventListener("resize", schedule);
loadStock(0, config.stock, game().at);
