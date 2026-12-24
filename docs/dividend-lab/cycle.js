"use strict";
const Cycle = (() => {
  const colors = {
    red: "#bd493c",
    green: "#12836c",
    navy: "#193c4c",
    blue: "#335bc2",
    teal: "#0b7776",
    violet: "#8653a0",
    steel: "#7792a0",
    amber: "#b97723",
    line: "#e5ebee",
  };
  const palette = [colors.teal, colors.blue, colors.violet, colors.amber, "#657e88"];
  const roles = ["carry", "rotation", "discount", "shield", "trend", "fade", "spread", "flow", "maker"];
  const roleNames = {
    carry: "收息",
    rotation: "轮动",
    discount: "折价",
    shield: "防守",
    trend: "趋势",
    fade: "逆势",
    spread: "单边价差",
    flow: "订单流",
    maker: "双边做市",
    chart: "技术席",
    oracle: "全知席",
    vacancy: "空缺持仓",
    ordinary: "全部普通户",
    public: "纯交易户",
    private: "分红户",
  };
  const labels = {
    baseline: "原机制",
    early: "提前进入平台期",
    earlyclosed: "提前进入平台期 · 全提与全返",
    cycle: "原机制与细账",
    lottery: "随机补位",
    merit: "择优补位",
    funded: "新人带入 3,000 元",
    harvest: "提取 50% 分红",
    rebate: "返还 50% 手续费",
    recycle: "带资与提取",
    combined: "择优、带资与提取",
    adaptive: "两类报价都调整",
    maker: "做市调价 · 8 tick",
    horizon: "做市调价 · 32 tick",
    reserve: "做市调价 · 库存资金",
    paced: "薄盘分批卖出",
    pacelearn: "调价与分批卖出",
    payout: "全额提取",
    closed: "全额提取与全额返费",
  };
  const filters = {
    replay: "原始逐笔",
    keep: "暂缓撤买单",
    skip: "照常撤买 · 暂停同次新委托",
    risk: "防御状态暂停卖出",
    trend: "趋势户暂停卖出",
    shield: "防守户暂停卖出",
    rebound: "触发后收息与折价暂停买入",
    join: "卖方不压价",
    exit: "离场卖单不打买一",
    post: "普通卖单不打买一",
    keepjoin: "缓撤买单与卖方不压价",
    postkeep: "缓撤买单与卖方不打买一",
    postjoin: "卖方不压价且不打买一",
    combined: "三项同时限制",
    "private-sells": "轮动与防守暂停卖出",
    "public-sells": "趋势与订单流暂停卖出",
    "risk-sells": "防御状态暂停卖出",
    "fade-rebound": "反弹时逆势户暂停买入",
    "private-rebound": "反弹时收息与折价暂停买入",
    "quotes-rebound": "反弹时报价户暂停买入",
    "risk-join": "防御状态不压卖价",
    "risk-post": "防御状态不打买一",
    "risk-both": "防御状态不压卖价且不打买一",
    "early-keep": "急跌前缓撤买单",
    "early-makers": "急跌前做市户缓撤买单",
    "only-shield": "仅防守户暂停卖出",
    "only-rotation": "仅轮动户暂停卖出",
    "only-trend": "仅趋势户暂停卖出",
    "only-flow": "仅订单流户暂停卖出",
    "only-carry": "反弹时仅收息户暂停买入",
    "only-discount": "反弹时仅折价户暂停买入",
    "early-risk": "急跌前防御状态暂停卖出",
  };
  const stageNames = {
    before: "急跌前 60 至 31 tick",
    erosion: "紧前 30 tick",
    fall: "急跌",
    recovery: "触发后 50 tick",
    after: "随后 150 tick",
  };
  const knownNames = { ...stageNames, before: "高点前", erosion: "买盘转薄" };
  const stageLabel = (b, name) => (b.key === "original" ? knownNames : stageNames)[name];
  const num = (v, p = 0) =>
    v == null || !Number.isFinite(v)
      ? "—"
      : v.toLocaleString("zh-CN", { minimumFractionDigits: p, maximumFractionDigits: p });
  const price = (v) => (v ? num(v / 100, 2) : "—");
  const yuan = (v) => (v == null ? "—" : "¥" + num(v, 2));
  const pct = (v, p = 1) => (v == null ? "—" : num(v, p) + "%");
  const signed = (v, p = 0) => (v == null ? "—" : (v > 0 ? "+" : "") + num(v, p));
  const fmt = (v, k) =>
    k === "price"
      ? price(v)
      : k === "yuan"
        ? yuan(v)
        : k === "pct"
          ? pct(v)
          : k === "ratio"
            ? v == null
              ? "—"
              : num(v, 2) + " 倍"
            : k === "signed"
              ? signed(v, 2)
              : k === "float"
                ? num(v, 2)
                : k === "text"
                  ? v
                  : num(v);
  const unique = (xs) => [...new Set(xs)];
  const urlArm = (a) => a.ticks + "-" + a.seed + "-" + a.policy + "-" + a.multiple;
  const $ = (id) => document.getElementById(id);

  async function inflate(payload) {
    if (!globalThis.DecompressionStream) throw Error("需要支持本地 gzip 解压的现代浏览器。");
    const data = Uint8Array.from(atob(payload), (c) => c.charCodeAt(0));
    const stream = new Blob([data]).stream().pipeThrough(new DecompressionStream("gzip"));
    const payloadData = await new Response(stream).json();
    if (Array.isArray(payloadData)) return payloadData;
    const { columns, scales } = payloadData;
    const result = Array.from({ length: columns[0].length }, () => Array(scales.length));
    columns.forEach((xs, k) => {
      let total = 0;
      for (let i = 0; i < xs.length; i++) {
        total += xs[i];
        result[i][k] = total / scales[k];
      }
    });
    return result;
  }

  // Each price bar contains only real trades. The last hidden center is a
  // point-in-time value, while the realized sample is time-weighted.
  function aggregate(rows, base, width) {
    if (!(width >= base && width % base === 0)) throw Error("K 线周期与原始行情不匹配。");
    if (width === base) return rows;
    const out = [],
      n = width / base;
    for (let i = 0; i < rows.length; i += n) {
      const last = rows[Math.min(i + n, rows.length) - 1];
      const v = [last[0], 0, 0, 0, 0, 0, 0, last[7], 0, last[9], 0, 0, 0, 0, 0, 0];
      let weight = 0;
      for (let j = i; j < Math.min(i + n, rows.length); j++) {
        const x = rows[j],
          dt = x[0] - (j ? rows[j - 1][0] : -1);
        if (x[10]) {
          if (!v[1]) v[1] = x[1];
          v[2] = x[2];
          v[3] = v[3] ? Math.min(v[3], x[3]) : x[3];
          v[4] = Math.max(v[4], x[4]);
        }
        for (const k of [5, 6, 10, 12, 13, 14, 15]) v[k] += x[k];
        if (x[11]) v[11] = x[11];
        v[8] += dt * x[8];
        weight += dt;
      }
      v[8] /= weight;
      out.push(v);
    }
    return out;
  }

  function selectPair(markets, ticks, seed, policy, multiple) {
    const same = markets.filter((a) => a.ticks === ticks && a.seed === seed && a.policy === policy);
    const main = same.find((a) => a.multiple === multiple);
    const other = same.find((a) => a.multiple !== multiple);
    if (!main || !other) throw Error("该种子没有两条配对行情。");
    return [main, other];
  }
  function range(key, page, market) {
    if (page === "shock") {
      return key === "collapse"
        ? [market.tick - 64, market.tick + 66]
        : [market.stages[0].start, market.tick + 200];
    }
    const n = market.ticks,
      g = market.growth_ticks || n;
    if (key === "start") return [Math.floor(g * 0.06), Math.floor(g * 0.18)];
    if (key === "tail") return [Math.floor(g * 0.95), n - 1];
    if (key === "draw") {
      const s = market.stock,
        margin = Math.max(200, Math.round(n * 0.012));
      return [Math.max(0, s.peak_at - margin), Math.min(n - 1, s.trough_at + margin)];
    }
    return [0, n - 1];
  }
  function intervalIndices(rows, from, to) {
    const locate = (t) => {
      let lo = 0,
        hi = rows.length - 1;
      while (lo < hi) {
        const m = (lo + hi) >> 1;
        if (rows[m][0] < t) lo = m + 1;
        else hi = m;
      }
      return lo;
    };
    return [locate(from), locate(to)];
  }
  function shift(x, before) {
    if (!x || !before) return "—";
    return signed((x - before) / 100, 2) + " (" + signed(100 * (x / before - 1), 2) + "%)";
  }
  function baseOption(v, narrow, title, fn) {
    const labels = v.rows.map((row) => String(row[0]));
    const [i, j] = intervalIndices(v.rows, ...v.zoom);
    const grid = [
      ["4%", "39%"],
      ["49%", "16%"],
      ["71%", "16%"],
    ].map(([top, height]) => ({ top, height, left: narrow ? 49 : 70, right: narrow ? 18 : 33 }));
    const xAxis = grid.map((g, k) => ({
      type: "category",
      data: labels,
      gridIndex: k,
      boundaryGap: true,
      axisTick: { show: false },
      axisLine: { lineStyle: { color: "#dce5e8" } },
      axisPointer: { label: { show: k === 2 } },
      axisLabel: {
        show: k === 2,
        color: "#526875",
        hideOverlap: true,
        fontSize: 11,
        formatter: (s) => num(+s),
      },
      splitLine: { show: false },
    }));
    const yAxis = grid.map((g, k) => ({
      type: "value",
      name: "",
      gridIndex: k,
      scale: true,
      splitNumber: k === 0 ? 5 : 2,
      axisLabel: {
        fontSize: 11,
        color: "#526875",
        hideOverlap: true,
        formatter: (x) => {
          if (v.page === "funds" && k > 0) return (+x.toFixed(2)).toLocaleString("zh-CN");
          if (Math.abs(x) >= 1e8) return num(x / 1e8, 1) + "亿";
          if (Math.abs(x) >= 1e4) return num(x / 1e4, 1) + "万";
          return String(+x.toFixed(3));
        },
      },
      splitLine: { lineStyle: { color: colors.line } },
      axisPointer: { label: { precision: 2 } },
    }));
    return {
      animation: false,
      grid,
      xAxis,
      yAxis,
      axisPointer: { link: [{ xAxisIndex: [0, 1, 2] }] },
      textStyle: { fontFamily: "Segoe UI, Microsoft YaHei UI, sans-serif" },
      graphic: title.map((text, k) => ({
        type: "text",
        left: narrow ? 4 : 10,
        top: ["0%", "45%", "67%"][k],
        silent: true,
        style: { text, fill: colors.steel, font: "12px Microsoft YaHei" },
      })),
      tooltip: { trigger: "axis", showContent: false, axisPointer: { type: "cross" }, confine: true },
      dataZoom: [
        {
          type: "inside",
          xAxisIndex: [0, 1, 2],
          filterMode: "filter",
          minValueSpan: Math.min(5, labels.length - 1),
          startValue: i,
          endValue: j,
          zoomOnMouseWheel: true,
          moveOnMouseMove: true,
        },
        {
          type: "slider",
          xAxisIndex: [0, 1, 2],
          filterMode: "filter",
          startValue: i,
          endValue: j,
          left: grid[0].left,
          right: grid[0].right,
          height: 23,
          bottom: 5,
          borderColor: "#dce4e8",
          showDetail: false,
          showDataShadow: true,
          fillerColor: "rgba(31,115,120,.15)",
          brushSelect: false,
        },
      ],
      series: fn(),
    };
  }
  function line(name, axis, data, color, extra = {}) {
    return {
      name,
      type: "line",
      xAxisIndex: axis,
      yAxisIndex: axis,
      showSymbol: false,
      symbol: "none",
      connectNulls: false,
      data,
      itemStyle: { color },
      lineStyle: { width: 1.65, color },
      emphasis: { disabled: true },
      ...extra,
    };
  }
  function hist(name, axis, data, color) {
    return {
      name,
      type: "bar",
      xAxisIndex: axis,
      yAxisIndex: axis,
      data,
      barMaxWidth: 22,
      itemStyle: { color },
      emphasis: { disabled: true },
    };
  }
  function band(rows, from, to, name, shadow) {
    const [l, r] = intervalIndices(rows, from, to);
    return {
      silent: true,
      label: { show: false },
      itemStyle: { color: shadow },
      data: [[{ name, xAxis: String(rows[l][0]) }, { xAxis: String(rows[r][0]) }]],
    };
  }
  const relativeClose = (r) => (r[2] && r[11] ? r[2] / r[11] : null);
  function comparisonName(a, b) {
    return a.policy === b.policy
      ? b.multiple + " 倍"
      : (labels[b.policy] || b.policy) + " · " + b.multiple + " 倍";
  }
  function priceOption(v, narrow) {
    const { rows, control, a, b, metric, others } = v;
    const lowNames = {
      volume: "成交量 · 股",
      relative: "S5 收盘 / 其他四股平均收盘 · 倍",
      public: "纯交易户持股 · %",
      private_net: "分红户净买入 · 股",
      quotes: "报价户净买入 · 股",
    };
    return baseOption(v, narrow, ["S5 成交价 · 元", "每股分红中心 · 千分之一分", lowNames[metric]], () => {
      const candles = {
        type: "candlestick",
        name: a.multiple + " 倍 S5",
        xAxisIndex: 0,
        yAxisIndex: 0,
        data: rows.map((r) => (r[10] ? [r[1] / 100, r[2] / 100, r[3] / 100, r[4] / 100] : ["-", "-", "-", "-"])),
        itemStyle: {
          color: colors.red,
          color0: colors.green,
          borderColor: colors.red,
          borderColor0: colors.green,
        },
        markArea: band(
          rows,
          Math.floor((a.growth_ticks || a.ticks) * 0.95),
          a.ticks - 1,
          "稳定期",
          "rgba(16,132,106,.065)",
        ),
        barMaxWidth: 15,
      };
      const price = (r) => (r[2] ? r[2] / 100 : null);
      const series = [
        candles,
        line(comparisonName(a, b) + "收盘", 0, control.map(price), colors.blue),
        line(
          a.multiple + " 倍中心",
          1,
          rows.map((r) => r[7]),
          colors.teal,
        ),
        line(
          comparisonName(a, b) + "中心",
          1,
          control.map((r) => r[7]),
          colors.blue,
        ),
      ];
      if (others)
        series.push(
          line(
            "其他四股均价",
            0,
            rows.map((r) => (r[11] ? r[11] / 100 : null)),
            colors.amber,
          ),
        );
      if (metric === "relative") {
        series.push(
          line(lowNames.relative, 2, rows.map(relativeClose), colors.violet),
          line("对照价格比", 2, control.map(relativeClose), colors.blue),
        );
      } else if (metric === "public") {
        series.push(
          line(
            lowNames.public,
            2,
            rows.map((r) => (r[9] * 100) / a.supply),
            colors.violet,
          ),
        );
        series.push(
          line(
            "对照持股",
            2,
            control.map((r) => (r[9] * 100) / b.supply),
            colors.blue,
          ),
        );
      } else {
        const col = { volume: 5, private_net: 12, quotes: 15 }[metric];
        series.push(
          hist(
            lowNames[metric],
            2,
            rows.map((r) => r[col]),
            (p) => {
              const r = rows[p.dataIndex];
              return (col === 5 ? r[2] >= r[1] : r[col] >= 0) ? colors.red : colors.green;
            },
          ),
        );
      }
      return series;
    });
  }
  function fundsOption(v, narrow) {
    const { rows, visible } = v;
    const cash = (k) => rows.map((r) => r[k] / 1e6);
    return baseOption(v, narrow, ["在岗人数 · 户", "普通户累计收付 · 万元", "现金与可用现金 · 万元"], () => {
      const list = visible.map((name, k) =>
        line(
          roleNames[name],
          0,
          rows.map((r) => r[1 + roles.indexOf(name)]),
          palette[k],
        ),
      );
      list.push(
        line(
          "净分红",
          1,
          rows.map((r) => (r[12] + r[13]) / 1e6),
          colors.teal,
        ),
        line(
          "净手续费",
          1,
          rows.map((r) => (r[14] - r[17]) / 1e6),
          colors.red,
        ),
        line(
          "外部净流入",
          1,
          rows.map((r) => (r[15] - r[16]) / 1e6),
          colors.violet,
        ),
        line("现金", 2, cash(10), colors.navy),
        line("可用", 2, cash(11), colors.amber),
      );
      return list;
    });
  }
  function bookOption(v, narrow) {
    const { rows, control, stage } = v;
    const option = baseOption(
      v,
      narrow,
      [v.a.stock + " 最新成交价 · 元", "买一附近五分 · 股", "卖一附近五分 · 股"],
      () => {
        const lines = [];
        for (const [k, i] of [
          [0, 1],
          [1, 4],
          [2, 5],
        ]) {
          const points = (arr) => arr.map((r) => (k ? r[i] : r[i] ? r[i] / 100 : null));
          lines.push(
            line("原始" + k, k, points(control), colors.navy, {
              markArea: band(rows, stage.start, stage.end, "研究阶段", "rgba(185,119,35,.09)"),
            }),
          );
          if (v.selected !== "replay") lines.push(line("限制后" + k, k, points(rows), colors.violet));
        }
        return lines;
      },
    );
    option.yAxis[1].min = option.yAxis[2].min = 0;
    return option;
  }
  function option(v, narrow = false) {
    if (v.page === "price") return priceOption(v, narrow);
    if (v.page === "funds") return fundsOption(v, narrow);
    return bookOption(v, narrow);
  }
  function readout(v, i) {
    const x = v.rows[i];
    const cells = [["tick", num(x[0])]];
    if (v.page === "price") {
      let j = i - 1;
      while (j >= 0 && !v.rows[j][2]) j--;
      const prev = j < 0 ? v.a.begin : v.rows[j][2],
        y = v.control[i];
      cells.push(
        ["开", price(x[1])],
        ["高", price(x[4])],
        ["低", price(x[3])],
        ["收", price(x[2])],
        ["涨跌", shift(x[2], prev)],
        ["成交", num(x[5]) + " 股"],
        ["对照收盘", price(y[2])],
        ["中心", num(x[7], 2)],
        ["对照中心", num(y[7], 2)],
        ["纯交易户持股", pct((x[9] * 100) / v.a.supply, 2)],
      );
      if (v.metric === "relative")
        cells.push(["价格比", fmt(relativeClose(x), "ratio")], ["对照价格比", fmt(relativeClose(y), "ratio")]);
      if (v.metric === "private_net" || v.metric === "quotes")
        cells.push(["净买入", signed(x[v.metric === "quotes" ? 15 : 12]) + " 股"]);
    } else if (v.page === "funds") {
      for (const name of v.visible) cells.push([roleNames[name], num(x[roles.indexOf(name) + 1])]);
      for (const [name, value] of [
        ["净分红", x[12] + x[13]],
        ["净费用", x[14] - x[17]],
        ["注资", x[15]],
        ["取走", x[16]],
        ["可用现金", x[11]],
      ]) {
        cells.push([name, num(value / 1e6, 1) + " 万元"]);
      }
    } else {
      const y = v.control[i];
      cells.push(
        ["原成交", price(y[1])],
        ["对照成交", price(x[1])],
        ["对照买一", x[2] ? price(x[2]) : "空"],
        ["对照卖一", x[3] ? price(x[3]) : "空"],
        ["原买量", num(y[4])],
        ["对照买量", num(x[4])],
        ["原卖量", num(y[5])],
        ["对照卖量", num(x[5])],
      );
    }
    return cells.map(([name, val]) => "<span>" + name + " <strong>" + val + "</strong></span>").join("");
  }
  function cards(data) {
    $("numbers").innerHTML = data
      .map(
        ([title, main, extra]) =>
          "<article><p>" + title + "</p><b>" + main + "</b><span>" + extra + "</span></article>",
      )
      .join("");
  }
  function legend(data) {
    $("legend").innerHTML = data
      .map(([name, color]) => '<span><i style="background:' + color + '"></i>' + name + "</span>")
      .join("");
  }
  function table(id, title, units, cols, records, foot, action = null) {
    const root = $("table" + id);
    $("title" + id).textContent = title;
    $("unit" + id).textContent = units;
    $("note" + id).textContent = foot;
    root.innerHTML =
      "<thead><tr>" +
      cols.map((c) => "<th>" + c[0] + "</th>").join("") +
      "</tr></thead><tbody>" +
      records
        .map((r, i) => {
          const cells = cols.map(([label, key, kind], j) => {
            const n = typeof key === "function" ? key(r) : r[key];
            const value = fmt(n, kind);
            const text =
              !j && action ? '<button type="button" data-index="' + i + '">' + value + "</button>" : value;
            const cls = kind === "signed" ? (n > 0 ? "pos" : n < 0 ? "neg" : "") : "";
            return '<td class="' + cls + '">' + text + "</td>";
          });
          return (
            '<tr class="' +
            (r.current ? "current" : "") +
            '"' +
            (action ? ' data-id="' + i + '"' : "") +
            ">" +
            cells.join("") +
            "</tr>"
          );
        })
        .join("") +
      "</tbody>";
    root.onclick = action
      ? (e) => {
          const btn = e.target.closest("button[data-index]");
          if (btn) action(records[Number(btn.dataset.index)]);
        }
      : null;
  }

  function pricePanel(v, all, pick) {
    const { a, b } = v;
    const s = a.stock,
      m = a.market,
      n = b.market;
    const ratio = n.focus_tail ? m.focus_tail / n.focus_tail : null;
    cards([
      [a.multiple + " 倍组末段均价", yuan(m.focus_tail), comparisonName(a, b) + "对照　" + yuan(n.focus_tail)],
      ["相对同种子对照", fmt(ratio, "ratio"), "其他四股均价比　" + fmt(m.other_tail / n.other_tail, "ratio")],
      ["全局最高与最低成交", yuan(s.high), "最低　" + yuan(s.low) + "　最后　" + yuan(s.last)],
      ["最大收盘回撤", pct(s.drawdown_pct, 2), num(s.peak_at) + " → " + num(s.trough_at) + " tick"],
    ]);
    legend([
      [a.multiple + " 倍 K 线", colors.red],
      [comparisonName(a, b) + "收盘与中心", colors.blue],
      [a.multiple + " 倍中心", colors.teal],
      ...(v.others ? [["其他四股", colors.amber]] : []),
      ...(["public", "relative"].includes(v.metric)
        ? [
            ["下栏主图", colors.violet],
            ["下栏对照", colors.blue],
          ]
        : []),
    ]);
    $("chartNote").textContent =
      "每根 " +
      num(v.width) +
      " tick。浅绿区域是主图分红中心稳定期，末段均价始终取全局最后 5%。分红线取每根末期的真实中心。无成交处留空。" +
      (v.metric === "relative"
        ? "下栏用各根 S5 收盘除以该时段内其余四股最后一次同时有成交的 5 tick 收盘均价。"
        : "");
    const list = all.filter((x) => x.ticks === a.ticks && x.policy === a.policy).sort((x, y) => x.seed - y.seed);
    table(
      "A",
      "同机制下的配对结果",
      "按种子切换，末段按成交量加权",
      [
        ["种子", (r) => String(r.seed), "text"],
        ["1 倍均价", "base_tail", "yuan"],
        ["10 倍均价", "growth_tail", "yuan"],
        ["S5 价格比", "tail_ratio", "ratio"],
        ["其余四股比", "other_ratio", "ratio"],
        ["相对四股", "relative_ratio", "ratio"],
        ["1 倍回撤", "base_dd_pct", "pct"],
        ["10 倍回撤", "growth_dd_pct", "pct"],
        ["1 倍波动", "base_vol_pct", "pct"],
        ["10 倍波动", "growth_vol_pct", "pct"],
      ],
      list.map((r) => ({ ...r, current: r.seed === a.seed })),
      "表中价格比均以十倍组除以一倍组。相对四股再除以其余四只股票各自末段成交均价的算术平均之比。波动为每 500 tick 对数收益率的样本标准差。",
      (r) => pick("seed", r.seed),
    );
    table(
      "B",
      "S5 的分段行情",
      "每段占全局 5%，主图 " + a.multiple + " 倍",
      [
        ["末期", "end"],
        ["分红中心", "center", "float"],
        ["成交均价", "vwap", "yuan"],
        ["对照均价", "control", "yuan"],
        ["最低", "low", "yuan"],
        ["最高", "high", "yuan"],
        ["成交股数", "volume"],
        ["纯交易户持股", "public_pct", "pct"],
        ["纯交易户净买入", "net_public", "signed"],
      ],
      a.windows.map((r, i) => ({ ...r, control: b.windows[i].vwap })),
      "选择末期可放大该区间。股价比能反映相对变化，不能单独区分分红预期与其他股票受到的资金影响。",
      (r) => pick("window", r),
    );
  }
  function mechanismPanel(a, markets, pairs, policies, pick) {
    const panel = $("comparison");
    panel.hidden = policies.length < 2;
    if (panel.hidden) return;
    const data = policies.map((policy) => {
      const same = (r) => r.policy === policy && r.ticks === a.ticks && r.seed === a.seed;
      const pair = pairs.find(same);
      const r = markets.find((r) => same(r) && r.multiple === a.multiple);
      return { ...r.market, ...pair, current: policy === a.policy };
    });
    table(
      "C",
      "同一开局，不同市场机制",
      "选择机制可切换主图。资金和急跌统计取 " + a.multiple + " 倍组",
      [
        ["机制", (r) => labels[r.policy] || r.policy, "text"],
        ["1 倍均价", "base_tail", "yuan"],
        ["10 倍均价", "growth_tail", "yuan"],
        ["S5 价格比", "tail_ratio", "ratio"],
        ["相对四股", "relative_ratio", "ratio"],
        ["现金倍数", "cash_multiple", "ratio"],
        ["净值前 10%", "wealth_top10_pct", "pct"],
        ["急跌频率", "per_100k", "float"],
        ["恢复比例", "recovery_pct", "pct"],
        ["最低在岗", "min_trading"],
        ["换策略", "switches"],
      ],
      data,
      "均价和价格比沿用末段口径。现金倍数是期末全市场现金除以开局现金。前 10% 为普通户的净值份额。五股中每 10 万个有效单股 tick 发生的 30 tick 跌幅达 10% 的事件计入急跌频率。完整跟踪的事件中，200 tick 内收复跌幅 90% 计为恢复。",
      (r) => pick("policy", r.policy),
    );
  }

  function fundsPanel(v, pick) {
    const { a } = v,
      m = a.market;
    const w = (z) => num(z / 1e4, 1) + " 万元";
    cards([
      ["全市场期末现金", w(m.closing_cash), "开局　" + w(m.opening_cash)],
      ["注资减取走", w(m.net_cash_from_outside), "新人 " + w(m.subscriptions) + "　取走 " + w(m.distributions)],
      ["普通户净值前 10% 占比", pct(m.wealth_top10_pct), "现金前 10% 占比　" + pct(m.cash_top10_pct)],
      ["实际换策略人次", num(m.switches), "补位 " + num(m.entries) + "　最低在岗 " + num(m.min_trading)],
    ]);
    legend([
      ...v.visible.map((name, i) => [roleNames[name], palette[i]]),
      ["净分红", colors.teal],
      ["净手续费", colors.red],
      ["外部净流入", colors.violet],
      ["现金", colors.navy],
      ["可用", colors.amber],
    ]);
    $("chartNote").textContent =
      "上图按实际在岗策略计数。中、下图按普通户的个人时钟汇总，可能仍有在途成交。上方现金卡片使用全市场最终结算，包含四个研究席位。";
    $("turnover").hidden = !a.timeline?.length;
    if (a.timeline?.length) {
      table(
        "D",
        "新人和资金在什么时候进入",
        "每段占全局 5%，注资按实际补位计入，金额为万元",
        [
          ["末期", "end"],
          ["停手", "stops"],
          ["离场", "exits"],
          ["补位", "entries"],
          ["本段注资", (r) => (r.entries * m.subscription) / 1e4, "float"],
          ["最低在岗", "min_trading"],
          ["平均在岗", "mean_trading", "float"],
          ["急跌", "selloffs"],
          ["S5 成交笔数", "focus_trades"],
          ["S5 均价", "focus_vwap", "yuan"],
          ["普通户现金", (r) => (r.cash == null ? null : r.cash / 1e4), "float"],
        ],
        a.timeline,
        "选择末期可放大该区间。停手、离场和补位分别计时。急跌统计五股。资金取本段末次个人时钟快照，可能包含在途成交。",
        (r) => pick("window", r),
      );
    }
    const data = a.groups.filter((g) => !["chart", "oracle"].includes(g.group));
    table(
      "A",
      "开局账户的完整损益",
      "每户平均，含所有接任者，单位为元",
      [
        ["开局策略", (r) => roleNames[r.group], "text"],
        ["户数", "n"],
        ["注资", "capital", "yuan"],
        ["取走", "saved", "yuan"],
        ["分红", "paid", "signed"],
        ["交易毛利", "trading_gross", "signed"],
        ["净手续费", "net_cost", "yuan"],
        ["相对原仓分红", "extra_yield", "signed"],
        ["原仓超额", "excess", "signed"],
        ["投资人收益", "investor_gain", "signed"],
        ["现金变化", "cash_change", "signed"],
        ["超额为正", "positive_excess_pct", "pct"],
        ...(data.some((r) => r.margin != null)
          ? [
              ["期末 S5 股数", "mean_focus", "float"],
              ["原仓资金余量", "margin", "signed"],
              ["原仓资金不足", "below_pct", "pct"],
              ["加回净费用仍不足", "below_before_cost_pct", "pct"],
            ]
          : []),
      ],
      data,
      "投资人收益把储蓄加回来，再扣除新人本金。原仓超额以始终持有开局股份并领取私人分红为基准。毛利包含按最终标记价计量的剩余库存。原仓资金余量等于账户净值减去开局全部股份按终局标记价计算的市值。负数表示所有在场资产也无法买回原仓。加回净费用仅做静态计算。",
    );
    if (a.operators.length) {
      table(
        "B",
        "按每任实际策略归属",
        "每在岗 1,000 tick，金额为元",
        [
          ["任内策略", (r) => roleNames[r.role], "text"],
          ["开局户数", "open_n"],
          ["进入", "entry"],
          ["离任", "exit"],
          ["期末席位", "close_n"],
          ["期末交易中", "trading_n"],
          ["平均席位", "mean_seats", "float"],
          ["平均评分", "mean_bps", "signed"],
          ["价格重估", "price_pnl_per_1k", "signed"],
          ["分红", "paid_per_1k", "signed"],
          ["交易毛利", "gross_per_1k", "signed"],
          ["净费用", "net_cost_per_1k", "float"],
          ["合计损益", "pnl_per_1k", "signed"],
        ],
        a.operators,
        "任期含实际减仓期。空缺单列，接管时原有股份按当时标记价交接。评分按每千 tick 的基点记录，综合绝对收益与相对期初持股的交易表现。",
      );
    } else {
      table(
        "B",
        "各组资金分布",
        "按开局账户统计",
        [
          ["策略", (r) => roleNames[r.group], "text"],
          ["期末现金", "cash", "yuan"],
          ["净值中位数", "wealth_p50", "yuan"],
          ["净值第 10 百分位", "wealth_p10", "yuan"],
          ["净值第 90 百分位", "wealth_p90", "yuan"],
          ["净值前 10% 占比", "wealth_top10_pct", "pct"],
          ["实际成交笔数", "trades_per_account", "float"],
        ],
        data,
        "原机制中，新人接手原有策略。换到择优或随机补位，可以查看每任交易者的独立损益。",
      );
    }
  }
  function bookPanel(v, book, pick) {
    const selected = book.cases.find((r) => r.arm === v.selected),
      raw = book.cases.find((r) => r.arm === "replay");
    const a = v.stage,
      t = book.tick,
      original = book.key === "original";
    cards([
      [num(t) + " 收盘", yuan(selected.trigger_cent / 100), "原始　" + yuan(raw.trigger_cent / 100)],
      [
        num(t - 29) + " 至 " + num(t + 200) + " 最低成交",
        selected.lowest_cent ? yuan(selected.lowest_cent / 100) : "—",
        "原始　" + yuan(raw.lowest_cent / 100),
      ],
      [num(t + 50) + " 收盘", yuan(selected.at50_cent / 100), "原始　" + yuan(raw.at50_cent / 100)],
      ["急跌时买盘被打空", num(selected.bid_empty_hit) + " 次", "原始　" + num(raw.bid_empty_hit) + " 次"],
    ]);
    legend([
      ["原始行情", colors.navy],
      ...(v.selected === "replay" ? [] : [[filters[v.selected], colors.violet]]),
      [stageLabel(book, a.stage), colors.amber],
    ]);
    $("chartNote").textContent =
      "阴影为选中的研究阶段。价格为每个 tick 结束时的最新成交，深度为最优价附近五分以内的挂单股数。" +
      (selected.filtered_decisions
        ? "首次改变决策在 " +
          num(selected.first_change) +
          "，影响了 " +
          num(selected.filtered_decisions) +
          " 次决策。"
        : selected.rule
          ? "该限制未命中任何订单。"
          : "原始路径不限制下单。") +
      (v.selected === "keep" || v.selected === "skip"
        ? " 缓撤与照常撤买的分解对照都跳过该次决策在同股的新委托，缓撤还保留不足 12 tick 的原买单和资金冻结。"
        : "");
    table(
      "A",
      "在相同开局上逐项限制订单",
      "按首列切换，价格为元，深度为股",
      [
        ["订单限制", (r) => filters[r.arm], "text"],
        ["首次改变", "first_change"],
        [num(t), "trigger_cent", "price"],
        ["全段最低", "lowest_cent", "price"],
        ...(book.cases.some((r) => r.low_tick != null) ? [["低点时刻", "low_tick"]] : []),
        ["后 50 tick 最低", "low50_cent", "price"],
        [num(t + 50), "at50_cent", "price"],
        [num(t + 200), "at200_cent", "price"],
        ...(original ? [["局末", "at_5999", "price"]] : []),
        ["买盘打空", "bid_empty_hit"],
        ["平均买量", "bid_5c", "float"],
        ["压低卖价", "undercuts"],
      ],
      book.cases.map((r) => ({ ...r, current: v.selected === r.arm })),
      (original
        ? "普通限制在 5,345 至 5,374 生效。急跌前的限制在 5,290 至 5,344，离场限制在 5,290 至 5,374，反弹期限制在 5,375 至 5,424。"
        : "卖出和撤买限制在 " +
          num(t - 29) +
          " 至 " +
          num(t) +
          " 生效。限制收息、折价买入只在 " +
          num(t + 1) +
          " 至 " +
          num(t + 50) +
          " 生效。") + " 最低成交从急跌开始算至触发后 200 tick，盘口数据取急跌的 30 tick。",
      (r) => pick("filter", r.arm),
    );
    table(
      "B",
      stageLabel(book, a.stage) + "的真实成交与挂单",
      "原始路径　" + num(a.start) + " – " + num(a.end),
      [
        ["策略", (r) => roleNames[r.group], "text"],
        ["净买入", "net", "signed"],
        ["主动卖出", "active_sell"],
        ["其中防御状态", "risk_sale"],
        ["主动买入", "active_buy"],
        ["挂买量", "post_bid"],
        ["撤买量", "cancel_bid"],
        ["成交使买一下移次数", "bid_lower_fill_events"],
        ["累计下移分数", "bid_lower_fill"],
        ["撤单使买一下移次数", "bid_lower_cancel_events"],
        ["累计下移分数", "bid_lower_cancel"],
        ["打空买盘次数", "bid_empty_hit"],
        ["压低卖价次数", "undercuts"],
      ],
      book.flow.filter((r) => r.stage === a.stage),
      "交易与挂单量均为股。买一前后都存在时，分别统计下移次数和累计下移距离（分）。打空另计。防守户是一类策略，防御状态是多类交易者在回撤后都可能进入的风控状态。主动买入也可能发生在持续调低的卖价上。",
    );
    const pos = book.inventory.filter((r) => r.stage === a.stage);
    const seats = (n, total) => num(n) + " / " + num(total);
    const moved = (x, y) => (x == null ? "—" : num(x, 1) + " → " + num(y, 1));
    table(
      "E",
      stageLabel(book, a.stage) + "的仓位与撤买行为",
      "原始路径　" + num(a.start) + " – " + num(a.end),
      [
        ["策略", (r) => roleNames[r.group], "text"],
        ["净卖家", (r) => seats(r.observed_sellers, r.n_sellers), "text"],
        ["卖家持股变化", (r) => moved(r.seller_before, r.seller_after), "text"],
        ["净买家", (r) => seats(r.observed_buyers, r.n_buyers), "text"],
        ["买家持股变化", (r) => moved(r.buyer_before, r.buyer_after), "text"],
        ["已知主动卖出", "sold_taker"],
        ["其中动用原仓", "sold_core_taker"],
        ["撤买股数", "cancel_qty"],
        ["其中不足 12 tick", "cancel_under12"],
        ["撤买单龄中位数", "median_cancel_age", "float"],
        ["至窗口末毛利（元）", (r) => r.gross_to_end_yuan ?? r.gross_to_5574_yuan, "signed"],
      ],
      pos,
      "买卖家按本段净交易分类，人数为已知持仓者 / 全部人数。持股变化为这组人在首笔成交前和末笔成交后的股数中位数。卖到开局股数以内的部分记为动用原仓。撤买单龄按笔取中位数。交易毛利以 " +
        num(t + 200) +
        " 期最新成交重估本段全部成交，未计手续费与分红。",
    );
  }

  function choices(id, values, format = (x) => x, preferred) {
    const el = $(id),
      old = preferred == null ? el.value : String(preferred);
    el.innerHTML = values.map((v) => '<option value="' + v + '">' + format(v) + "</option>").join("");
    el.value = values.map(String).includes(old) ? old : String(values[0]);
    return el.value;
  }

  function mount(data, lib) {
    const { markets, pairs } = data;
    const books = [data.book, ...(data.events || [])];
    if (!pairs.length) throw Error("缺少配对数据。");
    let page = "price",
      state = null,
      token = 0,
      zoom = null;
    const stored = new Map();
    function load(key, bytes) {
      if (!stored.has(key)) {
        if (stored.size >= 6) stored.delete(stored.keys().next().value);
        stored.set(key, inflate(bytes));
      }
      return stored.get(key);
    }
    const chart = lib.init($("plot"), null, { renderer: "canvas" });
    const narrow = () => $("plot").clientWidth < 640;
    const lengths = unique(pairs.map((p) => p.ticks)).sort((a, b) => b - a);
    choices("ticks", lengths, (x) => num(x) + " tick");
    const scope = unique(pairs.map((p) => p.ticks + "-" + p.seed)).length;
    $("scope").textContent =
      num(markets[0].learners) + " 普通账户　·　" + scope + " 组开局　·　" + num(pairs.length) + " 对长局";
    choices(
      "event",
      books.map((b) => b.key),
      (key) => {
        const b = books.find((z) => z.key === key);
        return (
          b.seed +
          "　" +
          b.stock +
          " · " +
          (b.key === "original" ? "已知深跌" : b.multiple === 10 ? "十倍抬升" : "一倍首跌") +
          " · " +
          num(b.tick)
        );
      },
    );
    const showError = (e) => {
      $("problem").hidden = false;
      $("problem").textContent = e.message || String(e);
    };
    const update = (id, value) => {
      if (id === "window") {
        setZoom([value.start, value.end]);
        return;
      }
      $(id).value = String(value);
      refresh(id);
    };
    function note(i) {
      if (!state || !state.rows[i]) return;
      $("readout").innerHTML = readout(state, i);
    }
    function setZoom(span, button = "") {
      if (!state) return;
      state.zoom = zoom = span;
      const [i, j] = intervalIndices(state.rows, ...span);
      chart.dispatchAction({ type: "dataZoom", startValue: i, endValue: j });
      note(j);
      for (const btn of document.querySelectorAll("[data-range]"))
        btn.setAttribute("aria-pressed", String(btn.dataset.range === button));
    }
    async function draw(changed) {
      const rev = ++token;
      $("problem").hidden = true;
      document.body.dataset.page = page;
      $("comparison").hidden = page === "shock";
      $("marketFilters").hidden = page === "shock";
      $("turnover").hidden = true;
      $("shockFilters").hidden = page !== "shock";
      $("positions").hidden = page !== "shock";
      for (const btn of document.querySelectorAll("[data-page]"))
        btn.setAttribute("aria-pressed", String(btn.dataset.page === page));
      if (["page", "ticks", "seed", "event"].includes(changed)) zoom = null;
      let v;
      if (page === "shock") {
        const book = books.find((b) => b.key === $("event").value);
        document.querySelector("h1").textContent = book.stock + " 急跌时，买盘去了哪里";
        $("subtitle").textContent =
          num(book.ticks) +
          " tick　·　" +
          (book.key === "original"
            ? "两类报价户都调价，事后选取的深跌"
            : book.multiple === 10
              ? "十倍组抬升期内，S5 首次急跌"
              : "一倍组五股中首次具有完整窗口的急跌") +
          "。每项限制都在同一开局上重新撮合。";
        const key = choices(
          "filter",
          book.cases.map((r) => r.arm),
          (x) => filters[x],
          $("filter").value && book.points[$("filter").value]
            ? $("filter").value
            : book.key === "original"
              ? "risk-sells"
              : book.multiple === 10 && book.points.trend
                ? "trend"
                : "keep",
        );
        choices(
          "stage",
          book.stages.map((s) => s.stage),
          (name) => stageLabel(book, name),
          !$("stage").value || changed === "event" ? "fall" : $("stage").value,
        );
        const [rows, control] = await Promise.all(
          [key, "replay"].map((k) => load("book" + book.key + k, book.points[k])),
        );
        if (rev !== token) return;
        const stage = book.stages.find((s) => s.stage === $("stage").value);
        v = { page, a: book, rows, control, selected: key, stage };
        if (changed === "stage")
          zoom = [Math.max(rows[0][0], stage.start - 12), Math.min(rows.at(-1)[0], stage.end + 12)];
        bookPanel(v, book, update);
      } else {
        const ticks = +$("ticks").value,
          byLength = pairs.filter((a) => a.ticks === ticks);
        const seed = +choices("seed", unique(byLength.map((a) => a.seed)));
        const policies = byLength
          .filter((p) => p.seed === seed)
          .map((p) => p.policy)
          .sort((a, b) => Object.keys(labels).indexOf(a) - Object.keys(labels).indexOf(b));
        const policy = choices("policy", policies, (x) => labels[x] || x);
        const multiple = +$("arm").value;
        const [a, paired] = selectPair(markets, ticks, seed, policy, multiple);
        $("compareControl").hidden = policies.length < 2;
        const overlay = choices("overlay", ["matched", ...policies.filter((key) => key !== policy)], (key) =>
          key === "matched" ? "同机制 · " + paired.multiple + " 倍" : "同倍 · " + (labels[key] || key),
        );
        const b =
          page === "price" && overlay !== "matched"
            ? selectPair(markets, ticks, seed, overlay, multiple)[0]
            : paired;
        const base = Math.max(a.width, b.width);
        const widths = [5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000].filter(
          (x) => x >= base && x % base === 0 && x <= ticks / 5,
        );
        const width = +choices(
          "width",
          widths,
          (x) => num(x) + " tick",
          changed === "init" || changed === "ticks"
            ? ticks > 300000
              ? 1000
              : ticks >= 100000
                ? 500
                : 50
            : undefined,
        );
        const source = page === "price" ? "candles" : "balances";
        const [raw, comparison] = await Promise.all([a, b].map((r) => load(urlArm(r) + source, r[source])));
        if (rev !== token) return;
        mechanismPanel(a, markets, pairs, policies, update);
        if (page === "price") {
          document.querySelector("h1").textContent = "当 S5 的分红中心升到十倍";
          const calendar = a.growth_ticks || ticks;
          $("subtitle").textContent =
            "第 " +
            num(Math.floor(calendar / 10)) +
            " tick 开始抬升，第 " +
            num(Math.floor(calendar * 0.95)) +
            " tick 起分红中心固定。价格由盘口撮合形成。";
          const rows = aggregate(raw, a.width, width),
            control = aggregate(comparison, b.width, width);
          v = { page, a, b, width, rows, control, metric: $("metric").value, others: $("others").checked };
          pricePanel(v, pairs, update);
        } else {
          document.querySelector("h1").textContent = "谁留下来，谁带来新资金";
          $("subtitle").textContent = "在岗人数、分红、手续费和外部资金分别核算。口径含中途离任者。";
          v = {
            page,
            a,
            b,
            rows: raw,
            control: comparison,
            visible: $("population").value === "private" ? roles.slice(0, 4) : roles.slice(4),
          };
          fundsPanel(v, update);
        }
      }
      v.zoom = zoom || range("all", page, v.a);
      state = v;
      chart.setOption(option(v, narrow()), { notMerge: true });
      note(intervalIndices(v.rows, ...v.zoom)[1]);
      for (const btn of document.querySelectorAll("[data-range]"))
        btn.setAttribute("aria-pressed", String(!zoom && btn.dataset.range === "all"));
    }
    function refresh(changed) {
      return draw(changed).catch(showError);
    }
    for (const id of [
      "ticks",
      "seed",
      "policy",
      "arm",
      "width",
      "overlay",
      "metric",
      "others",
      "population",
      "event",
      "filter",
      "stage",
    ]) {
      $(id).addEventListener("change", () => refresh(id));
    }
    for (const btn of document.querySelectorAll("[data-page]")) {
      btn.addEventListener("click", () => {
        page = btn.dataset.page;
        refresh("page");
      });
    }
    for (const btn of document.querySelectorAll("[data-range]")) {
      btn.addEventListener("click", () => {
        if (state) setZoom(range(btn.dataset.range, state.page, state.a), btn.dataset.range);
      });
    }
    chart.on("updateAxisPointer", (e) => {
      const a = e.axesInfo?.find((x) => x.axisDim === "x");
      if (a && state) note(+a.value);
    });
    chart.on("datazoom", (e) => {
      if (!state) return;
      const z = e.batch?.[0] || e;
      const last = state.rows.length - 1;
      const clamp = (x) => Math.max(0, Math.min(last, Math.round(x)));
      const l = clamp(z.startValue ?? (last * z.start) / 100);
      const r = clamp(z.endValue ?? (last * z.end) / 100);
      if (Number.isFinite(l + r)) {
        zoom = state.zoom = [state.rows[l][0], state.rows[r][0]];
        for (const btn of document.querySelectorAll("[data-range]")) btn.setAttribute("aria-pressed", "false");
        note(r);
      }
    });
    let small = narrow();
    new ResizeObserver(() => {
      chart.resize();
      if (small !== narrow() && state) {
        small = narrow();
        chart.setOption(option(state, small), { notMerge: true });
      }
    }).observe($("plot"));
    const ready = refresh("init");
    return { chart, ready, refresh, state: () => state, setZoom };
  }
  return {
    roles,
    filters,
    labels,
    inflate,
    aggregate,
    selectPair,
    range,
    intervalIndices,
    option,
    readout,
    mount,
  };
})();
if (typeof module !== "undefined" && module.exports) module.exports = Cycle;
else {
  try {
    Cycle.mount(window.cycleStudy, window.echarts);
  } catch (e) {
    const err = document.getElementById("problem");
    err.textContent = "无法读取本地回放。" + e.message;
    err.hidden = false;
  }
}
