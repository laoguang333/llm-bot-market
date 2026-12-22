"use strict";

const aggregate = typeof module === "undefined" ? turnBars : require("./shared-bars.js").turnBars;
const PERIODS = [5, 20, 50, 100, 250, 500];
const VIEWS = { 5: [20, 100], 20: [5, 100], 50: [5, 250], 100: [20, 500], 250: [50, 100], 500: [20, 100] };
const UP = "#ff626c",
  DOWN = "#30d7c6",
  DIM = "#9cb2c7",
  GOLD = "#ffcc78",
  CENTER = "#7dceff",
  FG = "#e4eaf1";
const MA = [
  [5, "#e8e9f4"],
  [20, "#f3c05e"],
  [60, "#bc91ff"],
];
const KINDS = { up: "上行", down: "下行", box: "窄幅", crest: "冲高回落", trough: "下探回升", other: "混合" };
const CASES = [
  ["横盘后的急涨急跌", 37200006, 2, 13259, 20],
  ["上涨后加速见顶", 37200004, 8, 13499, 20],
  ["S3 同股对照 · 涨后延续", 37200003, 3, 12479, 5],
  ["S3 同股对照 · 涨后回落", 37200003, 3, 14599, 5],
  ["缓步上行", 37200010, 7, 13499, 5],
  ["连续走弱", 37200005, 7, 11499, 5],
  ["下探回升", 37200005, 10, 12499, 5],
  ["负分红中心 · S5", 37200009, 5, 7499, 100],
];
const show = (x, n = 2) => (Number.isFinite(x) ? x.toFixed(n) : "—");
const signed = (x, n = 2) => (Number.isFinite(x) ? (x > 0 ? "+" : "") + show(x, n) : "—");
const qty = (x) => (Number.isFinite(x) ? x.toLocaleString("en-US") : "—");
const pct = (x) => (Number.isFinite(x) ? signed(x) + "%" : "—");
const side = (x) => (x > 0 ? UP : x < 0 ? DOWN : DIM);
const ink = (label, v, c = FG) => `<span style="color:${c}"><i>${label}</i>${v}</span>`;
const refAt = (period, tick) => Math.floor((tick + 1) / period) - 1;
const lastTime = (pack) => pack.meta.ticks - 1;
const bounds = (n, i, span) => {
  const size = Math.min(n, span),
    start = Math.max(0, Math.min(n - size, i - Math.floor(size * 0.57)));
  return [start, start + size - 1];
};
async function inflate(encoded) {
  const bytes = Uint8Array.from(atob(encoded), (c) => c.charCodeAt(0));
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));
  return new Response(stream).json();
}

function compute(raw, period) {
  const n = period / 5,
    bars = aggregate(raw, period);
  let fast = null,
    slow = null,
    signal = 0,
    previous = 12;
  const sums = [0],
    valid = [0];
  for (const [i, r] of bars.entries()) {
    const slice = raw.slice(i * n, (i + 1) * n);
    r.chase = slice.reduce((s, b) => s + b[16], 0);
    r.exit = slice.reduce((s, b) => s + b[17], 0);
    r.held = slice.at(-1)[18];
    const c = r.candle?.[1];
    sums.push(sums.at(-1) + (c ?? 0));
    valid.push(valid.at(-1) + (c != null ? 1 : 0));
    for (const [len] of MA) {
      r["ma" + len] =
        i + 1 >= len && valid[i + 1] - valid[i + 1 - len] === len
          ? (sums[i + 1] - sums[i + 1 - len]) / len
          : null;
    }
    if (c == null) {
      r.change = r.delta = r.dif = r.dea = r.hist = null;
      continue;
    }
    r.delta = c - previous;
    r.change = (100 * r.delta) / previous;
    previous = c;
    fast = fast == null ? c : fast + ((c - fast) * 2) / 13;
    slow = slow == null ? c : slow + ((c - slow) * 2) / 27;
    r.dif = fast - slow;
    signal += ((r.dif - signal) * 2) / 10;
    r.dea = signal;
    r.hist = 2 * (r.dif - signal);
  }
  return bars;
}

