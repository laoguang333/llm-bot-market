"use strict";

const labels = {
  entry: "只按任期考核",
  base: "五股基准",
  blind: "忽略关联估值",
  none: "取消关联收付",
  fixed: "固定人数",
  flat: "固定分红中心",
  quotes: "旧价差与做市",
  learn: "两类调整报价",
  "learn-maker": "仅做市调整报价",
  "learn-spread": "仅价差调整报价",
  original: "不确认反弹",
  all: "全部确认反弹",
  custody: "原仓托管",
  trim: "减全部超仓",
  slow: "原趋势退出",
  fast: "全员短趋势",
};
const groups = {
  carry: "持息",
  rotation: "轮动",
  discount: "折价",
  shield: "防守",
  trend: "趋势",
  fade: "逆向",
  spread: "单边价差",
  maker: "双边做市",
  flow: "订单流",
  turtle: "海龟突破",
  sma: "双均线",
  bollinger: "布林带回归",
  pairs: "配对调仓",
  chart: "看盘席",
  oracle: "全知席",
  fund_tide: "潮汐",
  fund_north: "北辰",
  fund_south: "回澜",
};
const caseNames = {
  first_sale: "首次减仓达 10 股",
  first: "最早离场",
  low: "停手时间最接近人数低点",
  recent: "任期未亏，近期亏损",
  again: "接手人也离场",
  largest: "减仓股数最多",
};
const palette = ["#bc4e3c", "#976115", "#3269ae", "#775795", "#008373"];
const red = "#ce454e",
  green = "#058372",
  muted = "#617682",
  ink = "#162f3b";
const number = (x, d = 0) =>
  x == null ? "—" : x.toLocaleString("zh-CN", { minimumFractionDigits: d, maximumFractionDigits: d });
const pct = (x, d = 1) => (x == null ? "—" : number(x * 100, d) + "%");
const sign = (x) => (x > 0 ? "up" : x < 0 ? "down" : "");
const money = (x, d = 0) => '<span class="' + sign(x) + '">' + (x > 0 ? "+" : "") + number(x, d) + "</span>";
const symbol = (i) => "S" + (i + 1);

async function inflate(text) {
  const raw = Uint8Array.from(atob(text), (ch) => ch.charCodeAt(0));
  const stream = new Blob([raw]).stream().pipeThrough(new DecompressionStream("gzip"));
  return JSON.parse(await new Response(stream).text());
}

function aggregate(data, period, ticks) {
  if (![5, 20, 50, 100, 250, 500].includes(period)) throw Error("周期无效");
  const result = [];
  const positions = data.holdings || [];
  let asOf = -1;
  for (let i = 0; i < data.people.length; i += period / 5) {
    const end = Math.min(i + period / 5, data.people.length);
    const activity = data.people.slice(i, end);
    const total = (batch, k) => batch.reduce((v, r) => v + r[k], 0);
    const stocks = data.series.map((raw) => {
      const rows = raw.slice(i, end);
      const valid = rows.filter((r) => r[4] > 0);
      return {
        candle: valid.length
          ? [
              valid[0][0],
              valid.at(-1)[1],
              Math.min(...valid.map((r) => r[2])),
              Math.max(...valid.map((r) => r[3])),
            ].map((v) => v / 100)
          : null,
        volume: total(rows, 4),
        value: total(rows, 5),
        count: total(rows, 6),
        center: rows.at(-1)[7],
        sample: rows.at(-1)[8],
        income: total(rows, 9),
        trend: total(rows, 10),
        liquidity: total(rows, 11),
      };
    });
    const [trading, closing, empty] = activity.at(-1);
    const minimum = Math.min(...activity.map((a) => a[5]));
    const trough = activity.findIndex((a) => a[5] === minimum);
    const at = (i + trough) * 5 + activity[trough][6];
    const last = Math.min(ticks, end * 5) - 1;
    while (asOf + 1 < positions.length && positions[asOf + 1][0] <= last) asOf++;
    result.push({
      start: i * 5,
      end: last,
      pairs: positions[asOf] || null,
      average: stocks.reduce((n, s) => n + s.center, 0) / stocks.length,
      observed: stocks.reduce((n, s) => n + s.sample, 0) / stocks.length,
      stocks,
      trading,
      closing,
      empty,
      minimum,
      at,
      exits: total(activity, 3),
      entries: total(activity, 4),
    });
  }
  return result;
}

