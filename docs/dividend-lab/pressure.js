"use strict";

const aggregateBars = typeof module === "undefined" ? turnBars : require("./shared-bars.js").turnBars;

function pressureBars(raw, period, fields) {
  let held = 0,
    cost = 0;
  const n = period / 5;
  return aggregateBars(raw, period).map((r, i) => {
    const row = { ...r };
    const chunk = raw.slice(n * i, n * (i + 1));
    fields.forEach((name, col) => (row[name] = chunk.reduce((a, b) => a + b[16 + col], 0)));
    held += row.qualified - row.unqualified;
    cost += row.qualified_basis_delta;
    if (held < 0 || cost < 0 || !held !== !cost) throw Error("分档成本有误");
    return {
      ...row,
      held,
      basis: held ? cost / held / 100 : null,
      chase: row.chase_filled + row.chase_passive,
      bid: row.samples ? row.bid_depth / row.samples : null,
      ask: row.samples ? row.ask_depth / row.samples : null,
    };
  });
}

function totals(bars, left, right) {
  const section = bars.slice(left, right + 1);
  const fills = section.filter((r) => r.volume);
  const sum = (k) => section.reduce((a, b) => a + b[k], 0);
  return {
    open: fills[0]?.candle[0],
    close: fills.at(-1)?.candle[1],
    low: fills.length ? Math.min(...fills.map((r) => r.candle[2])) : null,
    high: fills.length ? Math.max(...fills.map((r) => r.candle[3])) : null,
    ...Object.fromEntries(
      ["volume", "chase", "chase_passive", "sprint_filled", "release_filled", "sales", "income"].map((k) => [
        k,
        sum(k),
      ]),
    ),
  };
}

function poolBins(raw) {
  const bins = new Map();
  for (const [price, shares, sold, later] of raw) {
    const slot = Math.floor(price / 5) * 5;
    const b = bins.get(slot) || [0, 0, 0];
    b[0] += shares;
    b[1] += sold;
    b[2] += later;
    bins.set(slot, b);
  }
  const start = Math.min(...bins.keys()),
    end = Math.max(...bins.keys());
  return Array.from({ length: (end - start) / 5 + 1 }, (_, i) => {
    const p = start + i * 5;
    return [p, ...(bins.get(p) || [0, 0, 0])];
  });
}

function restoreItem(item, columns) {
  const series = columns.map((arr) => arr[0].map((_, index) => arr.map((col) => col[index])));
  if (item.tick != null) {
    const first = series[0].slice(0, (item.tick + 1) / 5);
    for (let i = 1; i < series.length; i++) series[i] = first.concat(series[i]);
  }
  return series;
}

async function unpackItem(item) {
  const stream = new Blob([Uint8Array.from(atob(item.payload), (c) => c.charCodeAt(0))])
    .stream()
    .pipeThrough(new DecompressionStream("gzip"));
  return restoreItem(item, await new Response(stream).json());
}

function problem(error) {
  const box = document.getElementById("loading");
  box.hidden = false;
  box.textContent = "图表无法载入。请检查离线目录和浏览器对 gzip 的支持。" + String(error);
}

