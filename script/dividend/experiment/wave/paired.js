// Paired mode uses workbench's panels, clock, pointer, zoom and indicator slots.
const WaveBoard = (() => {
  const get = (id) => document.getElementById(id);
  const root = get("paired"),
    plots = get("plots"),
    slider = get("clock");
  const widths = [10, 60, 360];
  const game = { period: 1200, opened: 1080, first: 0 };
  const triple = root.dataset.paths === "3";
  const guide = get("guide");
  let levels;
  const state = {
    volume: !triple,
    macd: !triple,
    ma: false,
    preset: [24, 52, 9],
    signal: 11,
    flow: "none",
  };
  let version = 0,
    panels = [],
    pair = null,
    anchor,
    edge,
    startPrice,
    wait,
    end,
    width = 10,
    span,
    shift,
    frame;
  let cacheKey, cache;
  const wall = (age) => Replay.wall(game, Replay.elapsed(game, anchor) + age);
  const relative = (t) => Replay.elapsed(game, t) - Replay.elapsed(game, anchor);

  // The compared tapes have the same traded 10-tick intervals. Coarser
  // bars crossing the intervention use both the prefix and the new prints.
  function unpackRows(cols) {
    if (!cols.length) return [];
    return cols[0].map((t, i) => [
      ...cols.slice(0, 7).map((c) => c[i]),
      null,
      null,
      null,
      null,
      ...cols.slice(7).map((c) => (c[i] == null ? null : c[i] / 100)),
    ]);
  }
  function combine(history, tails, at, last) {
    const result = {};
    for (const w of widths) {
      const rows = unpackRows(history[w]);
      const control = rows.slice(0, Replay.lastIndex(rows, last) + 1);
      const prefix = control.slice(0, Replay.lastIndex(control, at) + 1);
      const branches = tails.map((t) => prefix.concat(unpackRows(t[w])));
      for (const branch of branches) {
        if (control.length !== branch.length || control.some((r, i) => r[0] !== branch[i][0]))
          throw new Error("分支时间轴不一致");
      }
      result[w] = [control, ...branches].map((rows) => ({ rows, prior: null, skipped: 0 }));
    }
    return result;
  }
  function scales(series, right, count) {
    let low = Infinity,
      high = -Infinity,
      vol = 0,
      osc = 0;
    for (const side of series)
      for (const r of side.rows.slice(Math.max(0, right - count + 1), right + 1)) {
        low = Math.min(low, r[3]);
        high = Math.max(high, r[2]);
        if (state.ma)
          for (const v of r.slice(17, 19))
            if (v != null) {
              low = Math.min(low, v);
              high = Math.max(high, v);
            }
        vol = Math.max(vol, r[5]);
        for (let i = state.signal; i < state.signal + 3; i++) osc = Math.max(osc, Math.abs(r[i]));
      }
    const pad = Math.max(1, (high - low) * 0.08);
    return {
      min: Math.floor(low - pad) / 100,
      max: Math.ceil(high + pad) / 100,
      volume: Math.ceil(vol * 1.05),
      osc: Math.max(0.01, osc * 1.08),
    };
  }

  class PairedPanel extends CandlePanel {
    init() {
      super.init();
      this.ec.on("datazoom", () => {
        span = this.span;
        shift = this.shift;
        repaint();
      });
    }
    options(height, right) {
      const opt = super.options(height, right);
      const b = this.bounds;
      // Leave enough room above the price pane for the event captions.
      const plot = opt.grid[0];
      plot.top += 8;
      plot.height -= 8;
      const zoom = opt.dataZoom[0];
      const step = (this.host.clientWidth - plot.left - plot.right) / (zoom.endValue - zoom.startValue + 1);
      Object.assign(opt.yAxis[0], { min: b.min, max: b.max });
      if (state.volume) Object.assign(opt.yAxis[1], { min: 0, max: b.volume });
      if (state.macd) Object.assign(opt.yAxis.at(-1), { min: -b.osc, max: b.osc });
      const events = [
        [1, 120, "操作", "#f6b762"],
        [121 + wait, end, "退出", "#82aaff"],
      ];
      const areas = [],
        marks = [];
      if (triple && relative(state.t) >= 120 && guide.value !== "none") {
        const choice = levels[guide.value];
        if (choice && choice.price >= b.min && choice.price <= b.max) {
          const color = guide.value === "against" ? "#fdc987" : "#90c8ff";
          marks.push({
            yAxis: choice.price,
            lineStyle: { color, type: "dotted", width: 1.3 },
            label: {
              formatter: choice.name + "守半 " + choice.price.toFixed(2),
              position: "insideStartTop",
              fontSize: 10,
              backgroundColor: "#111923e6",
              padding: [2, 4],
              color,
            },
          });
        }
      }
      if (edge && edge / 100 >= b.min && edge / 100 <= b.max && state.t >= anchor) {
        marks.push({
          yAxis: edge / 100,
          lineStyle: { color: "#bc9dff", type: "dashed" },
          label: {
            formatter: "中枢 " + price(edge),
            position: "insideStartTop",
            color: "#dbcaff",
            fontSize: 11,
            backgroundColor: "#111923de",
            padding: [2, 4],
          },
        });
      }
      for (const [a, z, text, color] of events) {
        const first = Replay.interval(game, wall(a), width).end;
        const last = Replay.interval(game, wall(z), width).end;
        const start = Replay.lastIndex(this.window, first);
        if (start < 0 || this.window[start][0] !== first) continue;
        const finish = Replay.lastIndex(this.window, last);
        areas.push([
          { xAxis: String(first), itemStyle: { color: color + "1a" } },
          { xAxis: String(this.window[finish][0]) },
        ]);
        const mark = (t, label, align = "center") =>
          marks.push({
            xAxis: String(t),
            lineStyle: { color, type: "dashed" },
            label: {
              formatter: label,
              color,
              position: "end",
              align,
              distance: 2,
              fontSize: 11,
              rotate: 0,
              backgroundColor: "#111923e6",
              padding: [2, 4],
            },
          });
        if (first === last) mark(first, text + "段");
        else {
          const close = (finish - start) * step < 42 && z === 120;
          mark(first, a === 1 ? "开始" : "退出", close ? "right" : "center");
          if (z === 120 && this.window[finish][0] === last) mark(last, "停手", close ? "left" : "center");
        }
      }
      const k = opt.series[0];
      k.markArea = { silent: true, label: { show: false }, data: areas };
      k.markLine = { silent: true, symbol: "none", animation: false, data: marks };
      return opt;
    }
  }
  function repaint() {
    cancelAnimationFrame(frame);
    frame = requestAnimationFrame(paint);
  }
  function compare(t) {
    const [base, trial, counter] = pair[width];
    const i = Replay.lastIndex(base.rows, t);
    const out = get("spread");
    if (i < 0) {
      out.textContent = "暂无已收线";
      return;
    }
    const delta = trial.rows[i][4] - base.rows[i][4];
    if (counter) {
      const gap = counter.rows[i][4] - base.rows[i][4];
      out.textContent =
        "T" +
        base.rows[i][0] +
        " 收盘价比原局　顺势 " +
        sign(delta / 100, 2) +
        " 元　逆势 " +
        sign(gap / 100, 2) +
        " 元";
      return;
    }
    out.textContent =
      "T" +
      base.rows[i][0] +
      " 收盘差（操作 − 原局） " +
      sign(delta / 100, 2) +
      " 元 · " +
      sign((100 * delta) / startPrice, 2) +
      " 个百分点";
  }
  function paint() {
    if (!pair || root.hidden) return;
    const series = pair[width];
    const last = Replay.lastIndex(series[0].rows, state.t);
    shift = Math.min(Math.max(0, shift), Math.max(0, last - 8));
    const bounds = scales(series, last - shift, span);
    for (const p of panels) {
      p.width = width;
      p.span = span;
      p.shift = shift;
      p.bounds = bounds;
      p.paint(game, state, series[p.index], null);
    }
    slider.value = relative(state.t);
    compare(state.t);
    get("now").textContent = "T" + state.t + " · " + phase(relative(state.t));
    get("back").disabled = +slider.value <= +slider.min;
    get("forth").disabled = state.t === game.last;
    get("periods")
      .querySelectorAll("button")
      .forEach((b) => b.setAttribute("aria-pressed", Number(b.value) === width));
  }
  function phase(age) {
    if (age <= 0) return age === 0 ? "确认" : "操作前 " + -age;
    if (age <= 120) return age === 120 ? "停手" : "操作 +" + age;
    return age <= 120 + wait ? "停手 +" + (age - 120) : "退出 +" + (age - wait - 120);
  }
  function seek(t) {
    if (!pair) return;
    state.t = Replay.clamp(t, wall(+slider.min), game.last);
    shift = 0;
    repaint();
  }
  function reset() {
    span = Math.min(400, Math.max(60, Math.ceil((wait + 540) / width)));
    shift = 0;
    repaint();
  }
  function step(d) {
    if (pair) seek(Replay.advance(game, state.t, d, width));
  }
  const handlers = {
    hover(origin, t) {
      if (!pair || !panels[0].data) return;
      for (const p of panels) p.showTime(origin ? t : state.t, origin);
      compare(origin ? t : state.t);
    },
    seek,
    activate() {},
    expand() {},
    redraw: repaint,
    select(i) {
      width = panels[i].width;
      reset();
    },
  };
  async function load(r, arm, hold) {
    const v = ++version;
    root.hidden = !r;
    pair = null;
    if (!r) return;
    const key = r.seed + "-" + r.stock;
    const sides = triple ? [arm.d, -arm.d] : [arm.d];
    const ids = sides.map((side) => key + "-" + r.at + "-" + arm.q * side + "-" + arm.s);
    const names = [
      "原局",
      ...sides.map(
        (side, i) => (triple ? (i === 0 ? "顺势 · " : "逆势 · ") : "") + (side > 0 ? "拉升" : "打压"),
      ),
    ];
    plots.style.visibility = "hidden";
    get("loadstatus").textContent = "读取成交 K 线…";
    try {
      if (cacheKey !== key) {
        cacheKey = key;
        cache = Replay.unpack(get("bars-" + key).textContent);
      }
      const [hist, ...tails] = await Promise.all([
        cache,
        ...ids.map((id) => Replay.unpack(get("bars-" + id).textContent)),
      ]);
      if (v !== version) return;
      anchor = r.at;
      edge = r.edge;
      startPrice = r.price;
      levels = arm.levels;
      wait = hold;
      end = wait + 300;
      game.last = wall(end);
      pair = combine(hist, tails, anchor, game.last);
      if (!panels.length) panels = names.map((_, i) => new PairedPanel(plots, i, width, handlers));
      for (const p of panels) p.configure(game, widths, names[p.index] + " · S" + (r.stock + 1));
      slider.min = -Math.min(Replay.elapsed(game, anchor), 2160);
      slider.max = end;
      get("loadstatus").textContent =
        "T" + wall(1) + " 开始  /  T" + wall(120) + " 停手  /  T" + wall(121 + wait) + " 退出";
      state.t = wall(120 + wait);
      plots.style.visibility = "visible";
      reset();
    } catch (error) {
      if (v === version) get("loadstatus").textContent = "无法载入对照图：" + error.message;
    }
  }
  get("periods").onclick = (e) => {
    if (e.target.value) {
      width = +e.target.value;
      reset();
    }
  };
  slider.oninput = () => seek(wall(+slider.value));
  get("back").onclick = () => step(-1);
  get("forth").onclick = () => step(1);
  get("jumpStart").onclick = () => seek(anchor);
  get("jumpHalf").onclick = () => seek(wall(60));
  get("jumpStop").onclick = () => seek(wall(120));
  get("jumpHold").onclick = () => seek(wall(120 + wait));
  get("jumpExit").onclick = () => seek(game.last);
  if (triple) {
    guide.hidden = false;
    guide.onchange = repaint;
  }
  get("fit").onclick = reset;
  get("whole").onclick = () => {
    if (!pair) return;
    span = Math.max(9, Math.ceil((1080 + end) / width) + 1);
    seek(game.last);
  };
  for (const key of ["ma", "volume", "macd"]) {
    get(key).setAttribute("aria-pressed", state[key]);
    get(key).onclick = () => {
      state[key] = !state[key];
      get(key).setAttribute("aria-pressed", state[key]);
      repaint();
    };
  }
  get("preset").onchange = (e) => {
    state.preset = e.target.value.split(",").map(Number);
    state.signal = state.preset[0] === 24 ? 11 : 14;
    repaint();
  };
  root.onkeydown = (e) => {
    if (!["ArrowLeft", "ArrowRight"].includes(e.key) || ["INPUT", "SELECT"].includes(e.target.tagName))
      return;
    e.preventDefault();
    step(e.key === "ArrowRight" ? 1 : -1);
  };
  new ResizeObserver(repaint).observe(plots);
  return { load, combine };
})();