function stressWindow(rows) {
  let at = 0;
  rows.forEach((r, i) => {
    if (r.minimum < rows[at].minimum) at = i;
  });
  const span = Math.min(rows.length - 1, Math.max(12, Math.round(rows.length * 0.22)));
  const low = Math.max(0, Math.min(rows.length - 1 - span, at - Math.floor(span * 0.55)));
  return [low, low + span];
}

function facts(r, i) {
  const s = r.stocks[i],
    c = s.candle;
  const price = c
    ? ["开 " + number(c[0], 2), "高 " + number(c[3], 2), "低 " + number(c[2], 2), "收 " + number(c[1], 2)]
    : ["无成交"];
  return [
    "<strong>" + symbol(i) + "　" + r.start + "–" + r.end + "</strong>",
    ...price,
    "量 " + number(s.volume),
    "中心 " + number(s.center, 2),
    "五股均值 " + number(r.average, 2),
    "在岗 " + number(r.trading),
    "退出 " + number(r.exits),
    "补员 " + number(r.entries),
  ]
    .map((t) => "<span>" + t + "</span>")
    .join("");
}

function option(rows, stock, opts = {}) {
  const compact = opts.mobile,
    x = [0, 1, 2, 3],
    main = rows.map((r) => r.stocks[stock]);
  const ticks = rows.map((r) => String(r.end));
  const heights = compact
    ? [
        [40, 166],
        [252, 55],
        [353, 95],
        [496, 84],
      ]
    : [
        [44, 218],
        [308, 68],
        [428, 108],
        [585, 82],
      ];
  const grid = heights.map(([top, height]) => ({
    left: compact ? 48 : 76,
    right: compact ? 15 : 36,
    top,
    height,
  }));
  const axes = ["收盘价", "成交量", "中心", "普通账户"];
  const line = (name, idx, data, color, width = 2, other = {}) => ({
    name,
    type: "line",
    xAxisIndex: idx,
    yAxisIndex: idx,
    data,
    showSymbol: false,
    lineStyle: { width, color },
    itemStyle: { color },
    emphasis: { focus: "series" },
    ...other,
  });
  const series = [
    {
      name: symbol(stock) + " 成交",
      type: "candlestick",
      xAxisIndex: 0,
      yAxisIndex: 0,
      data: main.map((r) => r.candle || ["-", "-", "-", "-"]),
      itemStyle: { color: red, color0: green, borderColor: red, borderColor0: green },
      barMaxWidth: 18,
    },
    {
      name: "成交量",
      type: "bar",
      xAxisIndex: 1,
      yAxisIndex: 1,
      data: main.map((r) => ({
        value: r.volume,
        itemStyle: { color: r.candle?.[1] >= r.candle?.[0] ? red : green, opacity: 0.78 },
      })),
      barMaxWidth: 18,
    },
    ...(opts.pairs || opts.average
      ? []
      : palette.map((color, i) =>
          line(
            symbol(i),
            2,
            rows.map((r) => r.stocks[i].center),
            color,
            i === stock ? 2.7 : 1.2,
            {
              z: i === stock ? 5 : 2,
              lineStyle: { width: i === stock ? 2.7 : 1.2, color, opacity: i === stock ? 1 : 0.58 },
            },
          ),
        )),
    line(
      "在岗",
      3,
      rows.map((r) => r.trading),
      "#075e70",
      2,
      { step: "end" },
    ),
    line(
      "含减仓",
      3,
      rows.map((r) => r.trading + r.closing),
      "#bb7419",
      1.3,
      { step: "end", lineStyle: { type: "dashed", width: 1.3 } },
    ),
  ];
  const pairNames = opts.pairNames || ["S1+S2 奖励", "S3+S4 扣款"];
  const averageNames = ["五股均值", "最高", "最低"];
  if (opts.average) {
    const edge = (f) => rows.map((r) => f(...r.stocks.map((s) => s.center)));
    series.push(
      line(
        averageNames[0],
        2,
        rows.map((r) => r.average),
        ink,
        2.5,
        { z: 4 },
      ),
      line(averageNames[1], 2, edge(Math.max), palette[0], 1.25),
      line(averageNames[2], 2, edge(Math.min), palette[2], 1.25),
    );
  }
  if (opts.pairs) {
    for (const [i, name] of pairNames.entries()) {
      const color = palette[i * 2];
      const value = (r) => r.pairs?.[i + 1] ?? null;
      series.push(line(name, 2, rows.map(value), color, 2, { step: "end" }));
      if (opts.reference)
        series.push(
          line(opts.referenceName + name, 2, opts.reference.map(value), color, 1.3, {
            step: "end",
            lineStyle: { type: "dashed", width: 1.3, opacity: 0.7 },
          }),
        );
    }
  }
  if (opts.sample && !opts.pairs)
    series.push(
      line("样本均值", 2, opts.average ? rows.map((r) => r.observed) : main.map((r) => r.sample), "#667786", 1, {
        z: 6,
        lineStyle: { width: 1.2, opacity: 0.8, type: "dotted" },
      }),
    );
  if (opts.comparison)
    series.push(
      line(
        "基准收盘",
        0,
        opts.comparison.map((r) => r.stocks[stock].candle?.[1] ?? null),
        "#69829a",
        1.5,
        { lineStyle: { type: "dashed", width: 1.5 } },
      ),
    );
  const h = (i, label) => ({
    text: label,
    left: compact ? 5 : 16,
    top: heights[i][0] - 32,
    textStyle: { color: ink, fontWeight: 600, fontSize: compact ? 12 : 13 },
  });
  const badge = (i, data) => ({
    data,
    right: compact ? 5 : 30,
    top: heights[i][0] - 32,
    itemWidth: 15,
    itemHeight: 9,
    itemGap: compact ? 6 : 17,
    textStyle: { fontSize: compact ? 10 : 12, color: muted },
  });
  return {
    animation: false,
    backgroundColor: "#fff",
    grid,
    title: [
      h(0, symbol(stock) + "  成交价 · 元"),
      h(1, "成交量 · 股"),
      h(
        2,
        opts.pairs
          ? compact
            ? "户均组数"
            : "组合持仓 · 每户组数"
          : compact
            ? "分红中心"
            : "每股分红中心 · 千分之一分 / tick",
      ),
      h(3, "普通交易员 · 人"),
    ],
    legend: [
      badge(0, opts.comparison ? ["基准收盘"] : []),
      badge(2, opts.pairs ? pairNames : opts.average ? averageNames : palette.map((_, i) => symbol(i))),
      badge(3, ["在岗", "含减仓"]),
    ],
    axisPointer: { link: [{ xAxisIndex: "all" }], label: { backgroundColor: ink } },
    tooltip: {
      trigger: "axis",
      confine: true,
      backgroundColor: "rgba(255,255,255,.97)",
      borderColor: "#bbcece",
      textStyle: { fontSize: 12, color: ink },
      axisPointer: { type: "cross", snap: true },
      formatter(items) {
        const index = items[0]?.dataIndex;
        if (index == null) return "";
        const row = rows[index],
          s = row.stocks[stock];
        if (opts.onFocus) opts.onFocus(index);
        const core = [
          "<b>" + symbol(stock) + "　tick " + row.start + "–" + row.end + "</b>",
          s.candle ? "开 " + number(s.candle[0], 2) + "　收 " + number(s.candle[1], 2) : "无成交",
          "成交 " + number(s.count) + " 笔　" + number(s.volume) + " 股",
          "持息等四类净买 " + number(s.income) + " 股",
          "趋势净买 " + number(s.trend) + " 股",
          "价差与做市净买 " + number(s.liquidity) + " 股",
          "中心 " + number(s.center, 2) + "　样本 " + number(s.sample, 2),
          "在岗 " + number(row.trading) + "　减仓 " + number(row.closing),
          "区间最低 " + number(row.minimum) + " 人 · tick " + row.at,
          "空缺 " + number(row.empty) + "　退出 " + row.exits + "　补员 " + row.entries,
        ];
        if (opts.average) core.push("五股均值 " + number(row.average, 2) + "　样本 " + number(row.observed, 2));
        if (opts.pairs) {
          const sizes = (p) => (p ? "奖励 " + number(p[1], 1) + "　扣款 " + number(p[2], 1) : "尚无采样");
          core.push("持仓" + (row.pairs ? " @ " + row.pairs[0] : "") + "　" + sizes(row.pairs));
          if (opts.reference) core.push(opts.referenceName + "　" + sizes(opts.reference[index].pairs));
        }
        return core.join("<br>");
      },
    },
    xAxis: x.map((i) => ({
      type: "category",
      gridIndex: i,
      data: ticks,
      axisTick: { show: false },
      axisLine: { lineStyle: { color: "#c7d7da" } },
      axisLabel: { show: i === 3, color: muted, hideOverlap: true, fontSize: 11 },
      axisPointer: { label: { show: i === 3 } },
    })),
    yAxis: axes.map((_, i) => ({
      gridIndex: i,
      type: "value",
      scale: i !== 1,
      splitNumber: i === 0 ? 5 : i === 1 ? 2 : 3,
      minInterval: i === 3 ? 1 : undefined,
      axisLabel: {
        color: muted,
        fontSize: 11,
        formatter: (v) =>
          i === 0
            ? number(v, 2)
            : i === 1 && v >= 10000
              ? number(v / 10000, 1) + "万"
              : number(v, i === 2 && v % 1 ? 1 : 0),
      },
      splitLine: { lineStyle: { color: "#e9efef" } },
    })),
    dataZoom: [
      { type: "inside", xAxisIndex: x, filterMode: "filter", zoomOnMouseWheel: "ctrl", moveOnMouseMove: true },
      {
        type: "slider",
        xAxisIndex: x,
        bottom: 13,
        left: grid[0].left,
        right: grid[0].right,
        height: 28,
        brushSelect: true,
        showDetail: true,
        borderColor: "#dbe6e6",
        fillerColor: "rgba(19,113,118,.13)",
        handleSize: "100%",
      },
    ],
    series,
  };
}