function byTick(series, period, tick) {
  const index = refAt(period, tick);
  return index >= 0 && index < series.length ? series[index] : null;
}

function quote(r, primary, ma) {
  if (!r) return '<span class="timestamp">此时该周期尚未收线</span>';
  const [o, c, l, h] = r.candle || [];
  const line = (v) => '<div class="metrics">' + v.join("") + "</div>";
  const main = [
    `<span class="timestamp">T ${r.end}</span>`,
    ink("开", show(o)),
    ink("高", show(h)),
    ink("低", show(l)),
    ink("收", show(c), side(r.change)),
    ink(primary ? signed(r.delta) : "", pct(r.change), side(r.change)),
  ];
  if (primary)
    main.push(ink("量", qty(r.volume)), ink("均", show(r.mean)), ink("分红中心", show(r.center, 3), CENTER));
  const mac = [
    ink("DIF", show(r.dif, 3), "#e6eef7"),
    ink("DEA", show(r.dea, 3), GOLD),
    ink("柱", signed(r.hist, 3), side(r.hist)),
  ];
  if (primary && ma) for (const [n, color] of MA) mac.push(ink("MA" + n, show(r["ma" + n]), color));
  return line(main) + line(mac);
}
function flowQuote(mode, r) {
  if (!r) return "尚未收线";
  switch (mode) {
    case "rush":
      return (
        ink("追价买", qty(r.chase), UP) +
        ink("快退卖", qty(r.exit), DOWN) +
        ink("追价占比", r.volume ? show((100 * r.chase) / r.volume, 1) + "%" : "—")
      );
    case "income":
      return (
        ink("领息", qty(r.income), GOLD) +
        ink("趋势", qty(r.trend), "#78baf7") +
        ink("逆向", qty(r.fade), "#c09cff")
      );
    case "dividend":
      return ink("每股平均中心", show(r.center, 3), CENTER) + ink("单位", "千分之一分", DIM);
    case "inventory":
      return ink("已确认待回本", qty(r.held) + " 股", GOLD);
  }
}

