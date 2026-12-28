"use strict";

const chartColors = ["#bc9dff", "#62d8c5", "#f4bc69"];
const flowNames = {
  net: ["轮动", "三家"],
  funds: ["潮汐", "北辰", "回澜"],
  aggressive: ["主动买卖差"],
  direct: ["轮动→三家", "三家→轮动"],
  none: [],
};
const number = (n) => (n == null ? "—" : n.toLocaleString("zh-CN"));
const price = (n) => (n == null ? "—" : (n / 100).toFixed(2));
const sign = (n, k = 0) => (n == null ? "—" : (n > 0 ? "+" : "") + (k ? n.toFixed(k) : number(n)));
const tone = (n) => (n > 0 ? "#ff7478" : n < 0 ? "#3fd0be" : "#94adc8");
const direction = (n) => (n > 0 ? "up" : n < 0 ? "dn" : "muted");
const periodName = (g, w) => (w === g.opened ? "日线" : w + " tick");

// The only ECharts-specific layer. Each instance owns its zoom and its
// viewport; temporal alignment is handled by the shared replay clock.
class CandlePanel {
  constructor(parent, index, width, handlers) {
    this.index = index;
    this.width = width;
    this.handlers = handlers;
    this.reset();
    const fragment = document.getElementById("panel").content.cloneNode(true);
    this.el = fragment.querySelector("article");
    const find = (name) => this.el.querySelector("." + name);
    this.host = find("plot");
    this.sel = find("period");
    this.sel.setAttribute("aria-label", "图 " + (index + 1) + " 周期");
    this.stamp = find("asof");
    this.warm = find("warm");
    this.readout = find("read");
    this.legends = find("indicators");
    this.name = find("stock");
    this.sel.onchange = () => {
      this.width = Number(this.sel.value);
      this.reset();
      handlers.select(index);
    };
    find("max").onclick = () => handlers.expand(index);
    this.el.addEventListener("pointerdown", () => handlers.activate(index));
    parent.appendChild(fragment);
  }
  reset() {
    this.span = 76;
    this.shift = 0;
  }
  configure(g, widths, stock) {
    this.name.textContent = stock;
    this.sel.replaceChildren();
    for (const w of widths) this.sel.add(new Option(periodName(g, w), String(w)));
    this.sel.value = String(this.width);
  }
  init() {
    const chart = (this.ec = echarts.init(this.host, null, { renderer: "canvas" }));
    chart.on("updateAxisPointer", (e) => {
      if (this.syncing) return;
      const k = e.axesInfo?.find((a) => a.axisDim === "x")?.value;
      if (Number.isInteger(k) && this.window[k]) this.handlers.hover(this, this.window[k][0]);
    });
    chart.getZr().on("globalout", () => this.handlers.hover(null));
    chart.getZr().on("click", (e) => {
      const xy = [e.offsetX, e.offsetY];
      if (!this.window.length || !chart.containPixel({ gridIndex: 0 }, xy)) return;
      const k = chart.convertFromPixel({ xAxisIndex: 0 }, xy[0]);
      if (this.window[k]) this.handlers.seek(this.window[k][0]);
    });
    chart.on("datazoom", (event) => {
      const z = event.batch?.[0] || event;
      const index = (p) => Math.round((p * (this.window.length - 1)) / 100);
      const start = z.startValue ?? index(z.start),
        end = z.endValue ?? index(z.end);
      if (!Number.isFinite(start) || !Number.isFinite(end)) return;
      this.span = end - start + 1;
      this.shift = this.last - this.offset - end;
      // Re-centre the bounded ECharts buffer as the user pans through a long run.
      if (
        (start < 15 && this.offset > 0) ||
        (end > this.window.length - 16 && this.offset + this.window.length <= this.last)
      )
        this.handlers.redraw();
    });
  }
  showTime(t, origin) {
    if (!this.ec || this.el.hidden) return;
    const outside = this.width === 1 && !Replay.covers(this.game.book, t);
    const i = outside ? -1 : Math.min(this.last, Replay.lastIndex(this.data.rows, t));
    this.read(i);
    if (origin === this) return;
    this.syncing = true;
    try {
      const local = i - this.offset;
      const inside =
        local >= 0 &&
        local < this.window.length &&
        i >= this.last - this.shift - this.span + 1 &&
        i <= this.last - this.shift;
      this.ec.dispatchAction(
        origin && inside ? { type: "showTip", seriesIndex: 0, dataIndex: local } : { type: "hideTip" },
        { silent: true },
      );
    } finally {
      this.syncing = false;
    }
  }
  read(i) {
    const r = this.data.rows[i];
    const s = this.state,
      g = this.game;
    this.warm.textContent = "";
    if (!r) {
      this.stamp.textContent = "尚无收线";
      this.readout.innerHTML =
        '<div class="pricerow"><span class="price muted">—</span></div><div class="ohlc">等待首根已收的成交 K 线</div>';
      this.legends.replaceChildren();
      return;
    }
    const size = Replay.interval(g, r[0], this.width).size;
    const prev = i ? this.data.rows[i - 1][4] : this.data.prior;
    const diff = prev == null ? null : r[4] - prev;
    const delta = prev ? sign(diff / 100, 2) + " (" + sign((diff * 100) / prev, 2) + "%)" : "—";
    const field = (tag, v) => "<span><i>" + tag + '</i><b class="nums">' + v + "</b></span>";
    const note = [];
    if (size < this.width) note.push("短柱 " + size);
    if (s.macd && this.data.skipped + i + 1 < s.preset[1] * 3) note.push("预热");
    this.warm.textContent = note.join(" · ");
    this.stamp.textContent = "T" + r[0] + " 止";
    this.readout.innerHTML =
      '<div class="pricerow"><span class="closekey">收</span><span class="price ' +
      direction(diff) +
      '">' +
      price(r[4]) +
      '</span><span class="chg nums ' +
      direction(diff) +
      '">' +
      delta +
      '</span><span class="vl">' +
      number(r[6]) +
      ' 笔</span></div><div class="ohlc">' +
      field("开", price(r[1])) +
      field("高", price(r[2])) +
      field("低", price(r[3])) +
      field("量", number(r[5])) +
      "</div>";
    const lines = [];
    if (s.ma)
      lines.push(
        '<span class="dif">MA5 ' + price(r[17]) + '</span><span class="dea">MA20 ' + price(r[18]) + "</span>",
      );
    if (s.macd) {
      const a = s.signal;
      lines.push(
        '<span class="dif">DIF ' +
          r[a].toFixed(2) +
          '</span><span class="dea">DEA ' +
          r[a + 1].toFixed(2) +
          '</span><span class="' +
          direction(r[a + 2]) +
          '">柱 ' +
          r[a + 2].toFixed(2) +
          '</span><span class="u">分</span>',
      );
    }
    if (s.flow !== "none") {
      const values = Replay.flow(s.flow, r, this.detail.get(r[0]));
      lines.push(
        flowNames[s.flow]
          .map(
            (tag, j) =>
              '<span class="legend flow' +
              j +
              '">' +
              tag +
              " " +
              (s.flow === "direct" ? number(values[j]) : sign(values[j])) +
              "</span>",
          )
          .join("") + '<span class="u">股</span>',
      );
    }
    this.legends.innerHTML = lines.map((l) => '<div class="macdrow">' + l + "</div>").join("");
  }
  paint(g, s, data, detail) {
    if (this.el.hidden) return;
    this.game = g;
    this.state = s;
    this.data = data;
    this.detail = detail;
    this.sel.value = String(this.width);
    if (!this.ec) this.init();
    const chart = this.ec;
    if (chart.getWidth() !== this.host.clientWidth || chart.getHeight() !== this.host.clientHeight)
      chart.resize({ silent: true });
    const outside = this.width === 1 && !Replay.covers(g.book, s.t);
    const last = (this.last = outside ? -1 : Replay.lastIndex(data.rows, s.t));
    this.shift = Replay.clamp(this.shift, 0, Math.max(0, last));
    // MACD and MA are calculated on the entire prefix before this display crop.
    const right = last - this.shift;
    this.offset = Math.max(0, Math.min(right - 640, last - 959));
    const rows = (this.window = data.rows.slice(this.offset, Math.min(this.offset + 960, last + 1)));
    this.read(last);
    if (last < 0) {
      chart.clear();
      chart.setOption({
        title: {
          text: outside ? "当前时刻无逐笔覆盖" : "当前时刻没有已收线",
          subtext: outside ? "可切换周期或前往逐笔窗口" : "推进回放或选择其他周期",
          left: "center",
          top: "40%",
          textStyle: { fontSize: 14, color: "#a8b8cc" },
          subtextStyle: { color: "#8293a9" },
        },
      });
      return;
    }
    chart.setOption(this.options(chart.getHeight(), right - this.offset), { notMerge: true, silent: true });
  }

