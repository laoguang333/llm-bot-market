"use strict";

// Prices and turnover remain in cents until a display value is requested.
function turnBars(raw, period) {
  const count = period / 5;
  if (![5, 20, 50].includes(period) || raw.length % count) throw Error("K 线周期错误");
  const rows = [];
  for (let k = 0; k < raw.length; k += count) {
    const group = raw.slice(k, k + count);
    const fills = group.filter((b) => b[4]);
    const sum = (i) => group.reduce((x, r) => x + r[i], 0);
    const volume = sum(4),
      cents = sum(5);
    rows.push({
      start: k * 5,
      end: (k + count) * 5 - 1,
      candle: fills.length
        ? [
            fills[0][0],
            fills.at(-1)[1],
            Math.min(...fills.map((a) => a[2])),
            Math.max(...fills.map((a) => a[3])),
          ].map((p) => p / 100)
        : null,
      volume,
      cents,
      trades: sum(6),
      center: group.at(-1)[7],
      mean: volume ? cents / volume / 100 : null,
      income: sum(8),
      trend: sum(9),
      fade: sum(10),
      maker: sum(11),
      sales: sum(12),
      direct: sum(13),
      toIncome: sum(14),
      toTrend: sum(15),
    });
  }
  return rows;
}

function turnTotals(rows) {
  const out = {
    open: null,
    close: null,
    volume: 0,
    income: 0,
    trend: 0,
    fade: 0,
    maker: 0,
    sales: 0,
    direct: 0,
  };
  for (const r of rows) {
    if (r.candle) {
      out.open ??= r.candle[0];
      out.close = r.candle[1];
    }
    for (const key of ["volume", "income", "trend", "fade", "maker", "sales", "direct"]) out[key] += r[key];
  }
  return out;
}