function options(rows, period, settings) {
  const { main, mode, anchor, avg, height, width, lo, hi } = settings;
  const dense = width < 610;
  const top = main ? 15 : 9;
  const bottom = main ? 49 : 25;
  const H = height - top - bottom;
  const left = main ? (dense ? 49 : 59) : 44,
    right = main ? 14 : 11;
  const dim = main ? 12 : 11;
  const separate = main && settings.centers !== false && mode !== "dividend";
  const centerIndex = !main ? -1 : separate ? 4 : mode === "dividend" ? 3 : -1;
  const bottomIndex = main ? 3 : 1;
  // Keep the existing volume, MACD and flow axis IDs when inserting the center below the price.
  const splits = separate
    ? [
        [0, 0.374],
        [0.59, 0.073],
        [0.715, 0.123],
        [0.89, 0.11],
        [0.426, 0.112],
      ]
    : main && mode === "dividend"
      ? [
          [0, 0.37],
          [0.422, 0.089],
          [0.563, 0.143],
          [0.758, 0.242],
        ]
      : main
        ? [
            [0, 0.445],
            [0.501, 0.095],
            [0.661, 0.14],
            [0.862, 0.138],
          ]
        : [
            [0, 0.603],
            [0.73, 0.27],
          ];
  const grid = splits.map(([a, b]) => ({ left, right, top: top + H * a, height: H * b }));
  const panels = grid.map((_, i) => i),
    mac = main ? 2 : 1;
  const mark = refAt(period, anchor);
  const times = rows.map((r) => String(r.end));
  const bars = (name, panel, data, color, extra = {}) => ({
    name,
    type: "bar",
    xAxisIndex: panel,
    yAxisIndex: panel,
    data,
    barWidth: "74%",
    barGap: "-100%",
    itemStyle: { color },
    silent: true,
    animation: false,
    ...extra,
  });
  const line = (name, panel, data, color, extra = {}) => ({
    name,
    type: "line",
    xAxisIndex: panel,
    yAxisIndex: panel,
    showSymbol: false,
    lineStyle: { color, width: main ? 1.35 : 1.18 },
    itemStyle: { color },
    data,
    connectNulls: false,
    silent: true,
    z: 5,
    ...extra,
  });
  const tickLine =
    mark >= 0 && mark < rows.length
      ? {
          silent: true,
          animation: false,
          symbol: ["none", "none"],
          lineStyle: { type: "dashed", color: GOLD, width: 1, opacity: 0.82 },
          label: { show: false },
          data: [{ xAxis: times[mark] }],
        }
      : undefined;
  const candles = rows.map((x) => x.candle || ["-", "-", "-", "-"]);
  const series = [
    {
      type: "candlestick",
      name: "成交价",
      data: candles,
      animation: false,
      large: false,
      silent: true,
      barMaxWidth: 20,
      barMinWidth: 0.45,
      itemStyle: { color: UP, color0: DOWN, borderColor: UP, borderColor0: DOWN, borderColorDoji: DIM },
      markLine: tickLine,
    },
  ];
  if (avg)
    for (const [n, color] of MA) {
      if (!main && n !== 20) continue;
      series.push(
        line(
          "MA" + n,
          0,
          rows.map((x) => x["ma" + n]),
          color,
        ),
      );
    }
  const histColor = (p) => (p.value >= 0 ? UP : DOWN);
  if (main)
    series.push(
      bars(
        "成交量",
        1,
        rows.map((x) => x.volume),
        (p) => {
          const c = rows[p.dataIndex]?.candle;
          return !c ? DIM : side(c[1] - c[0]);
        },
        { markLine: tickLine },
      ),
    );
  series.push(
    bars(
      "MACD",
      mac,
      rows.map((x) => x.hist),
      histColor,
      { markLine: tickLine },
    ),
    line(
      "DIF",
      mac,
      rows.map((x) => x.dif),
      FG,
    ),
    line(
      "DEA",
      mac,
      rows.map((x) => x.dea),
      GOLD,
    ),
  );
  let attr;
  if (main) {
    switch (mode) {
      case "rush":
        attr = "研究归因    追价买入（上） / 快速退出（下） · 股";
        series.push(
          bars(
            "追价",
            3,
            rows.map((x) => x.chase),
            UP,
            { markLine: tickLine },
          ),
          bars(
            "快退",
            3,
            rows.map((x) => -x.exit),
            DOWN,
          ),
        );
        break;
      case "inventory":
        attr = "研究归因    待回本持仓 · 股";
        series.push(
          line(
            "待回本",
            3,
            rows.map((x) => x.held),
            GOLD,
            { markLine: tickLine, areaStyle: { opacity: 0.11, color: GOLD } },
          ),
        );
        break;
      case "income":
        attr = "研究归因    领息 / 趋势 / 逆向 · 净买入股数";
        series.push(
          line(
            "领息",
            3,
            rows.map((x) => x.income),
            GOLD,
            { markLine: tickLine },
          ),
          line(
            "趋势",
            3,
            rows.map((x) => x.trend),
            "#78baf7",
          ),
          line(
            "逆向",
            3,
            rows.map((x) => x.fade),
            "#c09cff",
          ),
        );
        break;
      case "dividend":
        attr = "研究归因    平均分红中心 · 千分之一分";
        break;
    }
  }
  if (centerIndex >= 0) {
    series.push(
      line(
        "分红中心",
        centerIndex,
        rows.map((x) => x.center),
        CENTER,
        { markLine: tickLine },
      ),
    );
  }
  const caption = (label, i) => ({
    type: "text",
    silent: true,
    left,
    top: grid[i].top - (main ? 19 : 16),
    style: {
      text: label,
      font: (main ? "12px" : "11px") + " Microsoft YaHei UI,sans-serif",
      fill: i === centerIndex ? CENTER : DIM,
    },
  });
  const labels = [caption("MACD  (12, 26, 9)", mac)];
  if (main) labels.push(caption("成交量 · 股", 1), caption(attr, 3));
  if (separate)
    labels.push(
      caption(
        dense ? "分红中心 · 千分之一分" : "分红中心　1,600 名领息者均值 · 千分之一分 / 股 / tick",
        centerIndex,
      ),
    );
  const compactNum = (v) =>
    Math.abs(v) >= 10000
      ? Number((v / 10000).toFixed(1)) + "万"
      : Math.abs(v) >= 1000
        ? Number((v / 1000).toFixed(1)) + "k"
        : String(Number(v.toFixed(2)));
  const axis = panels.map((i) => ({
    gridIndex: i,
    axisLine: { show: true, lineStyle: { color: "#324150" } },
    axisTick: { show: false },
    splitLine: { show: true, lineStyle: { color: "#223141", width: 1 } },
    axisLabel: { color: DIM, fontSize: dim, fontFamily: "Consolas, sans-serif", hideOverlap: true },
  }));
  const zoom = {
    xAxisIndex: panels,
    filterMode: "filter",
    startValue: lo,
    endValue: hi,
    minValueSpan: Math.min(12, Math.max(0, rows.length - 1)),
  };
  return {
    animation: false,
    backgroundColor: "transparent",
    textStyle: { fontFamily: "Microsoft YaHei UI, sans-serif" },
    axisPointer: { link: [{ xAxisIndex: "all" }], label: { backgroundColor: "#445364" } },
    tooltip: {
      trigger: "axis",
      showContent: false,
      axisPointer: { type: "cross", lineStyle: { color: "#7896ae" }, crossStyle: { color: "#7896ae" } },
    },
    grid,
    graphic: labels,
    xAxis: axis.map((a, i) => ({
      ...a,
      type: "category",
      data: times,
      boundaryGap: true,
      splitLine: { show: false },
      axisLine: { ...a.axisLine, onZero: false },
      axisLabel: { ...a.axisLabel, show: i === bottomIndex, margin: 7 },
      axisPointer: { label: { show: i === bottomIndex } },
    })),
    yAxis: axis.map((a, i) => ({
      ...a,
      type: "value",
      scale: i === 0 || i === centerIndex,
      axisLine: { show: false },
      splitNumber: i === 0 ? (main ? 5 : 3) : 2,
      axisLabel: {
        ...a.axisLabel,
        formatter: i === 0 ? (v) => show(v) : i === mac ? (v) => String(Number(v.toFixed(3))) : compactNum,
      },
      axisPointer: {
        label: { precision: i === 0 ? 2 : i === mac || i === centerIndex ? 3 : 0 },
      },
    })),
    dataZoom: [
      {
        type: "inside",
        ...zoom,
        moveOnMouseMove: true,
        zoomOnMouseWheel: true,
        moveOnMouseWheel: false,
        throttle: 25,
      },
      ...(main
        ? [
            {
              type: "slider",
              ...zoom,
              showDetail: false,
              left,
              right,
              height: 15,
              bottom: 4,
              borderColor: "#2e4354",
              fillerColor: "#37597588",
              handleStyle: { color: "#7899b3" },
              brushSelect: false,
              dataBackground: { lineStyle: { color: "#7999b5" }, areaStyle: { color: "#2c4a65" } },
            },
          ]
        : []),
    ],
    series,
  };
}

