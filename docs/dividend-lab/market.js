"use strict";
(function () {
  const policyNames = {
    rolling: "按股轮换资格",
    fixed: "相同名额 · 固定名单",
    waves: "轮换资格 · 分段增长与回落",
    trailing: "轮换资格 · 持仓跟踪止盈",
    swing: "轮换 · 分段增长与跟踪止盈",
    draw: "轮换 · 跟踪止盈与随机补位",
    selection: "轮换 · 跟踪止盈与择优补位",
    inflow: "轮换 · 跟踪止盈与择优带资",
    withdraw90: "轮换 · 跟踪止盈与提取九成",
    refund100: "轮换 · 跟踪止盈与全额返费",
    both90: "轮换 · 止盈、提九成与全返费",
    baseline: "原规则 · 分红户五股通领",
    early: "提前进入平台期",
    earlyclosed: "提前进入平台期 · 全提全返",
    lottery: "随机补位",
    merit: "择优补位",
    funded: "新人带入 3,000 元",
    harvest: "提取 50% 分红",
    rebate: "返还 50% 手续费",
    recycle: "带资与提取",
    combined: "择优、带资与提取",
    adaptive: "两类报价都调整",
    maker: "做市调价 · 8 期",
    horizon: "做市调价 · 32 期",
    reserve: "做市调价 · 库存资金",
    paced: "薄盘分批卖出",
    payout: "全额提取",
    closed: "全额提取与返费",
  };
  const rates = {
    center: ["分红中心", "千分之一分"],
    drawdown: ["距前高回撤", "区间最深 · %"],
    relative: ["相对四股均价", "收盘 ÷ S1–S4 均价"],
    shares: ["有权持股", "占总股本"],
    volume: ["成交股数", "局部"],
    pressure: ["主动卖出", "金色为止盈 · 股"],
    tag: ["止盈成交", "局部 · 股"],
    trend: ["趋势户净买入", "局部 · 股"],
  };
  const events = {
    drop: "急跌最快",
    profit: "明确止盈成交最多",
    cluster: "止盈占比最高（至少 5 户）",
    burst: "集中止盈时跌幅最大",
    trail: "持仓跟踪止盈最多",
    gain: "获利主动卖出最多",
    loss: "失权后主动卖出最多",
    trough: "最大回撤低点",
    plateau: "中心稳定期",
    custom: "自选窗口",
  };
  const colors = {
    red: "#cc453b",
    green: "#008470",
    line: "#e5ecea",
    text: "#596b74",
    blue: "#315eb3",
    ink: "#152d38",
    gold: "#b88018",
  };
  const stocks = ["S1", "S2", "S3", "S4", "S5"];
  const fields = { profit: "taken", trail: "trailing", gain: "active_gain", loss: "loss_hits" };
  const nf = new Intl.NumberFormat("zh-CN");
  const fmt = (x) => (x == null ? "—" : nf.format(x));
  const sign = (x) => (x == null ? "—" : (x > 0 ? "+" : "") + fmt(x));
  const price = (c) => (c == null ? "—" : (c / 100).toFixed(2));
  const percent = (x, signed = false) =>
    x == null || !Number.isFinite(x) ? "—" : (signed && x > 0 ? "+" : "") + (100 * x).toFixed(2) + "%";
  const abbreviation = (x) =>
    Math.abs(x) >= 10000 ? +(x / 10000).toFixed(2) + "万" : Number(x.toFixed(2)).toString();
  const scale = (t) => (t >= 10000 ? +(t / 10000).toFixed(2) + "万" : String(t));
  const rclass = (x) => (x > 0 ? "up" : x < 0 ? "down" : "");
  const clamp = (x, a, b) => Math.min(b, Math.max(x, a));
  const sum = (v, a, b) => {
    if (!v) return null;
    let n = 0;
    for (let i = a; i < b; i++) n += v[i];
    return n;
  };
  const offset = (t, m) => clamp(Math.floor(t / m.width), 0, m.ticks / m.width - 1);
  const end = (i, m) => (i + 1) * m.width - 1;
  const interval = (m) => Math.max(30, m.width * 6);
  function requireOk(ok, notice) {
    if (!ok) throw new Error(notice);
  }
  function contract(desks, i, s, t, ticks) {
    const [data, calendar] = desks;
    const row = data[i],
      mask = row[0];
    const changes = calendar[i]?.[s] || [];
    const initial = mask >= 0 && (mask & (1 << s)) !== 0;
    let active = initial,
      start = 0,
      prev = null,
      next = null;
    const bands = [];
    for (const time of changes) {
      if (active) bands.push([start, time]);
      start = time;
      active = !active;
      if (time <= t) prev = { time, active };
      else if (!next) next = { time, active };
    }
    if (active) bands.push([start, ticks]);
    return {
      i,
      s,
      initial,
      active: prev ? prev.active : initial,
      prev,
      next,
      bands,
      count: changes.length,
      duration: row[s + 1],
      closing: row[s + 6],
      paid: row[s + 11],
    };
  }
  // Merge all five half-open bands. Losing one right and gaining a different one
  // at the same instant does not create a gap in dividend eligibility.
  function accessGaps(data, ticks) {
    const intervals = data.flatMap((q) => q.bands.map(([a, b]) => [a, b, q.s])).sort((a, b) => a[0] - b[0]);
    const losses = [];
    let until = 0,
      lastStock = null,
      missing = 0;
    const gap = (t, nextStock) => {
      if (t <= until) return;
      missing += t - Math.max(until, 1);
      if (lastStock != null) losses.push({ start: until, end: t, lost: lastStock, gained: nextStock });
    };
    for (const [a, b, s] of intervals) {
      gap(a, s);
      if (b > until) {
        until = b;
        lastStock = s;
      }
    }
    gap(ticks, null);
    return { missing, losses };
  }
  async function personal(m, encoded) {
    if (!encoded) return null;
    const raw = await decompress(m.desks_sha256, encoded);
    const data = JSON.parse(new TextDecoder().decode(raw));
    requireOk(data[0].length === m.earners + m.public + m.research, "账户清单长度有误。");
    return data;
  }
  async function decompress(hash, base64) {
    requireOk(typeof DecompressionStream !== "undefined", "请使用支持本地 gzip 解压的新版浏览器。");
    const bytes = Uint8Array.from(atob(base64), (x) => x.charCodeAt(0));
    if (globalThis.crypto?.subtle) {
      const digest = Array.from(new Uint8Array(await globalThis.crypto.subtle.digest("SHA-256", bytes)), (v) =>
        v.toString(16).padStart(2, "0"),
      ).join("");
      requireOk(hash === digest, "这组行情的校验值与索引不符。");
    }
    const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));
    return new Uint8Array(await new Response(stream).arrayBuffer());
  }
  async function unpack(m, hdr, base64) {
    const raw = await decompress(m.sha256, base64);
    const n = m.ticks / m.width;
    const rows = stocks.map(() => ({}));
    let off = 0;
    for (const [k, size] of hdr) {
      requireOk([1, 2, 4, 8].includes(size) && Number.isInteger(n), "列宽或周期有误。");
      const buf = new Uint8Array(5 * n * size);
      for (let u = 0; u < size; u++) for (let j = 0; j < n * 5; j++) buf[j * size + u] = raw[off++];
      const view = new DataView(buf.buffer),
        delta = ["center", "close", "rights_held"].includes(k);
      for (let s = 0; s < 5; s++) {
        const target = (rows[s][k] = new Float64Array(n));
        let last = 0;
        for (let j = 0; j < n; j++) {
          const p = (s * n + j) * size,
            v =
              size === 1
                ? view.getInt8(p)
                : size === 2
                  ? view.getInt16(p, true)
                  : size === 4
                    ? view.getInt32(p, true)
                    : Number(view.getBigInt64(p, true));
          target[j] = last = delta ? last + v : v;
        }
      }
    }
    requireOk(off === raw.length, "行情长度不一致。");
    for (const [s, row] of rows.entries()) {
      for (let j = 0; j < n; j++) {
        const o = (row.open[j] += row.close[j]);
        row.high[j] += Math.max(o, row.close[j]);
        row.low[j] = Math.min(o, row.close[j]) - row.low[j];
      }
      requireOk(
        sum(row.volume, 0, n) === m.stocks[s].volume && row.close[n - 1] === m.stocks[s].close,
        "收盘或成交量校验失败。",
      );
    }
    return rows;
  }

  function bounds(m, phase) {
    const n = m.ticks / m.width,
      cal = m.calendar / m.width;
    switch (phase) {
      case "lift":
        return [Math.floor(cal / 10), Math.min(n, Math.floor((cal * 9) / 10))];
      case "late":
        return [Math.floor((n * 2) / 5), n];
      case "last40":
        return [Math.floor((n * 3) / 5), n];
      case "plateau":
        return [Math.floor((cal * 19) / 20), n];
      default:
        return [0, n];
    }
  }
  const groupedWindows = new WeakMap();
  function clusters(m, row, phase = "full") {
    if (!row.sellers_30 || m.width !== 5) return null;
    let cache = groupedWindows.get(row);
    if (!cache) groupedWindows.set(row, (cache = new Map()));
    if (cache.has(phase)) return cache.get(phase);
    const [lo, hi] = bounds(m, phase);
    let last = -2,
      lastFall = -2,
      lowest = Infinity;
    const counts = { n: 0, groups: 0, down: 0, falls: 0, at: null };
    for (let i = lo; i + 6 < hi; i++) {
      if (row.sellers_30[i + 6] < 5) continue;
      const qty = sum(row.taken, i + 1, i + 7),
        active = sum(row.active, i + 1, i + 7);
      if (!active || 5 * qty < active) continue;
      counts.n++;
      if (last !== i - 1) counts.groups++;
      last = i;
      if (row.close[i + 6] * 100 > row.close[i] * 95) continue;
      counts.down++;
      if (lastFall !== i - 1) counts.falls++;
      lastFall = i;
      const ratio = row.close[i + 6] / row.close[i];
      if (ratio < lowest) {
        lowest = ratio;
        counts.at = end(i, m);
      }
    }
    cache.set(phase, counts);
    return counts;
  }
  function locate(m, rows, s, mode, t, phase = "full") {
    const row = rows[s],
      c = row.close,
      n = c.length,
      span = interval(m) / m.width;
    const [lo, hi] = bounds(m, phase);
    if (mode === "loss" && !(m.rights?.tenure > 0)) return null;
    if (hi - lo <= span && mode !== "custom" && mode !== "plateau") return null;
    let idx = offset(t, m);
    if (mode === "trough") {
      if (phase === "full") idx = offset(m.stocks[s].trough, m) - span;
      else {
        let peak = c[lo],
          worst = Infinity,
          bottom = lo;
        for (let i = lo; i < hi; i++) {
          peak = Math.max(peak, c[i]);
          const dd = c[i] / peak - 1;
          if (dd < worst) {
            worst = dd;
            bottom = i;
          }
        }
        idx = Math.max(lo, bottom - span);
      }
    }
    if (mode === "plateau") idx = offset(Math.floor(m.calendar * 0.95) - 1, m);
    if (mode === "drop") {
      let best = Infinity;
      for (let i = lo; i + span < hi; i++) {
        const ret = c[i + span] / c[i] - 1;
        if (ret < best) {
          best = ret;
          idx = i;
        }
      }
    }
    if (mode === "burst") return clusters(m, row, phase)?.at ?? null;
    if (mode === "cluster") {
      if (!row.sellers_30 || m.width !== 5) return null;
      let best = -1;
      for (let i = lo; i + span < hi; i++) {
        if (row.sellers_30[i + span] < 5) continue;
        const active = sum(row.active, i + 1, i + span + 1);
        const fraction = sum(row.taken, i + 1, i + span + 1) / active;
        if (fraction > best) {
          best = fraction;
          idx = i;
        }
      }
      if (best < 0) return null;
    }
    if (Object.hasOwn(fields, mode)) {
      const v = row[fields[mode]];
      if (!v || !v.subarray(lo + 1, hi).some((x) => x > 0)) return null;
      let best = -1,
        value = sum(v, lo + 1, lo + span + 1);
      for (let i = lo; i + span < hi; i++) {
        if (i > lo) value += v[i + span] - v[i];
        if (value > best) {
          best = value;
          idx = i;
        }
      }
    }
    return end(clamp(idx, 0, n - span - 1), m);
  }

  function snapshot(m, rows, t) {
    const i = offset(t, m),
      j = i + interval(m) / m.width;
    return rows.map((r, s) => {
      const val = (k) => sum(r[k], i + 1, j + 1);
      const p0 = r.close[i],
        p1 = r.close[j],
        after = j + 200 / m.width;
      return {
        name: stocks[s],
        p0,
        p1,
        ret: p1 / p0 - 1,
        volume: val("volume"),
        active: val("active"),
        profitable: val("active_gain"),
        tagged: val("taken"),
        actors: r.sellers_30?.[j],
        trailing: val("trailing"),
        net: val("netTrend"),
        loss: m.rights?.tenure ? val("loss_hits") : null,
        grants: m.rights?.tenure ? val("grant_buys") : null,
        floor: val("net_floor_cents"),
        after: after < r.close.length ? r.close[after] : null,
        center0: r.center[i] / 1e5,
        center1: r.center[j] / 1e5,
        hold: r.rights_held?.[j],
      };
    });
  }

  function bars(m, rows, width, t, full) {
    requireOk(width % m.width === 0, "周期未对齐");
    const step = width / m.width;
    const count = Math.ceil(m.ticks / width);
    const anchor = clamp(Math.floor(t / width), 0, count - 1);
    const bins = full ? count : Math.min(count, 820);
    const from = full ? 0 : clamp(anchor - 350, 0, count - bins);
    const times = [],
      first = [];
    const out = rows.map(() => []);
    const limit = m.ticks / m.width;
    const peaks = Array(5).fill(0);
    for (let x = from; x < from + bins; x++) {
      const begin = x * step,
        stop = Math.min(limit, begin + step);
      const last = stop - 1;
      const basket = (rows[0].close[last] + rows[1].close[last] + rows[2].close[last] + rows[3].close[last]) / 4;
      times.push(end(last, m));
      first.push(begin * m.width);
      rows.forEach((r, s) => {
        let drawdown = 0;
        let lo = Infinity,
          hi = -Infinity;
        for (let i = begin; i < stop; i++) {
          lo = Math.min(lo, r.low[i]);
          hi = Math.max(hi, r.high[i]);
          if (full) {
            peaks[s] = Math.max(peaks[s], r.close[i]);
            drawdown = Math.min(drawdown, 100 * (r.close[i] / peaks[s] - 1));
          }
        }
        const o = r.open[begin],
          c = r.close[last],
          prev = begin ? r.close[begin - 1] : 1200;
        out[s].push({
          drawdown,
          relative: c / basket,
          o,
          c,
          prev,
          lo,
          hi,
          v: sum(r.volume, begin, stop),
          turn: sum(r.netTrend, begin, stop),
          center: r.center[last] / 1e5,
          shares: r.rights_held ? (100 * r.rights_held[last]) / m.stocks[s].float : null,
          active: sum(r.active, begin, stop),
          gain: sum(r.active_gain, begin, stop),
          tag: sum(r.taken, begin, stop),
          lost: m.rights?.tenure ? sum(r.loss_hits, begin, stop) : null,
        });
      });
    }
    const pos = anchor - from,
      visible = Math.min(106, bins);
    const start = clamp(pos - Math.floor(visible * 0.38), 0, bins - visible),
      stop = start + visible - 1;
    return {
      rows: out,
      spec: m,
      times,
      first,
      pos,
      from,
      width,
      full,
      start: full ? 0 : start,
      stop: full ? bins - 1 : stop,
    };
  }

  function range(g, info) {
    const n = g.times.length - 1;
    const one = info?.batch?.[0] || info;
    const a = one?.start == null ? g.start : Math.round((n * one.start) / 100);
    const b = one?.end == null ? g.stop : Math.round((n * one.end) / 100);
    return [clamp(a, 0, n), clamp(b, 0, n)];
  }

  function comparison(g, control) {
    if (!control) return null;
    const other = control.m;
    return control.rows.map((row) => g.times.map((t) => row.close[offset(t, other)] / 100));
  }

  function readout(g, s, i, side, other) {
    const a = g.rows[s][i],
      v = a.c - a.prev;
    const bits = [
      "<strong>" + stocks[s] + "　" + fmt(g.first[i]) + "–" + fmt(g.times[i]) + " 期</strong>",
      "开 " + price(a.o),
      "高 " + price(a.hi),
      "低 " + price(a.lo),
      "收 " + price(a.c),
      '<b class="' + rclass(v) + '">' + (v > 0 ? "+" : "") + price(v) + "　" + percent(v / a.prev, true) + "</b>",
      "量 " + fmt(a.v),
      "中心 " + a.center.toFixed(3),
    ];
    if (other) bits.push("对照收 " + other[s][i].toFixed(2));
    if (a.tag != null) bits.push("止盈 " + fmt(a.tag) + " 股");
    if (a.shares != null) bits.push("有权持股 " + a.shares.toFixed(2) + "%");
    if (side === "drawdown") bits.push("区间最深回撤 " + a.drawdown.toFixed(2) + "%");
    if (side === "relative") bits.push("四股均价的 " + a.relative.toFixed(3) + " 倍");
    if (side === "pressure") bits.push("主卖 " + fmt(a.active));
    if (side === "trend") bits.push("趋势净买 " + sign(a.turn));
    return bits.map((v) => "<span>" + v + "</span>").join("");
  }

  function plot(g, mode, height, t, focus, control = null) {
    const local = !g.full,
      priceView = mode === "price",
      n = g.times.length;
    const step = (height - 24) / 5,
      idx = clamp(Math.floor(t / g.width) - g.from, 0, n - 1);
    const tail = clamp(Math.floor((t + interval(g.spec)) / g.width) - g.from, 0, n - 1);
    const times = g.times.map(String);
    const option = {
      animation: false,
      backgroundColor: "transparent",
      textStyle: { fontFamily: "Segoe UI,Microsoft YaHei UI,sans-serif", fontSize: 11, color: colors.text },
      axisPointer: {
        link: [{ xAxisIndex: "all" }],
        lineStyle: { color: "#7f9397", width: 1, type: "dashed" },
        label: { show: false },
      },
      tooltip: { trigger: "axis", showContent: false, axisPointer: { type: "line", snap: true } },
      grid: [],
      xAxis: [],
      yAxis: [],
      series: [],
    };
    if (local)
      option.dataZoom = [
        {
          type: "inside",
          xAxisIndex: [0, 1, 2, 3, 4],
          filterMode: "filter",
          startValue: g.start,
          endValue: g.stop,
          minValueSpan: 12,
          zoomOnMouseWheel: true,
          preventDefaultMouseMove: true,
          throttle: 40,
        },
      ];
    g.rows.forEach((row, s) => {
      const grid = {
        left: priceView ? 49 : 45,
        right: 9,
        top: s * step + 9,
        height: step - 18,
        containLabel: false,
      };
      option.grid.push(grid);
      option.xAxis.push({
        type: "category",
        gridIndex: s,
        data: times,
        boundaryGap: true,
        axisLabel: {
          show: s === 4,
          hideOverlap: true,
          color: colors.text,
          formatter: (v) => (local ? fmt(Number(v)) : scale(Number(v))),
          fontSize: 10,
          margin: 11,
        },
        axisPointer: { show: true },
        axisTick: { show: false },
        axisLine: { show: false },
        splitLine: { show: false },
      });
      const zero = !priceView && ["volume", "tag", "pressure"].includes(mode);
      option.yAxis.push({
        type: "value",
        gridIndex: s,
        scale: !zero,
        min: zero ? 0 : undefined,
        splitNumber: 2,
        axisLabel: {
          fontSize: 10.5,
          margin: 6,
          hideOverlap: true,
          formatter: (x) =>
            ["shares", "drawdown"].includes(mode)
              ? +x.toFixed(1) + "%"
              : mode === "relative"
                ? +x.toFixed(3) + "×"
                : abbreviation(x),
        },
        axisTick: { show: false },
        axisLine: { show: false },
        splitLine: { show: true, lineStyle: { color: colors.line, type: "dashed", width: 0.8 } },
        axisPointer: { show: false },
      });
      const layer = { xAxisIndex: s, yAxisIndex: s, animation: false, emphasis: { disabled: true }, clip: true };
      const mark =
        idx === tail
          ? {
              markLine: {
                silent: true,
                symbol: "none",
                label: { show: false },
                lineStyle: { color: colors.gold, type: "dashed", width: 1.1 },
                data: [{ xAxis: idx }],
              },
            }
          : {
              markArea: {
                silent: true,
                itemStyle: { color: "rgba(233,178,77,.24)" },
                data: [[{ xAxis: idx }, { xAxis: tail }]],
              },
            };
      if (priceView) {
        option.series.push({
          ...layer,
          ...mark,
          type: "candlestick",
          barMinWidth: 0.45,
          barMaxWidth: 9,
          large: false,
          progressive: 0,
          name: stocks[s],
          itemStyle: {
            color: colors.red,
            color0: colors.green,
            borderColor: colors.red,
            borderColor0: colors.green,
            borderColorDoji: "#7b8d91",
            borderWidth: local ? 0.9 : 0.78,
          },
          data: row.map((q) => [q.o / 100, q.c / 100, q.lo / 100, q.hi / 100]),
        });
        if (control)
          option.series.push({
            ...layer,
            type: "line",
            data: control[s],
            name: "对照",
            showSymbol: false,
            silent: true,
            lineStyle: { width: 1.2, color: colors.blue, type: "dashed" },
          });
      } else if (["center", "shares", "drawdown", "relative"].includes(mode)) {
        const color = s === 4 ? "#107266" : s < 2 ? "#355d9a" : "#8064a8";
        option.series.push({
          ...layer,
          ...mark,
          type: "line",
          showSymbol: false,
          smooth: false,
          name: rates[mode][0],
          data: row.map((x) => x[mode]),
          lineStyle: { width: mode === "center" ? 1 : 1.2, color, opacity: 0.89 },
          areaStyle: ["center", "relative"].includes(mode) ? undefined : { color, opacity: 0.1, origin: "end" },
        });
      } else {
        const source = { volume: "v", trend: "turn", tag: "tag", pressure: "active" }[mode];
        option.series.push({
          ...layer,
          ...mark,
          type: "bar",
          barMaxWidth: 11,
          barMinWidth: 1,
          name: rates[mode][0],
          data: row.map((x) => x[source]),
          itemStyle: {
            color: ({ value }) =>
              mode === "trend"
                ? value >= 0
                  ? colors.red
                  : colors.green
                : mode === "tag"
                  ? "#b37a1d"
                  : mode === "pressure"
                    ? "#46629a"
                    : "#829ca8",
          },
        });
        if (mode === "pressure") {
          option.series.push({
            ...layer,
            type: "bar",
            name: "其中止盈",
            barGap: "-100%",
            barMinWidth: 1,
            barMaxWidth: 11,
            z: 5,
            silent: true,
            data: row.map((x) => x.tag),
            itemStyle: { color: "#dba23a" },
          });
        }
      }
    });
    return option;
  }

  function dataTable(m, s) {
    return m.stocks
      .map((v, i) => {
        const fact = [
          v.name,
          price(v.close),
          price(v.mark20),
          price(v.vwap),
          percent(v.maxDD),
          (v.endCenter / 1e5).toFixed(2),
          fmt(m.recipients),
          fmt(v.ever),
          fmt(v.changes),
          fmt(v.eligible),
          percent(v.eligible / v.float),
          v.income == null ? "—" : fmt(+(v.income / 100).toFixed(2)) + " 元",
        ];
        return (
          '<tr class="' +
          (i === s ? "chosen" : "") +
          '">' +
          fact.map((cell) => "<td>" + cell + "</td>").join("") +
          "</tr>"
        );
      })
      .join("");
  }
  function flowTable(rows, s) {
    return rows
      .map((v, i) => {
        const cells = [
          v.name,
          price(v.p0) + " → " + price(v.p1),
          percent(v.ret, true),
          fmt(v.volume),
          fmt(v.active),
          fmt(v.profitable),
          fmt(v.tagged),
          fmt(v.trailing),
          fmt(v.actors),
          v.active ? percent(v.tagged / v.active) : "—",
          sign(v.net),
          fmt(v.loss),
          fmt(v.grants),
          price(v.after),
        ];
        return (
          '<tr class="' +
          (i === s ? "chosen" : "") +
          '">' +
          cells.map((v, k) => '<td class="' + (k === 2 ? rclass(rows[i].ret) : "") + '">' + v + "</td>").join("") +
          "</tr>"
        );
      })
      .join("");
  }

  function describe(m, data) {
    const q = data;
    let p =
      q.name +
      " 从 " +
      price(q.p0) +
      " 元到 " +
      price(q.p1) +
      " 元，涨跌 " +
      percent(q.ret, true) +
      "。分红中心从 " +
      q.center0.toFixed(3) +
      " 变为 " +
      q.center1.toFixed(3) +
      "。";
    if (m.traced) {
      p += "主动卖出 " + fmt(q.active) + " 股，其中 " + fmt(q.profitable) + " 股按账户成本获利。";
      p += q.tagged
        ? "止盈规则实际卖出 " + fmt(q.tagged) + " 股，占主动卖出 " + percent(q.tagged / q.active) + "。"
        : "这个窗口没有明确触发止盈的成交。";
      if (q.actors != null)
        p +=
          "实际止盈 " +
          fmt(q.actors) +
          " 户，" +
          (q.actors >= 5 && q.tagged * 5 >= q.active ? "达到" : "未达到") +
          "集中止盈标准。";
      if (q.trailing != null)
        p += "其中持仓跟踪止盈 " + fmt(q.trailing) + " 股，趋势增仓止盈 " + fmt(q.tagged - q.trailing) + " 股。";
      if (q.tagged && q.floor != null) p += "按各自的止盈成本扣费后，成交收益合计至少 " + price(q.floor) + " 元。";
      if (q.loss != null)
        p += "最近 200 期失权户主动卖出 " + fmt(q.loss) + " 股，获权户主动买入 " + fmt(q.grants) + " 股。";
    } else p += "本局保留成交、分红和交易者净买卖。缺少逐笔止盈核对，相关栏留空。";
    return p;
  }

  function chronology(m, row, t, s) {
    const at = offset(t, m);
    let high = row.close[at],
      draw = 0;
    const results = [];
    for (let i = at + 1; i <= at + 6; i++) {
      const c = row.close[i],
        ret = c / row.close[i - 1] - 1;
      high = Math.max(high, c);
      draw = Math.min(draw, c / high - 1);
      const take = row.taken?.[i],
        active = row.active?.[i];
      const cells = [
        fmt(i * m.width) + "–" + fmt(end(i, m)),
        price(c),
        percent(ret, true),
        price(row.low[i]) + " / " + price(row.high[i]),
        fmt(row.volume[i]),
        fmt(active),
        fmt(row.active_gain?.[i]),
        fmt(take),
        fmt(row.sellers_5?.[i]),
        active ? percent(take / active) : "—",
        sign(row.netTrend[i]),
        fmt(m.rights?.tenure ? row.loss_hits?.[i] : null),
      ];
      results.push(
        "<tr>" +
          cells.map((v, k) => '<td class="' + (k === 2 ? rclass(ret) : "") + '">' + v + "</td>").join("") +
          "</tr>",
      );
    }
    return {
      body: results.join(""),
      title:
        stocks[s] +
        "　逐根看这 " +
        interval(m) +
        " 期 · 每根 " +
        m.width +
        " 期 · 区间内收盘最大回撤 " +
        percent(draw),
    };
  }

  function stageTable(m, focus, time) {
    const q = m.segments;
    if (!q) return "";
    const stages = q.times.slice(0, -1).map((start, i) => ({
      start,
      end: q.times[i + 1],
      a: q.knots[i],
      b: q.knots[i + 1],
      i,
    }));
    const titles = stages
      .map(
        ({ start, end, a, b }) =>
          "<th>" + scale(start) + "–" + scale(end) + "<br/><span>" + fmt(a) + " → " + fmt(b) + "</span></th>",
      )
      .join("");
    const lines = stocks
      .map((name, s) => {
        const cells = stages
          .map(({ start, end, i }) => {
            const a = q.vwap[i][s],
              b = q.vwap[i + 1][s],
              ret = b / a - 1;
            const hint =
              name + " " + scale(start) + "至" + scale(end) + "期均价 " + price(a) + " → " + price(b) + " 元";
            const current = s === focus && time >= start && time < end;
            const bg = ret > 0 ? "198,65,55" : "0,121,89";
            return (
              '<td><button data-stage="' +
              i +
              '" data-target="' +
              s +
              '" title="' +
              hint +
              '" aria-pressed="' +
              current +
              '" class="' +
              rclass(ret) +
              '" style="background:rgba(' +
              bg +
              "," +
              (0.024 + Math.min(0.146, Math.abs(ret) * 0.36)) +
              ')">' +
              percent(ret, true) +
              "</button></td>"
            );
          })
          .join("");
        return "<tr><td>" + name + "</td>" + cells + "</tr>";
      })
      .join("");
    return "<thead><tr><th>时段<br/>S5 中心</th>" + titles + "</tr></thead><tbody>" + lines + "</tbody>";
  }
  const library = {
    stageTable,
    chronology,
    contract,
    accessGaps,
    personal,
    unpack,
    locate,
    bounds,
    clusters,
    snapshot,
    bars,
    plot,
    comparison,
    readout,
    describe,
    range,
    flowTable,
    dataTable,
    interval,
    policyNames,
  };
  if (typeof module !== "undefined" && module.exports) module.exports = library;
  if (typeof document === "undefined") return;
  const el = (id) => document.getElementById(id);
  const query = (q) => document.querySelector(q);
  const all = (q) => [...document.querySelectorAll(q)];
  const unique = (values) => [...new Set(values)];
  const txt = (id, v) => (el(id).textContent = v);
  const setPressed = (b, yes) => b.setAttribute("aria-pressed", yes ? "true" : "false");
  const state = {
    m: null,
    rows: [],
    s: 4,
    t: 0,
    phase: "full",
    event: "drop",
    side: "center",
    width: 5,
    other: null,
  };
  state.id = null;
  state.desks = null;
  state.ownTick = null;
  const charts = {},
    grids = {},
    loading = new Map(),
    pending = new Map(),
    overlay = {};
  const markets = window.marketIndex?.markets || [];
  const byKey = new Map(markets.map((m) => [m.key, m]));
  const pName = (k) => policyNames[k] || k;
  const label = (m) => pName(m.policy) + " · " + m.multiple + " 倍";
  let serial = 0;
  window.marketTape = (key, h, b64, desks) => {
    if (pending.has(key)) {
      const { resolve } = pending.get(key);
      pending.delete(key);
      resolve([h, b64, desks]);
    }
  };
  function getData(m) {
    const k = m.key;
    if (loading.has(k)) return loading.get(k);
    if (pending.has(k)) return pending.get(k).promise;
    const promise = new Promise((resolve, reject) => {
      if (window.preloaded?.[k]) {
        resolve(window.preloaded[k]);
        return;
      }
      pending.set(k, { resolve, reject });
      const script = document.createElement("script");
      script.src = "market/tape-" + k + ".js";
      script.onerror = () => {
        pending.delete(k);
        reject(new Error("本地行情文件未找到，请将 market 目录与页面放在一起。"));
      };
      script.onload = () => {
        script.remove();
        if (pending.has(k)) {
          pending.delete(k);
          reject(new Error("行情文件没有完整载入。"));
        }
      };
      document.head.appendChild(script);
    })
      .then(async ([h, b64, desks]) => ({ m, rows: await unpack(m, h, b64), desks: await personal(m, desks) }))
      .catch((err) => {
        loading.delete(k);
        throw err;
      });
    if (pending.has(k)) pending.get(k).promise = promise;
    loading.set(k, promise);
    while (loading.size > 3) loading.delete(loading.keys().next().value);
    return promise;
  }
  function select(id, items, desired) {
    const node = el(id);
    node.replaceChildren(...items.map(([value, title]) => new Option(title, String(value))));
    node.value = String(desired);
    if (node.selectedIndex < 0) node.selectedIndex = 0;
    return node.value;
  }
  function options(prefer, reference) {
    const ticks = +select(
      "ticks",
      unique(markets.map((m) => m.ticks)).map((t) => [t, scale(t) + " 期"]),
      prefer.ticks,
    );
    const duration = markets.filter((m) => m.ticks === ticks);
    const seed = +select(
      "seed",
      unique(duration.map((m) => m.seed)).map((t) => [t, String(t)]),
      prefer.seed,
    );
    const worlds = duration.filter((m) => m.seed === seed);
    const sort = (k) => Object.keys(policyNames).indexOf(k);
    const choices = unique(worlds.map((m) => m.policy)).sort((a, b) => sort(a) - sort(b));
    const policy = select(
      "policy",
      choices.map((k) => [k, pName(k)]),
      prefer.policy,
    );
    const applicable = worlds.filter((m) => m.policy === policy);
    const multiple = +select(
      "multiple",
      applicable.map((m) => [m.multiple, m.multiple + " 倍"]),
      prefer.multiple,
    );
    const m = applicable.find((v) => v.multiple === multiple);
    const other = worlds
      .filter((v) => v.key !== m.key)
      .sort((a, b) => {
        const rank = (v) =>
          v.policy === policy
            ? 0
            : (policy === "waves" && v.policy === "rolling") || (policy === "swing" && v.policy === "trailing")
              ? v.multiple === 1
                ? 1
                : 2
              : 3;
        return rank(a) - rank(b) || sort(a.policy) - sort(b.policy);
      });
    select("compare", [["", "不叠加"], ...other.map((v) => [v.key, label(v)])], reference);
    return m;
  }

  function writeHash() {
    const { m, t, s, event, side, width, other } = state;
    const hash = new URLSearchParams({ market: m.key, stock: stocks[s], event, t, side, width });
    if (state.phase !== "full") hash.set("phase", state.phase);
    if (other) hash.set("compare", other.m.key);
    if (state.desks) {
      hash.set("id", state.id);
      if (state.ownTick != null) hash.set("own", state.ownTick);
    }
    try {
      history.replaceState(null, "", "#" + hash.toString());
    } catch {}
  }

  function pickMode(id) {
    query(".stage").dataset.mode = id;
    for (const b of all(".mobile button")) setPressed(b, b.dataset.mode === id);
  }
  function jump(mode, t = state.t, s = state.s, automatic = false, preferredSide = null) {
    const a = state;
    if (!a.m) return;
    for (const opt of el("phase").options) {
      const [lo, hi] = bounds(a.m, opt.value);
      opt.disabled = hi - lo <= interval(a.m) / a.m.width;
      opt.title = opt.disabled ? "当前精度不足" : fmt(lo * a.m.width) + "–" + fmt(hi * a.m.width - 1) + " 期";
      if (opt.value === "lift") opt.textContent = a.m.multiple > 1 ? "增长窗口（10%–90%）" : "同期对照（10%–90%）";
    }
    if (el("phase").selectedOptions[0]?.disabled) a.phase = el("phase").value = "full";
    let at = locate(a.m, a.rows, s, mode, t, a.phase);
    if (at === null) {
      if (automatic) {
        mode = "drop";
        at = locate(a.m, a.rows, s, mode, t, a.phase);
      } else {
        txt("state", "这个股票没有对应记录");
        return;
      }
    }
    a.s = s;
    a.t = at;
    a.ownTick = null;
    a.event = mode;
    if (["gain", "profit", "drop", "loss", "trail", "cluster", "burst"].includes(mode)) {
      a.width = a.m.width;
      el("bar").value = String(a.width);
    }
    if (preferredSide) a.side = preferredSide;
    else if (mode === "profit" || mode === "trail") a.side = "tag";
    else if (mode === "gain" || mode === "loss" || mode === "cluster" || mode === "burst") a.side = "pressure";
    draw();
  }
  function showError(e) {
    txt("problem", e.message || String(e));
    el("problem").hidden = false;
    txt("state", "请核对文件");
  }
  async function load(m, mode, t, s, width, side) {
    const request = ++serial;
    txt("state", "读取 " + m.key + "…");
    el("problem").hidden = true;
    const ref = byKey.get(el("compare").value);
    try {
      const [primary, other] = await Promise.all([getData(m), ref ? getData(ref) : null]);
      if (request !== serial) return;
      state.m = m;
      state.rows = primary.rows;
      state.desks = primary.desks;
      if (state.desks && (state.id == null || state.id >= state.desks[0].length)) {
        state.id = state.desks[0].findIndex((r) => r[0] >= 0 && r[0] & 16);
        if (state.id < 0) state.id = 0;
      }
      state.other = other;
      state.s = s;
      const duration = [5, 10, 25, 50, 100, 250, 500, 1000, 1500, 3000, 6000].filter(
        (w) => w % m.width === 0 && w * 20 <= m.ticks,
      );
      state.width = +select(
        "bar",
        duration.map((w) => [w, fmt(w) + " 期"]),
        width,
      );
      const allowed = (k) => !["pressure", "tag", "shares"].includes(k) || m.traced;
      const requestedSide = allowed(side) && Object.hasOwn(rates, side) ? side : null;
      state.side = requestedSide || "center";
      for (const opt of el("side").options) opt.disabled = !allowed(opt.value);
      el("at").max = m.ticks - interval(m) - 1;
      txt("scope", markets.length + " 局　/　" + markets.length * 5 + " 条单股路径　/　离线");
      txt(
        "headline",
        "S1 与 S2 同持奖励，S3 与 S4 同持扣减。S5 独立，" +
          (m.multiple === 10 &&
          ["waves", "swing", "draw", "selection", "inflow", "withdraw90", "refund100", "both90"].includes(m.policy)
            ? "长期分红经历两段横盘和两次回落，最终到十倍。"
            : m.multiple === 10
              ? "分红中心升至十倍。"
              : "分红中心回到开局水平。"),
      );
      txt("state", fmt(m.ticks) + " 期　·　最细 " + m.width + " 期");
      jump(mode, t, s, true, requestedSide);
      if (width && duration.includes(width) && state.width !== width) {
        state.width = width;
        el("bar").value = String(width);
        draw();
      }
    } catch (e) {
      if (request === serial) showError(e);
    }
  }

  function sideInterval() {
    return ["center", "shares", "drawdown", "relative"].includes(state.side);
  }
  function cursor(id, s, i) {
    const g = grids[id];
    if (!g?.rows[s]?.[i]) return;
    el("cursor").innerHTML = readout(g, s, i, id === "extra" ? state.side : "price", overlay[id]);
  }
  function track(id, chart) {
    chart.getZr().on("click", (e) => {
      const g = grids[id];
      if (!g) return;
      for (let s = 0; s < 5; s++) {
        const pt = [e.offsetX, e.offsetY];
        if (!chart.containPixel({ gridIndex: s }, pt)) continue;
        const x = clamp(Math.round(chart.convertFromPixel({ xAxisIndex: s }, pt[0])), 0, g.times.length - 1);
        jump("custom", g.times[x], s);
        break;
      }
    });
    chart.getZr().on("mousemove", (e) => {
      const g = grids[id];
      if (!g) return;
      const s = clamp(Math.floor(e.offsetY / ((chart.getHeight() - 24) / 5)), 0, 4);
      if (!chart.containPixel({ gridIndex: s }, [e.offsetX, e.offsetY])) return;
      const x = Math.round(chart.convertFromPixel({ xAxisIndex: s }, e.offsetX));
      cursor(id, s, x);
    });
    chart.getZr().on("globalout", () => {
      if (grids.detail) cursor("detail", state.s, grids.detail.pos);
    });
    chart.on("datazoom", (event) => {
      const g = grids[id];
      if (!g || g.full) return;
      const [left, right] = range(g, event);
      txt("range", fmt(g.first[left]) + "–" + fmt(g.times[right]));
      const sibling = id === "extra" ? "detail" : "extra";
      if (charts[sibling] && grids[sibling] === g) {
        charts[sibling].dispatchAction({ type: "dataZoom", startValue: left, endValue: right }, { silent: true });
      }
    });
  }
  function renderChart(id, g, mode) {
    const node = el(id);
    grids[id] = g;
    overlay[id] =
      mode === "price" && (!state.other || g.width % state.other.m.width === 0)
        ? comparison(g, state.other)
        : null;
    if (!node.clientWidth || !node.clientHeight) return;
    let chart = charts[id];
    if (!chart) {
      chart = charts[id] = echarts.init(node, null, { renderer: "canvas" });
      track(id, chart);
    }
    if (chart.getWidth() !== node.clientWidth || chart.getHeight() !== node.clientHeight)
      chart.resize({ silent: true });
    chart.setOption(plot(g, mode, chart.getHeight(), state.t, state.s, overlay[id]), {
      notMerge: true,
      lazyUpdate: false,
      silent: true,
    });
  }
  function drawCharts() {
    const { m, rows, t, width, side } = state;
    if (!m) return;
    const step = Math.max(m.width, Math.ceil(m.ticks / 400 / m.width) * m.width);
    const wide = bars(m, rows, step, t, true);
    const fine = bars(m, rows, width, t, false);
    const extra = sideInterval()
      ? bars(m, rows, Math.max(m.width, Math.ceil(m.ticks / 2400 / m.width) * m.width), t, true)
      : fine;
    renderChart("path", wide, "price");
    renderChart("detail", fine, "price");
    renderChart("extra", extra, side);
    txt("width", "每根 " + fmt(step) + " 期");
    txt("right", rates[side][0]);
    txt("unit", rates[side][1]);
    txt("range", fmt(fine.first[fine.start]) + "–" + fmt(fine.times[fine.stop]));
    cursor("detail", state.s, fine.pos);
  }
  function jumpAccount(t, s) {
    jump("custom", t, s);
    state.ownTick = t;
    drawAccount();
    writeHash();
  }
  function drawAccount() {
    const { desks, m, id, s } = state;
    el("personal").hidden = !desks;
    if (!desks) return;
    const t = state.ownTick ?? state.t,
      mask = desks[0][id][0];
    el("desk").max = desks[0].length - 1;
    el("desk").value = id;
    const role = mask === -2 ? "研究席位" : mask === -1 ? "纯交易户" : "分红候选户";
    txt("deskTag", role + "　/　第 " + fmt(t) + " 期 · " + stocks[s]);
    const pct = (x) => ((100 * x) / m.ticks).toFixed(5);
    const data = stocks.map((_, i) => contract(desks, id, i, t, m.ticks));
    el("allOff").hidden = mask < 0;
    if (mask >= 0) {
      const { missing, losses } = accessGaps(data, m.ticks);
      const first = losses[0];
      const n = data.filter((q) => q.active).length;
      txt(
        "access",
        "当期有 " +
          n +
          " 只股票可领分红　·　全程有 " +
          fmt(missing) +
          " 期五股均无资格　·　全部失权 " +
          losses.length +
          " 次",
      );
      const loss = el("lostAll"),
        back = el("backIn");
      loss.disabled = !first;
      back.disabled = first?.gained == null;
      loss.textContent = "首次全部失权" + (first ? " · 第 " + fmt(first.start) + " 期" : "");
      back.textContent =
        "再次获权" + (!back.disabled ? " · 第 " + fmt(first.end) + " 期 · " + stocks[first.gained] : "");
      loss.onclick = () => {
        if (first) jumpAccount(first.start, first.lost);
      };
      back.onclick = () => {
        if (first?.gained != null) jumpAccount(first.end, first.gained);
      };
    }
    const change = (e) => (e ? fmt(e.time) + " 期" + (e.active ? "获得" : "失去") : "—");
    el("strips").innerHTML = data
      .map((q) => {
        const filling = q.bands
          .map(
            ([a, b]) =>
              '<rect x="' + pct(a) + '%" width="' + pct(b - a) + '%" height="100%" rx="1" fill="#298577" />',
          )
          .join("");
        const mark =
          '<line x1="' + pct(t) + '%" x2="' + pct(t) + '%" y1="0" y2="100%" stroke="#ffad24" stroke-width="2"/>';
        return (
          '<tr class="' +
          (q.s === s ? "chosen" : "") +
          '"><td>' +
          stocks[q.s] +
          "</td><td>" +
          (q.active ? "有资格" : "无资格") +
          '</td><td class="timeline"><button data-s="' +
          q.s +
          '" aria-label="定位到' +
          stocks[q.s] +
          '资格历史"><svg height="18" width="100%" aria-hidden="true">' +
          filling +
          mark +
          "</svg></button></td><td>" +
          fmt(q.count) +
          "</td><td>" +
          change(q.prev) +
          "</td><td>" +
          change(q.next) +
          "</td><td>" +
          fmt(q.duration) +
          "</td><td>" +
          fmt(q.closing) +
          "</td><td>" +
          fmt(+(q.paid / 100).toFixed(2)) +
          " 元</td></tr>"
        );
      })
      .join("");
    const current = data[s];
    for (const k of ["prev", "next"]) {
      const btn = el("desk" + k);
      const target =
        k === "prev" && current.prev?.time === t ? contract(desks, id, s, t - 1, m.ticks).prev : current[k];
      btn.disabled = !target;
      btn.textContent = (k === "prev" ? "上次变动" : "下次变动") + (target ? " · " + change(target) : "");
      btn.onclick = () => {
        if (target) jumpAccount(target.time, s);
      };
    }
  }
  function bindAccounts() {
    el("desk").onchange = () => {
      if (!state.desks) return;
      state.id = clamp(Math.floor(Number(el("desk").value) || 0), 0, state.desks[0].length - 1);
      drawAccount();
      writeHash();
    };
    el("desk").onkeydown = (e) => {
      if (e.key === "Enter") el("desk").blur();
    };
    for (const b of all("[data-pool]"))
      b.onclick = () => {
        if (!state.desks) return;
        const rows = state.desks[0];
        for (let j = 1; j <= rows.length; j++) {
          const i = (state.id + j) % rows.length;
          if (b.dataset.pool === "private" ? rows[i][0] >= 0 : rows[i][0] === -1) {
            state.id = i;
            drawAccount();
            writeHash();
            return;
          }
        }
      };
    el("strips").onclick = (e) => {
      const b = e.target.closest("button[data-s]");
      if (!b) return;
      const rect = b.getBoundingClientRect(),
        s = Number(b.dataset.s);
      const t = e.detail
        ? clamp(Math.floor(((e.clientX - rect.left) * state.m.ticks) / rect.width), 0, state.m.ticks - 1)
        : state.t;
      jumpAccount(t, s);
    };
  }
  function draw() {
    const { m, rows, t, s, event, other, side } = state;
    const point = snapshot(m, rows, t);
    const span = interval(m);
    el("labels").innerHTML = m.stocks
      .map(
        (q, i) =>
          '<button data-stock="' +
          i +
          '" aria-pressed="' +
          (i === s) +
          '"><b>' +
          stocks[i] +
          "</b><small>" +
          ["与 S2 同持 +", "与 S1 同持 +", "与 S4 同持 −", "与 S3 同持 −", "独立 · " + m.multiple + " 倍"][i] +
          '</small><span class="end">' +
          price(q.close) +
          '</span><span class="' +
          rclass(point[i].ret) +
          '">' +
          percent(point[i].ret, true) +
          "</span></button>",
      )
      .join("");
    el("at").value = t;
    el("side").value = side;
    el("against").hidden = !other;
    txt("against", other ? "对照收盘" : "");
    txt("spans", fmt(span) + " 期，左栏百分比为区间涨跌");
    for (const b of all("#focus button")) setPressed(b, +b.dataset.stock === s);
    const [lo, hi] = bounds(m, state.phase);
    const stats = clusters(m, rows[s], state.phase);
    for (const b of all("#events button")) {
      const k = b.dataset.e,
        field = fields[k];
      const enabled =
        (!field || rows[s][field]?.subarray(lo + 1, hi).some((x) => x > 0)) &&
        (k !== "loss" || m.rights?.tenure > 0) &&
        (k !== "burst" || stats?.at != null) &&
        (k !== "cluster" || rows[s].sellers_30?.subarray(lo + 6, hi).some((v) => v >= 5));
      if (k === "trail") b.hidden = !rows[s].trailing;
      b.disabled = !enabled;
      b.title = enabled ? "定位 " + stocks[s] + " 的" + events[k] : "这个阶段无相应记录";
      setPressed(b, k === event);
    }
    const prefix =
      event === "custom" || event === "plateau" || state.phase === "full"
        ? ""
        : el("phase").selectedOptions[0].textContent + " · ";
    txt("eventTitle", stocks[s] + "　" + prefix + events[event] + "　·　" + fmt(t) + "–" + fmt(t + span) + " 期");
    const note = stats
      ? el("phase").selectedOptions[0].textContent +
        " · 集中止盈 " +
        fmt(stats.groups) +
        " 段 · 同时跌 ≥5% " +
        fmt(stats.falls) +
        " 段"
      : "未追踪逐笔止盈";
    txt("eventNote", "窗口 " + span + " 期　/　" + note);
    txt("interpretation", describe(m, point[s]));
    query("#episode tbody").innerHTML = flowTable(point, s);
    const sequence = chronology(m, rows[s], t, s);
    el("inside").hidden = false;
    txt("insideHead", sequence.title);
    el("insideBody").innerHTML = sequence.body;
    query("#rights tbody").innerHTML = dataTable(m, s);
    txt("rightsTag", "场内现金为开局的 " + (m.cash / m.initial_cash).toFixed(2) + " 倍");
    const d = m.rights?.tenure;
    let sentence = fmt(m.earners + m.public) + " 名普通账户中，" + fmt(m.public) + " 名始终只交易。";
    if (m.rights)
      sentence +=
        "其余 " +
        fmt(m.earners) +
        " 名按股分配，单股每期有 " +
        fmt(m.recipients) +
        " 名有资格。" +
        (d ? "平均每段资格约 " + fmt(d) + " 期，五股共交接 " + fmt(m.switches) + " 次。" : "名单自开局固定。");
    else sentence += "其余 " + fmt(m.earners) + " 名同时拥有五股资格。";
    sentence += "另有 " + m.research + " 个研究席位，均不领分红。";
    txt("eligibility", sentence);
    txt("identity", "开局 " + m.seed + "　/　" + label(m));
    el("stages").hidden = !m.segments;
    el("pathTable").innerHTML = stageTable(m, s, t);
    drawAccount();
    txt(
      "quality",
      "市场 " +
        m.key +
        "。原始数据每 5 期汇总一次，当前文件最细每 " +
        m.width +
        " 期一根。" +
        (m.width > 5 ? "本文件使用合并行情，最大回撤和末段均价仍按原始 5 期成交计算。" : "") +
        (other && state.width % other.m.width !== 0 ? "对照周期不能整除局部周期，局部图暂不叠加。" : "") +
        " 当前行情来源为 bars.json，SHA-256 为 " +
        m.hash +
        "。",
    );
    if (other && state.width % other.m.width !== 0)
      txt("state", "局部图叠加对照请用 " + other.m.width + " 期的整数倍");
    else txt("state", fmt(m.ticks) + " 期　·　最细 " + m.width + " 期");
    drawCharts();
    writeHash();
  }
  function move(dir) {
    const now = state;
    if (!now.m) return;
    jump("custom", now.t + dir * now.width);
  }
  function boot() {
    requireOk(markets.length && window.marketIndex.version === 1, "缺少当前版本的行情索引。");
    requireOk(window.echarts, "请检查本地 ECharts 文件。");
    const params = new URLSearchParams(location.hash.slice(1));
    if (/^\d+$/.test(params.get("id") || "")) state.id = Number(params.get("id"));
    if (Array.from(el("phase").options).some((q) => q.value === params.get("phase")))
      state.phase = el("phase").value = params.get("phase");
    el("phase").onchange = () => {
      state.phase = el("phase").value;
      if (state.m)
        jump(["custom", "plateau"].includes(state.event) ? "drop" : state.event, state.t, state.s, true);
    };
    bindAccounts();
    const requested =
      byKey.get(params.get("market")) ||
      byKey.get("rolling-10x-601501") ||
      byKey.get("baseline-10x-601501") ||
      markets[0];
    const stock = stocks.indexOf(params.get("stock"));
    const mode = params.get("event") || (params.has("t") ? "custom" : "drop");
    const first = options(requested, params.get("compare"));
    const focus = el("focus");
    focus.innerHTML = stocks.map((k, i) => '<button data-stock="' + i + '">' + k + "</button>").join("");
    el("focus").onclick = el("labels").onclick = (e) => {
      const b = e.target.closest("button");
      if (b && state.m) jump(state.event, state.t, Number(b.dataset.stock), true);
    };
    el("pathTable").onclick = (e) => {
      const b = e.target.closest("button[data-stage]");
      if (!b || !state.m?.segments) return;
      const time = state.m.segments.times[+b.dataset.stage];
      state.width = 1000;
      el("bar").value = String(state.width);
      state.side = "center";
      if (innerWidth <= 820) pickMode("detail");
      jump("custom", time + 30000, +b.dataset.target);
      query(".stage").scrollIntoView({ block: "start" });
    };
    el("events").onclick = (e) => {
      const b = e.target.closest("button");
      if (b && !b.disabled && state.m) jump(b.dataset.e);
    };
    for (const id of ["ticks", "seed", "policy", "multiple", "compare"])
      el(id).onchange = () => {
        const target = options(
          {
            ticks: +el("ticks").value,
            seed: +el("seed").value,
            policy: el("policy").value,
            multiple: +el("multiple").value,
          },
          el("compare").value,
        );
        const mode = ["ticks", "seed", "compare"].includes(id) ? state.event : "custom";
        load(target, mode, clamp(state.t, 0, target.ticks - 1), state.s, state.width, state.side);
      };
    el("bar").onchange = () => {
      if (!state.m) return;
      state.width = +el("bar").value;
      draw();
    };
    el("side").onchange = () => {
      if (!state.m) return;
      state.side = el("side").value;
      if (innerWidth <= 820) pickMode("extra");
      draw();
    };
    el("at").onchange = () => {
      if (state.m) jump("custom", +el("at").value);
    };
    el("at").onkeydown = (e) => {
      if (e.key === "Enter") el("at").blur();
    };
    el("prev").onclick = () => move(-50);
    el("next").onclick = () => move(50);
    document.addEventListener("keydown", (e) => {
      if (/^(SELECT|INPUT|TEXTAREA)$/.test(e.target.tagName) || e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
        e.preventDefault();
        move((e.key === "ArrowLeft" ? -1 : 1) * (e.shiftKey ? 50 : 1));
      }
    });
    for (const b of all(".mobile button"))
      b.onclick = () => {
        pickMode(b.dataset.mode);
        drawCharts();
      };
    let timer = null;
    const resize = () => {
      clearTimeout(timer);
      timer = setTimeout(drawCharts, 110);
    };
    window.addEventListener("resize", resize);
    if (typeof ResizeObserver !== "undefined") new ResizeObserver(resize).observe(query(".board"));
    load(
      first,
      Object.hasOwn(events, mode) ? mode : "drop",
      Number(params.get("t")) || 0,
      stock < 0 ? 4 : stock,
      params.has("width") ? Number(params.get("width")) : null,
      params.get("side"),
    ).then(() => {
      if (state.desks && state.m?.key === first.key && /^\d+$/.test(params.get("own") || "")) {
        state.ownTick = clamp(Number(params.get("own")), 0, state.m.ticks - 1);
        drawAccount();
        writeHash();
      }
    });
  }
  try {
    boot();
  } catch (e) {
    showError(e);
  }
})();