  options(height, right) {
    const rows = this.window,
      s = this.state,
      g = this.game;
    const grid = [],
      xAxis = [],
      yAxis = [],
      series = [],
      graphic = [];
    const flow = s.flow !== "none";
    const gap = 23;
    const remaining = height - 40 - gap * (Number(s.volume) + Number(s.macd) + Number(flow));
    const volH = s.volume ? remaining * 0.145 : 0,
      oscH = s.macd ? remaining * 0.235 : 0,
      flowH = flow ? remaining * 0.195 : 0;
    const labels = rows.map((r) => String(r[0]));
    const small = { fontSize: 10, color: "#90a3bc", fontFamily: "Consolas, monospace" };
    let top = 14;
    const axis = (name, h, main = false) => {
      const id = grid.length,
        bottom = top + h;
      grid.push({ top, height: h, left: 13, right: 54 });
      if (name)
        graphic.push({
          type: "text",
          left: 13,
          top: top - 18,
          silent: true,
          style: { text: name, fill: "#9aadc6", font: '11px "Microsoft YaHei UI",sans-serif' },
        });
      top = bottom + gap;
      xAxis.push({
        gridIndex: id,
        type: "category",
        data: labels,
        boundaryGap: true,
        axisLine: { show: true, lineStyle: { color: "#304056" } },
        axisTick: { show: false },
        axisLabel: {
          ...small,
          show: bottom >= height - 27,
          hideOverlap: true,
          formatter: (v) => (this.width === g.opened ? "D" + Replay.day(g, Number(v)) : "T" + v),
        },
        splitLine: { show: false },
        axisPointer: { show: true, type: "line", animation: false, snap: true, label: { show: false } },
      });
      const bounds = main
        ? {
            min: (a) => a.min - Math.max(0.01, (a.max - a.min) * 0.06),
            max: (a) => a.max + Math.max(0.01, (a.max - a.min) * 0.06),
          }
        : {};
      yAxis.push({
        gridIndex: id,
        type: "value",
        position: "right",
        scale: main,
        splitNumber: main ? 4 : 2,
        ...bounds,
        axisLabel: {
          ...small,
          margin: 6,
          hideOverlap: true,
          formatter: (v) =>
            main ? v.toFixed(2) : Math.abs(v) >= 10000 ? (v / 10000).toFixed(1) + "万" : +v.toFixed(2),
        },
        axisPointer: { show: false },
        axisLine: { show: false },
        axisTick: { show: false },
        splitLine: { lineStyle: { color: "#213043", width: 0.85 } },
      });
      return { xAxisIndex: id, yAxisIndex: id, emphasis: { disabled: true } };
    };
    const line = (axes, name, data, color) =>
      series.push({
        ...axes,
        name,
        data,
        type: "line",
        showSymbol: false,
        connectNulls: false,
        symbol: "none",
        lineStyle: { color, width: 1.35 },
      });
    const bars = (axes, name, data, color, cap = 16) =>
      series.push({
        ...axes,
        name,
        data,
        type: "bar",
        barMaxWidth: cap,
        itemStyle: { color, opacity: 0.86 },
      });
    const pr = axis(null, remaining - volH - oscH - flowH, true);
    // A low can occur inside a different candle in each period. A shared
    // close timestamp alone does not identify the trade.
    const mark = Replay.marker(g, rows, this.width, s.highlight);
    const selected = mark
      ? {
          markPoint: {
            symbol: "circle",
            symbolSize: 7,
            silent: true,
            itemStyle: { color: "#f4bc69", borderColor: "#ffedc2", borderWidth: 1 },
            label: {
              position: "left",
              distance: 7,
              color: "#ffc979",
              fontSize: 11,
              backgroundColor: "#392f23",
              padding: [3, 5],
              borderRadius: 3,
            },
            data: [{ coord: [String(mark[0]), mark[3] / 100], value: price(mark[3]) }],
          },
        }
      : {};
    series.push({
      ...pr,
      ...selected,
      name: "K线",
      type: "candlestick",
      barMaxWidth: 21,
      barMinWidth: 1,
      data: rows.map((r) => [r[1] / 100, r[4] / 100, r[3] / 100, r[2] / 100]),
      itemStyle: {
        color: "#111923",
        color0: "#3fd0be",
        borderColor: "#ff7478",
        borderColor0: "#3fd0be",
        borderColorDoji: "#adbdd2",
        borderWidth: 1.15,
      },
    });
    if (s.ma)
      [5, 20].forEach((n, i) =>
        line(
          pr,
          "MA" + n,
          rows.map((r) => (r[17 + i] === null ? null : r[17 + i] / 100)),
          i ? "#f4bc69" : "#80bbff",
        ),
      );
    if (s.volume)
      bars(
        axis("成交量  ·  股", volH),
        "成交量",
        rows.map((r) => r[5]),
        (p) => tone(rows[p.dataIndex][4] - rows[p.dataIndex][1]),
        20,
      );
    if (s.macd) {
      const m = axis("MACD   " + s.preset.join(" / "), oscH);
      bars(
        m,
        "柱",
        rows.map((r) => r[s.signal + 2]),
        (p) => tone(p.value),
        6,
      );
      ["DIF", "DEA"].forEach((name, i) =>
        line(
          m,
          name,
          rows.map((r) => r[s.signal + i]),
          i ? "#f4bc69" : "#80bbff",
        ),
      );
    }
    if (flow) {
      const values = rows.map((r) => Replay.flow(s.flow, r, this.detail.get(r[0])));
      const caption = {
        net: "分组净买入",
        funds: "三家净买入",
        aggressive: "主动买量 − 主动卖量",
        direct: "直接成交量",
      }[s.flow];
      const valid = values.some((a) => a.some((v) => v != null));
      const f = axis(caption + (valid ? "  ·  股" : "  ·  无完整记录"), flowH);
      flowNames[s.flow].forEach((name, k) =>
        bars(
          f,
          name,
          values.map((a) => a[k]),
          chartColors[k],
          12,
        ),
      );
    }
    return {
      animation: false,
      backgroundColor: "transparent",
      grid,
      xAxis,
      yAxis,
      graphic,
      series,
      axisPointer: { link: [{ xAxisIndex: "all" }], triggerTooltip: false },
      tooltip: { trigger: "axis", showContent: false, axisPointer: { type: "line", animation: false } },
      dataZoom: [
        {
          type: "inside",
          xAxisIndex: grid.map((_, i) => i),
          filterMode: "filter",
          startValue: Math.max(0, right - this.span + 1),
          endValue: right,
          minValueSpan: Math.min(8, rows.length - 1),
          maxValueSpan: Math.min(420, rows.length - 1),
          moveOnMouseMove: true,
          zoomOnMouseWheel: true,
          moveOnMouseWheel: false,
          throttle: 32,
        },
      ],
    };
  }
}