async function runTurns() {
  const byId = (id) => document.getElementById(id);
  const decompressed = new Blob([Uint8Array.from(atob(window.turnPack), (c) => c.charCodeAt(0))])
    .stream()
    .pipeThrough(new DecompressionStream("gzip"));
  const { groups, data } = await new Response(decompressed).json();
  const groupSelect = byId("studyGroup"),
    stockSelect = byId("stock"),
    periodSelect = byId("period");
  const buttons = [byId("left"), byId("right")],
    overlay = byId("overlay");
  const fmt = new Intl.NumberFormat("zh-CN"),
    n = (x) => fmt.format(x);
  const cash = (x) => (x == null ? "—" : x.toFixed(2));
  const signed = (v) => (v > 0 ? "+" : "") + n(v);
  const up = "#c04448",
    down = "#188674",
    flat = "#8696a4",
    ink = "#25445a",
    muted = "#617688";
  const trend = "#bc620b",
    income = "#235fa7",
    fade = "#805298",
    maker = "#147965";
  const otherColor = "#67638e",
    pay = "#448093";
  const category = [0, 1, 2, 3, 4];
  let side = 0,
    pair,
    item,
    full,
    period,
    comparison,
    layout;
  let lo = 0,
    hi = 0;
  byId("loading").hidden = true;
  byId("study").hidden = false;
  const chart = echarts.init(byId("chart"));
  const small = () => chart.getWidth() < 660;
  const setOptions = (sel, items) => sel.replaceChildren(...items.map((s, i) => new Option(s, i)));

  function totals() {
    const [a, b] = [Math.floor(lo / period), Math.floor(hi / period)];
    const range = pair[side].slice(a, b + 1);
    byId("range").textContent =
      `可见区间　${range[0].start} – ${range.at(-1).end} tick　·　${range.length} 根 K 线　·　股数`;
    byId("ledger").innerHTML = pair
      .map((set, i) => {
        const t = turnTotals(set.slice(a, b + 1));
        const cells = [
          buttons[i].textContent,
          cash(t.open) + " → " + cash(t.close),
          n(t.volume),
          signed(t.trend),
          signed(t.income),
          signed(t.fade),
          signed(t.maker),
          n(t.sales),
          n(t.direct),
        ];
        return `<tr class="${side === i ? "active" : ""}">${cells.map((x) => `<td>${x}</td>`).join("")}</tr>`;
      })
      .join("");
  }

  function ticket(index) {
    const r = pair[side][index];
    if (!r) return;
    const prices = r.candle ? ["开", "收", "低", "高"].map((s, i) => s + " " + cash(r.candle[i])) : ["无成交"];
    byId("ticket").innerHTML = [
      `<strong>${r.start} – ${r.end} tick</strong>`,
      ...prices,
      "均 " + cash(r.mean),
      `量 ${n(r.volume)} 股`,
      `${n(r.trades)} 笔`,
      `分红中心 ${r.center.toFixed(2)}`,
    ]
      .map((x) => `<span>${x}</span>`)
      .join("");
  }

  function tip(params) {
    const index = params[0]?.dataIndex,
      r = pair[side][index];
    if (!r) return "";
    ticket(index);
    const other = pair[1 - side][index];
    const cell = (label, val, color = ink) =>
      `<div style="display:flex;gap:18px;justify-content:space-between;color:${color}"><span>${label}</span><b>${val}</b></div>`;
    return [
      cell(`${r.start} – ${r.end} tick`, buttons[side].textContent),
      cell("开 / 收", cash(r.candle?.[0]) + " / " + cash(r.candle?.[1])),
      cell("低 / 高", cash(r.candle?.[2]) + " / " + cash(r.candle?.[3])),
      cell("均价 / 对侧均价", cash(r.mean) + " / " + cash(other.mean), otherColor),
      cell("成交量", n(r.volume)),
      cell("趋势净买", signed(r.trend), trend),
      cell("分红净买", signed(r.income), income),
      cell("逆向净买", signed(r.fade), fade),
      cell("做市净买", signed(r.maker), maker),
      cell("趋势卖给分红", n(r.toIncome)),
      cell("分红卖给趋势", n(r.toTrend)),
      cell("止盈 / 其中分红接下", n(r.sales) + " / " + n(r.direct)),
      cell("每股分红中心", r.center.toFixed(3), pay),
    ].join("");
  }

  function quickRanges() {
    const events = byId("events"),
      lines = item.lines[side];
    events.replaceChildren();
    if (!lines.length) return;
    const caption = document.createElement("span");
    caption.textContent = lines.map(([t, label]) => label + " " + t).join("  /  ");
    events.append(caption);
    const add = (label, start, end) => {
      if (start < 0 || end >= full || start > end) return;
      const btn = document.createElement("button");
      const align = start % period || (end + 1) % period;
      btn.textContent = label + (align ? "（20 tick）" : "");
      btn.title = start + " – " + end + " tick";
      btn.onclick = () => {
        lo = start;
        hi = end;
        if (align) periodSelect.value = "20";
        choose(false);
      };
      events.append(btn);
    };
    const a = lines[0][0];
    const confirmed = lines.at(-1)[1] === "反弹确认";
    if (confirmed || lines.at(-1)[1] === "窗内低点") {
      const z = lines.at(confirmed ? -2 : -1)[0];
      const peak = lines.at(confirmed ? -3 : -2)[0];
      add("冲顶前 100 tick", peak - 99, peak);
      add("整个下跌段", peak + 1, z);
      add("低点前至多 100 tick", Math.max(peak + 1, z - 99), z);
      if (confirmed) add("反弹至确认", z + 1, lines.at(-1)[0]);
      add("低点后 100 tick", z + 1, z + 100);
    } else if (["急涨确认", "首次急涨"].includes(lines[0][1])) {
      add("确认前 100 tick", a - 99, a);
      add("确认后 200 tick", a + 1, a + 200);
      add("确认后 400 tick", a + 1, a + 400);
    } else {
      add("上调前 100 tick", a - 100, a - 1);
      add("首批后 60 tick", a, a + 59);
      add("扩散阶段", a + 60, a + 299);
      add("扩散后 400 tick", a + 300, a + 699);
    }
  }

  function render() {
    const rows = pair[side],
      other = pair[1 - side],
      mobile = small();
    layout = mobile;
    const chosen = buttons[side].textContent,
      against = buttons[1 - side].textContent;
    buttons.forEach((b, i) => b.setAttribute("aria-pressed", String(i === side)));
    byId("compare").textContent = "叠加「" + against + "」均价";
    byId("source").textContent = item.ids[side] + "   ↔   " + item.ids[1 - side];
    byId("focus").disabled = !item.lines[side].length;
    quickRanges();
    const xValues = rows.map((x) => String(x.end));
    const ticks = item.lines[side].map(([t, label]) => ({
      xAxis: xValues[Math.floor(t / period)],
      name: label,
      label: { show: false },
    }));
    const first = Math.floor(lo / period),
      last = Math.floor(hi / period);
    lo = rows[first].start;
    hi = rows[last].end;
    const z = {
      xAxisIndex: category,
      startValue: first,
      endValue: last,
      filterMode: "filter",
      minValueSpan: 0,
    };
    const grid = [
      [5, 32],
      [41.5, 8.5],
      [56, 12],
      [73.5, 7.5],
      [86, 6],
    ].map(([top, h]) => ({
      left: mobile ? 48 : 75,
      right: mobile ? 10 : 25,
      top: top + "%",
      height: h + "%",
    }));
    const label = { color: muted, fontSize: 11 };
    const titles = ["实际成交（元）", "成交量（股）", "净买入（股）", "止盈卖出（股）", "每股分红中心"];
    const names = [
      ["趋势", trend],
      ["分红", income],
      ["逆向", fade],
      ["做市", maker],
    ];
    const bar = (name, key, color, axis, extra = {}) => ({
      name,
      type: "bar",
      xAxisIndex: axis,
      yAxisIndex: axis,
      itemStyle: { color },
      barMaxWidth: 22,
      data: rows.map((r) => (typeof key === "function" ? key(r) : r[key])),
      ...extra,
    });
    const legend = (top, data) => ({
      top: top + "%",
      right: mobile ? 2 : 24,
      data,
      selectedMode: false,
      itemGap: mobile ? 6 : 18,
      itemWidth: mobile ? 8 : 14,
      itemHeight: 9,
      textStyle: { color: ink, fontSize: mobile ? 10 : 12 },
      padding: 1,
    });
    const series = [
      {
        name: chosen,
        type: "candlestick",
        barMaxWidth: 32,
        data: rows.map((r) => r.candle || ["-", "-", "-", "-"]),
        itemStyle: { color: up, borderColor: up, color0: down, borderColor0: down, borderColorDoji: flat },
        markLine: {
          silent: true,
          symbol: "none",
          lineStyle: { type: "dashed", color: "#8ba0b2" },
          data: ticks,
        },
      },
    ];
    if (overlay.checked)
      series.push({
        name: "对侧均价",
        type: "line",
        symbol: "none",
        clip: true,
        data: other.map((r) => r.mean),
        lineStyle: { color: otherColor, type: "dashed", width: 1.6 },
      });
    series.push(
      bar("成交量", "volume", flat, 1, {
        itemStyle: {
          color: ({ dataIndex: i }) => {
            const c = rows[i].candle;
            return !c || c[0] === c[1] ? flat : c[1] > c[0] ? up : down;
          },
        },
      }),
    );
    for (const [i, key] of ["trend", "income", "fade", "maker"].entries()) {
      const [name, color] = names[i];
      series.push(bar(name, key, color, 2, { barGap: "6%", barCategoryGap: "16%" }));
    }
    series.push(
      bar("分红接下", "direct", income, 3, { stack: "tp" }),
      bar("其他人接下", (r) => r.sales - r.direct, "#a5bbc8", 3, { stack: "tp" }),
      {
        name: "每股分红中心",
        type: "line",
        xAxisIndex: 4,
        yAxisIndex: 4,
        symbol: "none",
        data: rows.map((r) => r.center),
        lineStyle: { color: pay, width: 2 },
      },
    );
    chart.setOption(
      {
        animation: false,
        grid,
        series,
        textStyle: { fontFamily: 'system-ui,"Microsoft YaHei",sans-serif' },
        title: titles.map((text, i) => ({
          text,
          top: [0, 37.6, 51.5, 69.3, 82.1][i] + "%",
          left: mobile ? 0 : 12,
          padding: 1,
          textStyle: { color: ink, fontWeight: 600, fontSize: mobile ? 11 : 13 },
        })),
        axisPointer: { link: [{ xAxisIndex: "all" }], label: { show: false } },
        tooltip: {
          trigger: "axis",
          confine: true,
          formatter: tip,
          transitionDuration: 0,
          padding: 10,
          textStyle: { fontSize: 12 },
          axisPointer: { type: "line", lineStyle: { type: "dashed", color: "#69808d" } },
        },
        legend: [
          legend(
            51.5,
            names.map((x) => x[0]),
          ),
          legend(69.3, ["分红接下", "其他人接下"]),
        ],
        xAxis: category.map((i) => ({
          type: "category",
          gridIndex: i,
          data: xValues,
          boundaryGap: true,
          axisTick: { show: false },
          axisLine: { onZero: false, lineStyle: { color: "#d7e1e7" } },
          axisLabel: { ...label, show: i === 4, hideOverlap: true },
          splitLine: { show: false },
        })),
        yAxis: category.map((i) => ({
          type: "value",
          gridIndex: i,
          scale: i === 0 || i === 4,
          splitNumber: [5, 2, 3, 2, 2][i],
          axisLabel: {
            ...label,
            hideOverlap: true,
            formatter: (x) =>
              i === 0 ? x.toFixed(2) : Math.abs(x) >= 10000 ? x / 10000 + "万" : String(+x.toFixed(2)),
          },
          splitLine: { lineStyle: { color: "#e4ebef" } },
        })),
        dataZoom: [
          { ...z, type: "inside", zoomOnMouseWheel: true, moveOnMouseMove: true },
          {
            ...z,
            type: "slider",
            bottom: 1,
            left: grid[0].left,
            right: grid[0].right,
            height: 20,
            brushSelect: false,
            showDetail: false,
          },
        ],
      },
      true,
    );
    ticket(last);
    totals();
  }

  function choose(reset) {
    if (reset) {
      side = 0;
      lo = 0;
    }
    comparison = groups[+groupSelect.value];
    item = comparison.items[+stockSelect.value];
    full = data[item.ids[0]].length * 5;
    if (reset) hi = full - 1;
    period = +periodSelect.value;
    pair = item.ids.map((k) => turnBars(data[k], period));
    byId("prev").disabled = stockSelect.selectedIndex === 0;
    byId("next").disabled = stockSelect.selectedIndex + 1 === comparison.items.length;
    render();
  }
  function changeGroup() {
    const g = groups[+groupSelect.value];
    setOptions(
      stockSelect,
      g.items.map((x) => x.label),
    );
    byId("note").textContent = g.note;
    buttons[0].textContent = g.left;
    buttons[1].textContent = g.right;
    choose(true);
  }
  chart.on("datazoom", () => {
    const opt = chart.getOption().dataZoom[0],
      last = pair[side].length - 1;
    const a = Math.round((last * opt.start) / 100),
      b = Math.round((last * opt.end) / 100);
    lo = pair[side][a].start;
    hi = pair[side][b].end;
    totals();
  });
  setOptions(
    groupSelect,
    groups.map((g) => g.title),
  );
  buttons.forEach(
    (b, i) =>
      (b.onclick = () => {
        side = i;
        render();
      }),
  );
  byId("prev").onclick = () => {
    stockSelect.selectedIndex--;
    choose(true);
  };
  byId("next").onclick = () => {
    stockSelect.selectedIndex++;
    choose(true);
  };
  groupSelect.onchange = changeGroup;
  stockSelect.onchange = () => choose(true);
  periodSelect.onchange = () => choose(false);
  overlay.onchange = render;
  byId("reset").onclick = () => {
    lo = 0;
    hi = full - 1;
    render();
  };
  byId("focus").onclick = () => {
    const t = item.lines[side][0][0];
    lo = Math.max(t - 199, 0);
    hi = Math.min(Math.max(t + 500, item.lines[side].at(-1)[0] + 60), full - 1);
    render();
  };
  changeGroup();
  window.addEventListener("resize", () => {
    chart.resize();
    if (layout !== small()) render();
  });
}

if (typeof module !== "undefined") module.exports = { turnBars, turnTotals };
else
  runTurns().catch((error) => {
    const errorBox = document.getElementById("loading");
    errorBox.hidden = false;
    errorBox.textContent =
      "未能打开离线图表，请使用支持 gzip 解压的新版浏览器，检查本地文件是否齐全。" + String(error);
  });