async function begin() {
  const $ = (id) => document.getElementById(id);
  const pack = window.horizonPack;
  if (pack.meta.period !== 5 || pack.meta.ticks !== 15000 || pack.paths.length !== 100)
    throw Error("批次信息有误");
  const seedList = pack.meta.seeds,
    final = lastTime(pack);
  const setButton = (node, state) => node.setAttribute("aria-pressed", String(state));
  const make = (tag, label) => {
    const el = document.createElement(tag);
    el.textContent = label;
    return el;
  };
  const button = (label, fn) => {
    const el = make("button", label);
    el.onclick = fn;
    return el;
  };
  const cards = [];
  const cache = new Map();
  let seed,
    stock,
    period,
    companions,
    anchor,
    raw,
    focus,
    plotted = [],
    events = [],
    segments = [],
    request = 0,
    fullscreen = false;
  const asof = () => $("asof").checked;
  const key = (s, k) => s + "-" + k;
  const current = (x) => x.seed === seed && x.stock === stock;
  const selected = (n, t) => Math.max(0, Math.min(n - 1, t));
  const preset = () =>
    CASES.findIndex(([, s, k, t, p]) => s === seed && k === stock && t === anchor && p === period);
  const reportError = (e) => {
    $("loading").hidden = false;
    $("study").inert = false;
    $("loading").textContent = "无法载入行情。" + e.message;
  };
  function coordinates() {
    const fields = location.hash.slice(1).split("-").map(Number);
    if (
      (fields.length === 4 ||
        (fields.length === 6 &&
          fields.slice(4).every((x) => PERIODS.includes(x)) &&
          new Set(fields.slice(3)).size === 3)) &&
      seedList.includes(fields[0]) &&
      Number.isInteger(fields[1]) &&
      fields[1] > 0 &&
      fields[1] <= 10 &&
      Number.isInteger(fields[2]) &&
      fields[2] >= 4 &&
      fields[2] <= final &&
      PERIODS.includes(fields[3])
    )
      return fields;
    return CASES[0].slice(1);
  }
  function stockMenu() {
    for (const s of seedList) $("seed").add(new Option(String(s), String(s)));
    for (let k = 1; k <= 10; k++) {
      const el = button("S" + k, () => switchTo(seed, k, anchor, period, ...companions));
      el.value = String(k);
      if (k === 5) el.title = "基础分红中心为负";
      $("stocks").append(el);
    }
    $("seed").onchange = () => switchTo(Number($("seed").value), stock, anchor, period, ...companions);
    $("cases").add(new Option("自由查看", ""));
    CASES.forEach(([label], i) => $("cases").add(new Option(label, String(i))));
    $("cases").onchange = () => {
      const val = $("cases").value;
      if (val !== "") {
        $("asof").checked = false;
        switchTo(...CASES[Number(val)].slice(1));
      }
    };
    for (const p of PERIODS) {
      const el = button(p + " tick", () => go(anchor, p, focus, VIEWS[p]));
      el.value = String(p);
      $("periods").append(el);
    }
    const head = make("tr", "");
    head.append(make("th", "种子"));
    for (let k = 1; k <= 10; k++) head.append(make("th", "S" + k));
    $("universe").append(head);
    for (const s of seedList) {
      const row = make("tr", "");
      row.append(make("th", s));
      for (const x of pack.paths.filter((x) => x.seed === s)) {
        const cell = make("td", "");
        const el = button(pct(x.change), () => {
          $("directory").hidden = true;
          setButton($("matrix"), false);
          switchTo(s, x.stock, anchor, period, ...companions);
        });
        el.className = x.change >= 0 ? "up" : "down";
        el.append(make("small", "A × " + x.a_count));
        el.title = "S" + x.stock + " · " + s + "　最大回撤 " + pct(x.drawdown);
        cell.append(el);
        row.append(cell);
        cards.push([el, x]);
      }
      $("universe").append(row);
    }
    $("matrix").onclick = () => {
      $("directory").hidden = !$("directory").hidden;
      setButton($("matrix"), !$("directory").hidden);
    };
  }
  function describeEvent(item) {
    if (!item) return "可在任意 K 线处点击定位，T 为个人 tick";
    const x = item.row;
    if (item.kind === "peak")
      return asof()
        ? "选中事后确认的均价峰"
        : `峰前 60 tick ${pct(x.surge)}　峰后 100 tick 内最低 ${pct(x.fall100)}`;
    if (item.kind === "surge")
      return (
        `加速 ${pct(x.surge)}　追价占 ${show((100 * x.bought) / x.before_volume, 1)}%` +
        (asof() ? "" : `　100 tick 后 ${pct(x.ret100)}`)
      );
    return asof()
      ? "窗口分类来自完整历史"
      : `T ${x.start}–${x.end}　区间涨跌 ${pct(x.change)}　振幅 ${show(x.range_pct)}%`;
  }
  function prepare() {
    const peaks = pack.peaks.filter(current).map((row) => ({
      kind: "peak",
      tick: row.peak,
      label: row.strict ? "高位 A 杀 · 快速回吐" : "高位 A 杀",
      row,
    }));
    const triggers = pack.surges
      .filter(current)
      .map((row) => ({ kind: "surge", tick: row.tick, label: "加速 · " + pct(row.surge), row }));
    segments = pack.windows
      .filter(current)
      .map((row) => ({ kind: "span", tick: row.focus, label: KINDS[row.kind], row }));
    events = [...peaks, ...triggers, ...segments].sort((a, b) => a.tick - b.tick);
    $("events").replaceChildren(new Option("本股时点 · 选择事件", ""));
    events.forEach((e, j) => $("events").add(new Option("T " + e.tick + "　" + e.label, String(j))));
    $("segments").replaceChildren(
      ...segments.map((item) => {
        const r = item.row;
        const b = button(item.label, () => go(item.tick, period, item));
        b.setAttribute("data-kind", r.kind);
        b.append(make("small", r.start + "–"));
        b.title = `T ${r.start}–${r.end}　${pct(r.change)}　振幅 ${show(r.range_pct)}%`;
        return b;
      }),
    );
    $("footnote").textContent =
      "高位 A 杀 " +
      peaks.length +
      " 次　加速 " +
      triggers.length +
      " 次" +
      (stock === 5 ? "　S5 分红中心为负" : "");
  }
  function update() {
    document.title = `S${stock} · ${seed} · 长局复盘`;
    $("subject").textContent = "S" + stock;
    $("seed").value = String(seed);
    $("cases").value = preset() < 0 ? "" : String(preset());
    $("events").value = focus ? String(events.indexOf(focus)) : "";
    $("at").value = String(anchor);
    $("note").textContent = describeEvent(focus);
    $("prev").disabled = !events.some((e) => e.tick < anchor);
    $("next").disabled = !events.some((e) => e.tick > anchor);
    $("back").disabled = anchor <= period - 1;
    $("forward").disabled = anchor >= final;
    $("whole").textContent = asof() ? "此前全部" : "全程";
    $("single").textContent = fullscreen ? "多周期" : "单图";
    for (const b of $("periods").querySelectorAll("button")) setButton(b, Number(b.value) === period);
    for (const b of $("stocks").querySelectorAll("button")) setButton(b, Number(b.value) === stock);
    for (const [i, b] of Array.from($("segments").querySelectorAll("button")).entries())
      setButton(b, Math.floor(anchor / 1000) === i);
    for (const [b, x] of cards) setButton(b, current(x));
    $("source").textContent =
      `种子 ${seed}　S${stock}　·　4,004 个账户　·　模拟成交　·　${pack.meta.binary.slice(0, 10)}`;
    const custom = companions.some((v, i) => v !== VIEWS[period][i]);
    const hash = "#" + [seed, stock, anchor, period, ...(custom ? companions : [])].join("-");
    if (location.hash !== hash) history.replaceState(null, "", hash);
  }
  function extract(p) {
    if (!cache.has(p)) cache.set(p, compute(raw, p));
    return cache.get(p);
  }
  function display(t) {
    for (const [i, view] of plotted.entries()) {
      const r = byTick(view.all, view.p, t);
      $("read" + i).innerHTML = quote(r, i === 0, $("avg").checked);
      if (!i) $("reading").innerHTML = flowQuote($("attribute").value, r);
    }
  }
  function redraw(zoom) {
    if (!raw) return;
    const periods = [period, ...companions];
    plotted = periods.map((p) => ({ p, all: extract(p) }));
    update();
    for (const [i, { p }] of plotted.entries()) {
      if (!i) continue;
      const picker = $("period" + i);
      picker.replaceChildren(
        ...PERIODS.filter((x) => x !== period).map((x) => new Option(x + " tick", String(x))),
      );
      picker.value = String(p);
      $("label" + i).textContent = p < period ? "短周期" : "长周期";
    }
    display(anchor);
    charts.forEach((chart, i) => {
      if (i && fullscreen) return;
      const v = plotted[i],
        p = v.p;
      const index = refAt(p, anchor);
      const rows = asof() ? v.all.slice(0, index + 1) : v.all;
      v.count = rows.length;
      chart.resize();
      if (!rows.length) {
        chart.clear();
        chart.setOption({
          graphic: [
            {
              type: "text",
              top: "center",
              left: "center",
              style: { text: "尚无已收 K 线", fill: DIM, fontSize: 14 },
            },
          ],
        });
        return;
      }
      let span = i === 0 ? (p === 5 ? 220 : p === 20 ? 140 : 150) : i === 1 ? 92 : 150;
      if (focus?.kind === "span" && i === 0) span = Math.max(span, Math.ceil(1400 / p));
      const [lo, hi] = !i && zoom ? zoom : bounds(rows.length, index, span);
      const conf = {
        main: !i,
        mode: $("attribute").value,
        centers: $("centers").checked,
        anchor,
        avg: $("avg").checked,
        height: chart.getHeight(),
        width: chart.getWidth(),
        lo,
        hi,
      };
      chart.setOption(options(rows, p, conf), { notMerge: true, lazyUpdate: false });
    });
  }
  function go(t, p = period, choice = undefined, sides = companions) {
    if (!Number.isFinite(t) || !PERIODS.includes(p) || !raw) return;
    anchor = selected(final + 1, Math.max(4, Math.floor((t + 1) / 5) * 5 - 1));
    period = p;
    companions = sides.slice();
    focus = choice ?? events.find((e) => e.tick === anchor);
    redraw();
  }
  function switchTo(s, k, t, p, ...sides) {
    const id = ++request;
    $("loading").textContent = "正在载入 " + s + "  /  S" + k + " …";
    $("loading").hidden = false;
    $("study").inert = true;
    return inflate(pack.data[key(s, k)])
      .then((data) => {
        if (id !== request) return;
        if (data.length !== 3000) throw Error("数据长度有误");
        raw = data;
        cache.clear();
        seed = s;
        stock = k;
        $("loading").hidden = true;
        $("study").inert = false;
        $("study").hidden = false;
        prepare();
        go(t, p, undefined, sides.length ? sides : VIEWS[p]);
      })
      .catch((e) => {
        if (id === request) reportError(e);
      });
  }
  function currentZoom() {
    const z = charts[0].getOption().dataZoom?.[0];
    return z && Number.isFinite(z.startValue) && Number.isFinite(z.endValue)
      ? [z.startValue, z.endValue]
      : undefined;
  }
  function atPixel(chart, view, e) {
    if (!view?.count || e.offsetY < 0 || e.offsetY > chart.getHeight() - 20) return;
    const pos = chart.convertFromPixel({ xAxisIndex: 0 }, e.offsetX);
    if (!Number.isFinite(pos) || pos < 0 || pos >= view.count) return;
    const x = chart.convertToPixel({ xAxisIndex: 0 }, Math.round(pos));
    if (Math.abs(x - e.offsetX) > Math.max(26, chart.getWidth() / 20)) return;
    return view.all[Math.round(pos)]?.end;
  }
  function wire(chart, i) {
    const zr = chart.getZr();
    zr.on("click", (e) => {
      const t = atPixel(chart, plotted[i], e);
      if (t != null) go(t);
    });
    zr.on("mousemove", (e) => {
      const t = atPixel(chart, plotted[i], e);
      if (t == null) return;
      display(t);
      for (const [j, other] of charts.entries()) {
        if (j === i || fullscreen || !plotted[j]?.count) continue;
        const k = refAt(plotted[j].p, t);
        const x = k >= 0 ? other.convertToPixel({ xAxisIndex: 0 }, k) : NaN;
        if (Number.isFinite(x) && other.containPixel({ gridIndex: 0 }, [x, 30]))
          other.dispatchAction({ type: "updateAxisPointer", x, y: 30, currTrigger: "mousemove" });
        else other.dispatchAction({ type: "updateAxisPointer", currTrigger: "leave" });
      }
    });
    zr.on("globalout", () => {
      if (!raw) return;
      display(anchor);
      for (const c of charts)
        if (c !== chart) c.dispatchAction({ type: "updateAxisPointer", currTrigger: "leave" });
    });
  }
  stockMenu();
  $("study").hidden = false;
  const charts = [0, 1, 2].map((i) => echarts.init($("chart" + i), null, { renderer: "canvas" }));
  charts.forEach(wire);
  $("events").onchange = () => {
    if ($("events").value === "") return;
    const item = events[Number($("events").value)];
    go(item.tick, period, item);
  };
  for (const [key, step] of [
    ["prev", -1],
    ["next", 1],
  ]) {
    $(key).onclick = () => {
      const choices = step > 0 ? events : events.slice().reverse();
      const item = choices.find((e) => step * (e.tick - anchor) > 0);
      if (item) go(item.tick, period, item);
    };
  }
  $("back").onclick = () => go(Math.max(4, Math.ceil((anchor + 1) / period - 1) * period - 1));
  $("forward").onclick = () => go(Math.min(final, (refAt(period, anchor) + 2) * period - 1));
  $("at").onchange = () => go(Number($("at").value));
  $("at").onkeydown = (e) => {
    if (e.key === "Enter") $("at").blur();
  };
  $("fit").onclick = () => redraw();
  $("whole").onclick = () => redraw([0, Math.max(0, plotted[0].count - 1)]);
  $("single").onclick = () => {
    const z = currentZoom();
    fullscreen = !fullscreen;
    $("board").classList.toggle("solo", fullscreen);
    redraw(z);
  };
  for (let i = 1; i < 3; i++) {
    $("promote" + i).onclick = () => {
      const sides = companions.slice();
      sides[i - 1] = period;
      go(anchor, plotted[i].p, focus, sides);
    };
    $("period" + i).onchange = () => {
      const next = Number($("period" + i).value);
      if (!PERIODS.includes(next) || next === period) return;
      const j = 2 - i;
      if (companions[j] === next) companions[j] = companions[i - 1];
      companions[i - 1] = next;
      redraw(currentZoom());
    };
  }
  $("avg").onchange = () => redraw(currentZoom());
  $("centers").onchange = () => {
    if (!$("centers").checked && $("attribute").value === "dividend") $("attribute").value = "rush";
    redraw(currentZoom());
  };
  $("attribute").onchange = () => {
    if ($("attribute").value === "dividend") $("centers").checked = true;
    redraw(currentZoom());
  };
  $("asof").onchange = () => redraw();
  window.addEventListener("hashchange", () => switchTo(...coordinates()));
  window.addEventListener("keydown", (e) => {
    if (
      !raw ||
      e.altKey ||
      e.ctrlKey ||
      e.metaKey ||
      e.shiftKey ||
      ["INPUT", "SELECT", "TEXTAREA"].includes(e.target?.tagName)
    )
      return;
    if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
      e.preventDefault();
      $(e.key === "ArrowRight" ? "forward" : "back").click();
    }
  });
  let pending;
  window.addEventListener("resize", () => {
    clearTimeout(pending);
    pending = setTimeout(() => {
      if (raw) redraw(currentZoom());
    }, 100);
  });
  await switchTo(...coordinates());
}

if (typeof module !== "undefined")
  module.exports = { compute, inflate, quote, refAt, options, byTick, CASES, PERIODS, VIEWS, bounds };
else
  begin().catch((e) => {
    const box = document.getElementById("loading");
    box.hidden = false;
    box.textContent = "图表载入失败。请检查本地数据文件与浏览器版本。" + e.message;
  });