async function runPressure() {
  const $ = (id) => document.getElementById(id),
    pick = $("path"),
    choose = $("studyGroup"),
    overlay = $("overlay"),
    compare = $("compare");
  const { fields, groups } = window.pressurePack;
  delete window.pressurePack;
  $("study").hidden = false;
  $("loading").hidden = true;
  const chart = echarts.init($("chart"), null, { renderer: "canvas" });
  let hist = null,
    period = 20,
    side = 0,
    other = 1,
    mode = "rush",
    group,
    item,
    data,
    request = 0,
    loading = false,
    panels,
    bars,
    reference,
    range,
    small,
    initialized = false;
  const up = "#fb6b6b",
    down = "#34c99e",
    gray = "#98adc4",
    grid = "#293847",
    ink = "#dceafa",
    blue = "#83c9ff",
    gold = "#ffca72",
    purple = "#cb9bfb",
    mint = "#59d4c2";
  const n = (x) => (x == null ? "—" : Math.round(x).toLocaleString("zh-CN"));
  const cash = (x) => (x == null ? "—" : x.toFixed(2));
  const signed = (x) => (x > 0 ? "+" : "") + n(x);
  const color = (x) => (x > 0 ? "pos" : x < 0 ? "neg" : "");
  const fmt = (k, v) => `<div><span>${k}</span><b>${v}</b></div>`;
  const narrow = () => chart.getWidth() < 780;
  const option = (label, i) => new Option(label, String(i));
  const brush = (id, key) =>
    $(id)
      .querySelectorAll("button")
      .forEach((b) => b.setAttribute("aria-pressed", String(b.value === String(key))));

  const flows = {
    rush: [
      ["主动追价", blue, "chase_filled", 1, "buy"],
      ["挂买成交", mint, "chase_passive", 1, "buy"],
      ["快速退出", up, "sprint_filled", -1, "out"],
      ["趋势止盈", gold, "sales", -1, "out"],
    ],
    cost: [
      ["待回本股数", blue, "held", 1, null, true],
      ["解套卖出", gold, "release_filled", 1, "sold"],
      ["趋势止盈", purple, "sales", 1, "sold"],
    ],
    net: [
      ["分红", blue, "income"],
      ["趋势", gold, "trend"],
      ["订单流", mint, "flow_net"],
      ["逆向", purple, "fade"],
    ],
    book: [
      ["买盘前两档", up, "bid", 1, null, true],
      ["卖盘前两档", mint, "ask", 1, null, true],
    ],
    dividend: [["分红组每股中心均值", mint, "center", 1, null, true]],
  };
  const notes = {
    rush: "上方为追价买入，分为直接吃卖单和挂在买盘等成交。下方为两种主动卖出。单位均为股。悬停可查看持仓已到上限的决策比例。",
    cost: "左轴折线为已确认被套且尚未首次回本的股数。右轴柱为实际卖量。主图紫线为待回本股份的加权成本，部分卖出后剩余的已回本股数不再计入该线。",
    net: "每类账户买入股数减卖出股数。订单流组包括追价者的日常买卖。价差交易、做市商及特殊席位未列出，各列之和可以不为零。",
    book: "活跃决策时抽样的前两档委托股数之和，再对样本求平均。空盘口计零。抽样密度随当时的交易活跃程度而变。",
    dividend:
      "分红组当期每股分红中心的平均值，取周期末，单位为千分之一分。仅供事后核对。普通账户观测各自的私人分红。",
  };
  function updateTable() {
    const [left, right] = range;
    $("interval").textContent = `tick ${bars[left].start} – ${bars[right].end}　·　${right - left + 1} 根 K 线`;
    $("stats").innerHTML = panels
      .map((series, i) => {
        const t = totals(series, left, right);
        return `<tr class="${i === side ? "selected" : i === other && overlay.checked ? "reference" : ""}"><td>${group.arms[i]}</td><td>${cash(t.open)} → ${cash(t.close)}</td><td>${cash(t.high)} / ${cash(t.low)}</td>${["volume", "chase", "chase_passive", "sprint_filled", "release_filled", "sales"].map((k) => `<td>${n(t[k])}</td>`).join("")}<td class="${color(t.income)}">${signed(t.income)}</td></tr>`;
      })
      .join("");
  }
  function ticket(i) {
    if (!bars[i]) return;
    const r = bars[i],
      [o, c, l, h] = r.candle || [];
    $("ticket").innerHTML =
      `<b>S${item.stock}　${r.start}–${r.end}</b>` +
      ["开", "高", "低", "收", "均"]
        .map((name, j) => `<span>${name} <b>${cash([o, h, l, c, r.mean][j])}</b></span>`)
        .join("") +
      `<span>量 <b>${n(r.volume)}</b></span>` +
      (overlay.checked
        ? `<span style="color:${gold}">${group.arms[other]}均价 ${cash(reference[i].mean)}</span>`
        : "");
  }
  function tooltip(params) {
    const i = params[0]?.dataIndex,
      r = bars[i];
    if (!r) return "";
    ticket(i);
    const [o, c, l, h] = r.candle || [];
    let html =
      `<div class="tip"><b>${group.arms[side]}　${r.start}–${r.end}</b><hr>` +
      fmt("开 / 收", cash(o) + " / " + cash(c)) +
      fmt("高 / 低", cash(h) + " / " + cash(l)) +
      fmt("成交均价", cash(r.mean)) +
      (overlay.checked ? fmt(group.arms[other] + "均价", cash(reference[i].mean)) : "") +
      fmt("成交量 / 笔数", n(r.volume) + " / " + n(r.trades)) +
      "<hr>";
    const extra = {
      rush: () =>
        fmt("主动追价 / 挂买", n(r.chase_filled) + " / " + n(r.chase_passive)) +
        fmt("快退 / 趋势止盈", n(r.sprint_filled) + " / " + n(r.sales)) +
        fmt(
          "达上限决策",
          r.rush_decisions ? ((100 * r.at_capacity) / r.rush_decisions).toFixed(1) + "%" : "—",
        ) +
        fmt("回撤 / 停滞 / 风控", [r.stop_pullback, r.stop_stale, r.stop_risk].map(n).join(" / ")),
      cost: () =>
        fmt("待回本 / 均价", n(r.held) + " / " + cash(r.basis)) +
        fmt("新增 / 离开", n(r.qualified) + " / " + n(r.unqualified)) +
        fmt("解套卖出", n(r.release_filled)) +
        fmt("其中分红组买入", n(r.release_to_earners)),
      net: () => flows.net.map(([name, , k]) => fmt(name + "净买入", signed(r[k]))).join(""),
      book: () =>
        fmt("买 / 卖深度", cash(r.bid) + " / " + cash(r.ask)) +
        fmt("盘口样本数", n(r.samples)) +
        fmt("主动买 / 卖", n(r.buy_taker) + " / " + n(r.volume - r.buy_taker)),
      dividend: () => fmt("分红中心", cash(r.center)) + fmt("分红组净买入", signed(r.income)),
    };
    return html + extra[mode]() + "</div>";
  }
  function markLines() {
    let points = item.marks[side].slice();
    if (["diffusion", "depth", "high"].includes(group.code)) {
      if (item.paths[side].includes("/diffuse-")) points.push([500, "上调"], [1109, "完成"]);
      else if (item.paths[side].includes("/jump-")) points.push([500, "上调"]);
    }
    return points.map(([t, s], j) => ({
      xAxis: Math.floor(t / period),
      name: s,
      label: {
        show: true,
        formatter: s,
        position: "insideEndTop",
        color: j === 2 ? gold : gray,
        backgroundColor: "#121f2dd9",
        padding: 3,
        fontSize: 11,
      },
    }));
  }
  function jump(a, b) {
    const size = bars.length;
    range = [Math.max(0, Math.floor(a / period)), Math.min(size - 1, Math.floor(b / period))];
    if (range[1] <= range[0]) range = [0, size - 1];
  }
  function bounds() {
    const [a, b] = range;
    return [bars[a].start, bars[b].end];
  }
  function render() {
    bars = panels[side];
    reference = panels[other];
    const show = overlay.checked;
    small = narrow();
    const high = chart.getHeight(),
      left = small ? 49 : 70,
      right = small ? 44 : 62;
    const split = mode === "cost";
    const dates = bars.map((r) => String(r.end));
    const btm = high - 76,
      vTop = Math.round(high * 0.49),
      flowTop = Math.round(high * 0.685);
    let line = (name, color, idx, series, extras = {}) => ({
      name,
      type: "line",
      xAxisIndex: idx,
      yAxisIndex: idx,
      data: series,
      showSymbol: false,
      connectNulls: false,
      symbol: "circle",
      symbolSize: 3,
      lineStyle: { color, width: 1.6 },
      itemStyle: { color },
      ...extras,
    });
    let bar = (name, color, idx, data, extras = {}) => ({
      name,
      type: "bar",
      xAxisIndex: idx,
      yAxisIndex: idx,
      data,
      itemStyle: { color },
      ...extras,
    });
    const volume = bar(
      "成交量",
      gray,
      1,
      bars.map((r) => ({
        value: r.volume,
        itemStyle: {
          color: r.candle ? (r.candle[1] > r.candle[0] ? up : r.candle[1] < r.candle[0] ? down : gray) : gray,
          opacity: 0.75,
        },
      })),
    );
    const series = [
      {
        type: "candlestick",
        name: "成交价",
        data: bars.map((r) => r.candle || ["-", "-", "-", "-"]),
        itemStyle: { color: up, color0: down, borderColor: up, borderColor0: down, borderColorDoji: gray },
        markLine: {
          symbol: "none",
          silent: true,
          lineStyle: { color: "#6885a3", type: "dashed", width: 1 },
          data: markLines(),
        },
      },
      line(
        "成交均价",
        blue,
        0,
        bars.map((r) => r.mean),
      ),
      volume,
    ];
    if (show)
      series.push(
        line(
          group.arms[other] + "均价",
          gold,
          0,
          reference.map((r) => r.mean),
          { lineStyle: { color: gold, width: 1.4, type: "dashed" } },
        ),
      );
    if (split)
      series.push(
        line(
          "待回本成本",
          purple,
          0,
          bars.map((r) => r.basis),
        ),
      );
    const vals = flows[mode];
    for (const [label, c, k, sign = 1, stack, curve] of vals) {
      const data = bars.map((r) => (r[k] == null ? null : r[k] * sign));
      series.push(
        curve ? line(label, c, 2, data) : bar(label, c, 2, data, { stack, yAxisIndex: split ? 3 : 2 }),
      );
    }
    const gridAt = (top, edge) => ({ left, right, top, height: edge - top });
    const legends = (top, data) => ({
      top,
      left: left - 4,
      type: "scroll",
      selectedMode: false,
      itemGap: small ? 8 : 16,
      textStyle: { color: gray, fontSize: small ? 11 : 12 },
      itemHeight: 7,
      itemWidth: 14,
      pageTextStyle: { color: ink },
      data,
    });
    const y = (gridIndex, price = false, position = "left") => ({
      gridIndex,
      type: "value",
      position,
      scale: price || (mode === "dividend" && gridIndex === 2),
      splitNumber: gridIndex ? 3 : 5,
      axisLabel: {
        fontSize: 11,
        hideOverlap: true,
        color: gray,
        formatter: (x) =>
          price ? cash(x) : Math.abs(x) >= 10000 ? (x / 10000).toFixed(1) + "万" : String(+x.toFixed(2)),
      },
      splitLine: { show: position !== "right", lineStyle: { color: grid } },
      axisPointer: { label: { precision: price ? 2 : 0, backgroundColor: "#324a5c" } },
    });
    const zoom = {
      xAxisIndex: [0, 1, 2],
      startValue: range[0],
      endValue: range[1],
      minValueSpan: 2,
      filterMode: "filter",
    };
    chart.setOption(
      {
        animation: false,
        backgroundColor: "transparent",
        textStyle: { fontFamily: "Microsoft YaHei, sans-serif", color: ink },
        axisPointer: {
          link: [{ xAxisIndex: "all" }],
          lineStyle: { color: gray },
          label: { backgroundColor: "#35516c" },
        },
        tooltip: {
          trigger: "axis",
          axisPointer: { type: "cross" },
          confine: true,
          transitionDuration: 0,
          formatter: tooltip,
          backgroundColor: "#0a1729fa",
          borderColor: "#48617a",
          textStyle: { color: ink, fontSize: 12 },
        },
        grid: [gridAt(40, vTop - 35), gridAt(vTop, flowTop - 37), gridAt(flowTop, btm)],
        legend: [
          legends(
            4,
            series.filter((s) => s.yAxisIndex === 0).map((s) => s.name),
          ),
          legends(vTop - 29, ["成交量"]),
          legends(
            flowTop - 30,
            vals.map((s) => s[0]),
          ),
        ],
        xAxis: [0, 1, 2].map((i) => ({
          type: "category",
          gridIndex: i,
          data: dates,
          boundaryGap: true,
          axisLine: { lineStyle: { color: grid } },
          axisLabel: { color: gray, show: i === 2, hideOverlap: true, fontSize: 11 },
          axisTick: { show: false },
          axisPointer: { label: { show: i === 2 } },
        })),
        yAxis: [y(0, true), y(1), y(2), ...(split ? [y(2, false, "right")] : [])],
        dataZoom: [
          { type: "inside", ...zoom, throttle: 40 },
          {
            type: "slider",
            ...zoom,
            bottom: 8,
            height: 24,
            left,
            right,
            brushSelect: false,
            fillerColor: "#6eb8f82b",
            borderColor: "#2a4057",
            textStyle: { color: ink },
            handleStyle: { color: "#70a5c4", borderColor: "#99c4d8" },
            showDataShadow: false,
          },
        ],
        series,
      },
      true,
    );
    brush("period", period);
    brush("mode", mode);
    brush("strategies", side);
    $("hint").textContent = notes[mode];
    $("source").textContent = item.paths[side] + (show ? "　/　" + item.paths[other] : "");
    $("focus").disabled = !item.focus;
    $("pair").hidden = item.tick == null;
    compare.disabled = !show;
    ticket(range[1]);
    updateTable();
  }
  function distribution() {
    const box = $("hist");
    box.hidden = !item.bins;
    if (!item.bins) return;
    hist ??= echarts.init($("distribution"));
    hist.resize();
    const cells = poolBins(item.bins);
    const held = cells.reduce((a, x) => a + x[1], 0),
      sold = cells.reduce((a, x) => a + x[2], 0),
      later = cells.reduce((a, x) => a + x[3], 0);
    $("pool").textContent = `切换前 ${n(held)} 股　回本卖出 ${n(sold)} 股　多等 2% 卖出 ${n(later)} 股`;
    function trace(name, type, index, color, axis) {
      return {
        type,
        name,
        yAxisIndex: axis,
        data: cells.map((x) => x[index]),
        itemStyle: { color },
        lineStyle: { width: 2 },
        symbolSize: 5,
      };
    }
    const traces = [
      trace("原有被套股数", "bar", 1, "#32608b", 0),
      trace("回本卖", "line", 2, gold, 1),
      trace("多等 2%", "line", 3, mint, 1),
    ];
    hist.setOption(
      {
        animation: false,
        backgroundColor: "transparent",
        textStyle: { color: ink },
        tooltip: {
          trigger: "axis",
          confine: true,
          backgroundColor: "#102034",
          borderColor: "#47607c",
          textStyle: { color: ink },
          formatter: (p) => {
            const r = cells[p[0].dataIndex];
            return (
              `<div class="tip">${cash(r[0] / 100)} – ${cash((r[0] + 4) / 100)} 元<hr>` +
              traces.map((t, i) => fmt(t.name, n(r[i + 1]))).join("") +
              "</div>"
            );
          },
        },
        grid: { left: 53, right: 53, top: 56, bottom: 26 },
        legend: { top: 1, textStyle: { color: gray }, selectedMode: false },
        xAxis: {
          type: "category",
          data: cells.map((c) => cash(c[0] / 100)),
          axisLabel: { color: gray, hideOverlap: true },
        },
        yAxis: ["持有", "卖出"].map((name, i) => ({
          name,
          type: "value",
          min: 0,
          minInterval: 1,
          splitNumber: 3,
          nameTextStyle: { color: gray },
          axisLabel: { color: gray },
          splitLine: { show: i === 0, lineStyle: { color: grid } },
        })),
        series: traces,
      },
      true,
    );
  }
  function switchArms() {
    compare.replaceChildren();
    group.arms.forEach((label, i) => {
      if (i !== side) compare.add(option(label, i));
    });
    if (other === side) other = side === 0 ? 1 : 0;
    compare.value = String(other);
  }
  function aggregate() {
    panels = data.map((rows) => pressureBars(rows, period, fields));
    bars = panels[side];
  }
  function selectItem() {
    loadItem().catch(problem);
  }
  async function loadItem() {
    item = group.items[pick.selectedIndex];
    const token = ++request;
    loading = true;
    $("study").inert = true;
    try {
      const next = await unpackItem(item);
      if (token !== request) return;
      data = next;
      $("loading").hidden = true;
    } finally {
      if (token === request) {
        loading = false;
        $("study").inert = false;
      }
    }
    $("index").textContent = `${pick.selectedIndex + 1} / ${group.items.length}`;
    $("prev").disabled = pick.selectedIndex === 0;
    $("next").disabled = pick.selectedIndex === group.items.length - 1;
    aggregate();
    if (item.focus) jump(...item.focus);
    else jump(0, Infinity);
    switchArms();
    render();
    distribution();
    if (initialized || location.hash) history.replaceState(null, "", "#" + item.slug);
    initialized = true;
  }
  function selectGroup(index = 0) {
    group = groups[choose.selectedIndex];
    mode = group.mode;
    side = 0;
    other = 1;
    $("note").textContent = group.note;
    pick.replaceChildren(...group.items.map((x, i) => option(`S${x.stock}　${x.seed}　${x.kind}`, i)));
    pick.selectedIndex = index;
    $("strategies").replaceChildren(
      ...group.arms.map((name, i) => {
        const b = document.createElement("button");
        b.textContent = name;
        b.value = String(i);
        b.onclick = () => {
          if (i === other) other = side;
          side = i;
          switchArms();
          render();
        };
        return b;
      }),
    );
    selectItem();
  }
  function openHash() {
    let slug = location.hash.slice(1);
    for (const [i, g] of groups.entries()) {
      const ix = g.items.findIndex((x) => x.slug === slug);
      if (ix >= 0) {
        choose.selectedIndex = i;
        selectGroup(ix);
        return;
      }
    }
    choose.selectedIndex = 0;
    selectGroup();
  }
  $("prev").onclick = () => {
    pick.selectedIndex--;
    selectItem();
  };
  $("next").onclick = () => {
    pick.selectedIndex++;
    selectItem();
  };
  $("focus").onclick = () => {
    jump(...item.focus);
    render();
  };
  $("reset").onclick = () => {
    jump(0, Infinity);
    render();
  };
  $("pair").onclick = () => {
    if (item.tick == null) return;
    if (period === 50) {
      period = 20;
      aggregate();
    }
    jump(item.tick + 1, item.tick + 200);
    render();
  };
  compare.onchange = () => {
    other = Number(compare.value);
    render();
  };
  overlay.onchange = render;
  choose.onchange = () => selectGroup();
  pick.onchange = selectItem;
  $("period")
    .querySelectorAll("button")
    .forEach(
      (btn) =>
        (btn.onclick = () => {
          const area = bounds();
          period = Number(btn.value);
          aggregate();
          jump(...area);
          render();
        }),
    );
  $("mode")
    .querySelectorAll("button")
    .forEach(
      (btn) =>
        (btn.onclick = () => {
          mode = btn.value;
          render();
        }),
    );
  chart.on("datazoom", () => {
    if (loading || !bars) return;
    const z = chart.getOption().dataZoom[0];
    const last = bars.length - 1;
    range = [Math.round((last * z.start) / 100), Math.round((last * z.end) / 100)];
    ticket(range[1]);
    updateTable();
  });
  chart.on("globalout", () => {
    if (!loading && range) ticket(range[1]);
  });
  window.addEventListener("resize", () => {
    chart.resize();
    if (loading || !bars) return;
    if (item?.bins) hist.resize();
    if (small !== narrow()) render();
  });
  window.addEventListener("hashchange", openHash);
  choose.replaceChildren(...groups.map((g, i) => option(g.name, i)));
  openHash();
}

if (typeof module !== "undefined") module.exports = { pressureBars, totals, poolBins, restoreItem };
else runPressure().catch(problem);