if (typeof module !== "undefined" && module.exports)
  module.exports = { aggregate, inflate, stressWindow, option, facts };

function launch(pack, records) {
  const el = (id) => document.getElementById(id);
  const seed = el("seed"),
    arm = el("arm"),
    metric = el("metric"),
    period = el("period");
  const data = pack.markets;
  const chart = echarts.init(el("plot"));
  const choice = (value, name) => '<option value="' + value + '">' + name + "</option>";
  const cache = new Map();
  const tapes = (key) => {
    if (!cache.has(key)) {
      if (cache.size > 3) cache.delete(cache.keys().next().value);
      cache.set(key, inflate(data[key].tape));
    }
    return cache.get(key);
  };
  const seeds = [...new Set(pack.keys.map((k) => data[k].row.seed))];
  const variants = () => pack.keys.filter((k) => String(data[k].row.seed) === seed.value);
  const changeArm = () => {
    const prior = arm.value;
    arm.innerHTML = variants()
      .map((k) => choice(data[k].row.arm, labels[data[k].row.arm] || k))
      .join("");
    if (data[prior + "-" + seed.value]) arm.value = prior;
  };
  seed.innerHTML = seeds.map((v) => choice(v, v)).join("");
  changeArm();
  period.innerHTML = [5, 20, 50, 100, 250, 500].map((v) => choice(v, v + " tick")).join("");
  period.value = "20";
  let stock = 0,
    generation = 0,
    rows = [],
    selection,
    latest;
  const output = (values) => "<tr>" + values.map((x) => "<td>" + x + "</td>").join("") + "</tr>";
  let lastKey;
  function handoff(key) {
    const { examples, complete } = records[key];
    el("handoff").hidden = !examples.length;
    if (!examples.length) {
      lastKey = null;
      el("transfer").innerHTML = "";
      el("locate").onclick = null;
      return;
    }
    const picker = el("example");
    if (lastKey !== key) {
      picker.innerHTML = examples.map((c, i) => choice(i, caseNames[c.tag])).join("");
      lastKey = key;
    }
    el("complete").textContent = "本局完成 " + number(complete) + " 次交接，示例按离场顺序筛选并去重";
    function show() {
      const c = examples[+picker.value],
        { stop, exit, entry } = c;
      const yen = (v) => number(v / 100, 2);
      const loss = c.entry_equity - stop.equity;
      const hard = loss * 10000 >= Math.max(1, c.entry_equity) * c.loss_bps;
      const why = hard
        ? "上任时净值 " +
          yen(c.entry_equity) +
          " 元，累计亏损 " +
          yen(loss) +
          " 元，触及 " +
          pct(c.loss_bps / 10000, 2) +
          " 任期亏损线。"
        : "较第 " +
          number(c.reviewed) +
          " 期考核起点亏损 " +
          yen(c.review_equity - stop.equity) +
          " 元，比考核期初原仓按现价重估少 " +
          yen(c.reference - stop.equity) +
          " 元，达到 " +
          pct(c.active_loss_bps / 10000, 2) +
          " 的相对亏损线。";
      el("trigger").innerHTML =
        "<strong>" +
        c.account +
        " 号账户　·　" +
        groups[c.group] +
        "　·　第 " +
        number(c.generation + 1) +
        " 任</strong>　从第 " +
        number(c.breached) +
        " 期观察到越线。确认停手时，" +
        why;
      el("transfer").innerHTML = [stop, exit, entry]
        .map((e, i) =>
          output([
            ["确认停手", "完成离场", "新人接手"][i],
            number(e.tick),
            yen(e.equity),
            yen(e.cash),
            ...e.shares.map((q) => number(q)),
          ]),
        )
        .join("");
      el("custody").textContent =
        "减仓卖出 " +
        number(exit.sold) +
        " 股，手续费 " +
        yen(exit.fees) +
        " 元。抽取等待 " +
        number(exit.deadline - exit.tick) +
        " tick，再等 " +
        number(entry.tick - exit.deadline) +
        " tick 才到可决策时点，共空缺 " +
        number(entry.tick - exit.tick) +
        " tick，期间现金变化 " +
        yen(entry.cash - exit.cash) +
        " 元，净值变化 " +
        yen(entry.equity - exit.equity) +
        " 元。交接沿用账户实际持仓和资金。";
      el("locate").onclick = () => {
        const from = rows.findIndex((r) => r.end >= c.breached);
        const to = rows.findIndex((r) => r.end >= entry.tick);
        const pad = Math.max(2, Math.round((to - from) / 10));
        chart.dispatchAction({
          type: "dataZoom",
          startValue: Math.max(0, from - pad),
          endValue: Math.min(rows.length - 1, to + pad),
        });
        chart.dispatchAction({
          type: "showTip",
          seriesIndex: 0,
          dataIndex: rows.findIndex((r) => r.end >= stop.tick),
        });
        el("status").scrollIntoView?.({ block: "start" });
      };
    }
    picker.onchange = show;
    show();
  }
  function updateTable(m) {
    el("ledger").innerHTML = m.groups
      .map((g) =>
        output([
          groups[g.group] || g.group,
          number(g.count),
          number(g.exits),
          money(g.marked_gain, 1),
          money(g.cash_gain, 1),
          money(g.pair_income, 1),
          money(g.gross_trading, 1),
          number(g.fees, 1),
          money(g.excess, 1),
          pct(g.positive_excess),
        ]),
      )
      .join("");
    el("controls").innerHTML = variants()
      .map((key) => {
        const r = data[key].row;
        const desk = (name) => data[key].groups.find((g) => g.group === name)?.excess;
        const tag = '<button type="button" data-key="' + r.arm + '">' + (labels[r.arm] || r.arm) + "</button>";
        return output([
          tag,
          number(r.reward_sets, 1),
          number(r.penalty_sets, 1),
          number(r.min_trading),
          number(r.exits),
          number(r.entries),
          pct(r.two_sided, 2),
          pct(r.max_drawdown),
          money(r.earner_excess, 1),
          money(r.public_excess, 1),
          money(desk("maker"), 1),
          money(desk("spread"), 1),
        ]).replace("<tr>", r.arm === arm.value ? '<tr class="current">' : "<tr>");
      })
      .join("");
    for (const btn of el("controls").querySelectorAll("button")) {
      btn.onclick = () => {
        arm.value = btn.dataset.key;
        render();
      };
    }
  }
  const tile = (k, v, hint) =>
    '<div class="tile"><small>' + k + "</small><b>" + v + "</b><small>" + hint + "</small></div>";
  const showError = (e) => {
    el("problem").hidden = false;
    el("problem").textContent = String(e);
  };
  async function render(keep = false) {
    const id = ++generation;
    try {
      const key = arm.value + "-" + seed.value;
      const baseline = "base-" + seed.value,
        m = data[key],
        r = m.row,
        p = +period.value;
      const tape = await tapes(key);
      const details = records[key];
      const contracts = details.pairs;
      const pairNames = contracts.map(
        ([a, b, pay]) => symbol(a) + "+" + symbol(b) + (pay > 0 ? " 奖励" : " 扣款"),
      );
      const pairTitle = (positive) => {
        const list = contracts.filter((v) => v[2] > 0 === positive);
        const [a, b] = list[0] || [];
        const title = positive ? "奖励组合" : "扣款组合";
        return list.length === 1 ? title + " · " + symbol(a) + " ＋ " + symbol(b) : title;
      };
      const other = key !== baseline && data[baseline] ? await tapes(baseline) : null;
      const showingPairs = metric.value === "pairs" && tape.holdings?.length > 0;
      const referenceKey = key === baseline ? "blind-" + seed.value : baseline;
      const reference = showingPairs && data[referenceKey] ? await tapes(referenceKey) : null;
      if (generation !== id) return;
      el("pairChoice").disabled = !tape.holdings?.length;
      if (metric.value === "pairs" && !showingPairs) metric.value = "centers";
      el("sample").disabled = showingPairs;
      if (!keep) selection = null;
      rows = aggregate(tape, p, r.ticks);
      const compare = other ? aggregate(other, p, r.ticks) : null;
      el("caption").textContent =
        number(r.ticks) +
        " tick　/　" +
        number(r.ordinary) +
        " 个普通账户　/　" +
        number(r.earners) +
        " 户有分红资格";
      el("stocks").innerHTML = tape.marks
        .map((value, i) => {
          const pctChange = value / details.opening[i] - 1;
          const roles = new Set(
            contracts.filter(([a, b]) => a === i || b === i).map((r) => (r[2] > 0 ? "奖励" : "扣款")),
          );
          return (
            '<button data-i="' +
            i +
            '" aria-pressed="' +
            (stock === i) +
            '"><strong style="border-bottom:3px solid ' +
            palette[i] +
            '">' +
            symbol(i) +
            "</strong>" +
            "<small>" +
            ([...roles].join(" / ") || "独立") +
            "</small><b>" +
            number(value / 100, 2) +
            '<em class="' +
            sign(pctChange) +
            '">' +
            (pctChange > 0 ? "+" : "") +
            pct(pctChange) +
            "</em></b></button>"
          );
        })
        .join("");
      for (const button of el("stocks").querySelectorAll("button")) {
        button.onclick = () => {
          stock = Number(button.dataset.i);
          render(true);
        };
      }
      el("stats").innerHTML = [
        tile(pairTitle(true), number(r.reward_sets, 1), "户均每期组数"),
        tile(pairTitle(false), number(r.penalty_sets, 1), "户均每期组数"),
        tile(
          "最低在岗",
          number(r.min_trading),
          "首次低点 tick " + rows.find((b) => b.minimum === r.min_trading).at,
        ),
        tile(
          "退出 / 补员",
          number(r.exits) + " / " + number(r.entries),
          "曾离场 " + number(r.ever_left) + " 个账户",
        ),
        tile("五股成交", number(r.trades / 10000, 1) + " 万笔", "有双边报价 " + pct(r.two_sided, 2)),
      ].join("");
      el("exitNote").textContent =
        r.arm === "fixed"
          ? "本组固定人员，关闭退场和补位。"
          : "在岗下限 " +
            number(r.floor) +
            " 人。累计 " +
            number(r.stops) +
            " 次触发退场，其中 " +
            number(r.stops - r.recent_only) +
            " 次任期净值下降，" +
            number(r.recent_only) +
            " 次近期亏损但任期未亏。期末还有 " +
            number(r.end_unwinding) +
            " 人减仓中，" +
            number(r.end_vacant) +
            " 个空缺。新人接管原有资金和持仓。";
      el("note").textContent =
        "上方股价为期末标记价。中心按分红户等权，样本为当期实付率均值。人数按区间末的个人时点统计，含减仓人数用虚线表示。拖动下方滑块可缩放。";
      const referenceName = key === baseline ? "忽略关联估值" : "五股基准";
      if (metric.value === "average")
        el("note").textContent =
          "分红中心取五股等权均值，红、蓝线是同一时点五股中最高和最低的中心。勾选样本可比较五股当期平均支付率。" +
          (r.aggregate_persistent_100 == null
            ? ""
            : "本局相邻两个 100 tick 区间的均值变动同向占比为 " +
              pct(r.aggregate_persistent_100) +
              "，排除变化为零的区间。");
      if (showingPairs)
        el("note").textContent =
          "组合按有分红资格的账户平均，每 50 tick 采一次各户本地仓位，图中沿用已知的最近一次记录。" +
          (reference ? "组合实线为当前实验，虚线为同种子的「" + referenceName + "」。" : "") +
          "下方全局组数按逐期实际结算计算。人数虚线包含减仓中的交易员。";
      updateTable(m);
      handoff(key);
      const focus = (index) => {
        if (index === latest || !rows[index]) return;
        latest = index;
        el("status").innerHTML = facts(rows[index], stock);
      };
      latest = -1;
      focus(rows.length - 1);
      const config = option(rows, stock, {
        mobile: window.innerWidth < 650,
        sample: el("sample").checked,
        pairs: showingPairs,
        pairNames,
        average: metric.value === "average",
        reference: reference ? (other === reference ? compare : aggregate(reference, p, r.ticks)) : null,
        referenceName,
        comparison: compare,
        onFocus: focus,
      });
      if (selection) Object.assign(config.dataZoom[0], selection);
      chart.setOption(config, true);
      el("problem").hidden = true;
    } catch (error) {
      showError(error);
    }
  }
  seed.onchange = () => {
    changeArm();
    render();
  };
  arm.onchange = () => render(true);
  period.onchange = metric.onchange = el("sample").onchange = () => render(true);
  el("reset").onclick = () => chart.dispatchAction({ type: "dataZoom", start: 0, end: 100 });
  el("stress").onclick = () => {
    if (!rows.length) return;
    const [a, b] = stressWindow(rows);
    chart.dispatchAction({ type: "dataZoom", startValue: a, endValue: b });
    const i = rows.reduce((best, r, j) => (r.minimum < rows[best].minimum ? j : best), 0);
    chart.dispatchAction({ type: "showTip", seriesIndex: 0, dataIndex: i });
  };
  chart.on("datazoom", () => {
    const z = chart.getOption().dataZoom[0];
    selection = { start: z.start, end: z.end };
  });
  let narrow = window.innerWidth < 650;
  window.addEventListener("resize", () => {
    chart.resize();
    if (narrow !== window.innerWidth < 650) {
      narrow = !narrow;
      render(true);
    }
  });
  render();
}
if (typeof window !== "undefined" && typeof document !== "undefined") {
  try {
    if (!window.fivePack) throw Error("无法加载五股实验数据，请保留本地数据文件。");
    if (!window.fiveCases) throw Error("无法加载交接案例，请保留本地案例文件。");
    launch(window.fivePack, window.fiveCases);
  } catch (e) {
    const problem = document.getElementById("problem");
    problem.hidden = false;
    problem.textContent = String(e);
  }
}
