"use strict";

// All exchange times are half-second slots relative to the warmed fork.
// Each incoming bar contains [open, high, low, close, unscaled volume].
const Tape = (() => {
  const rise = "#ff727d", fall = "#39c7a5", gold = "#efbf70", blue = "#92c9ff";
  const $ = id => document.getElementById(id);
  const pad = n => String(n).padStart(2, "0");
  const signed = n => (n > 0 ? "+" : "") + n;
  const direction = n => n > 0 ? "rise" : n < 0 ? "fall" : "";
  const tint = n => n >= 0 ? rise : fall;

  function clock(steps, fractions = false) {
    const total = Math.floor(Math.abs(steps) / 2);
    return (steps < 0 ? "−" : "") + pad(Math.floor(total / 3600)) + ":" +
      pad(Math.floor(total / 60) % 60) + ":" + pad(total % 60) +
      (fractions ? (steps % 2 ? ".5" : ".0") : "");
  }

  function aggregate(bars, count) {
    if (count === 1) return bars;
    const result = [];
    for (let i = 0; i < bars.length; i += count) {
      const row = bars[i].slice();
      for (let j = i + 1; j < Math.min(i + count, bars.length); j++) {
        const next = bars[j];
        row[1] = Math.max(row[1], next[1]);
        row[2] = Math.min(row[2], next[2]);
        row[3] = next[3];
        row[4] += next[4];
      }
      result.push(row);
    }
    return result;
  }

  function indicators(bars, previous) {
    let [fast, slow, dea] = previous || [bars[0]?.[3] ?? 0, bars[0]?.[3] ?? 0, 0];
    const values = bars.map(row => {
      fast += (row[3] - fast) * 2 / 13;
      slow += (row[3] - slow) * 2 / 27;
      const dif = fast - slow;
      dea += (dif - dea) * 2 / 10;
      return [dif, dea, 2 * (dif - dea)];
    });
    return {values, seed: [fast, slow, dea]};
  }

  function fillMarkers(fills, duration) {
    const points = [new Map(), new Map()];
    for (const fill of fills) {
      // The first slot is stamped 0.5 s. A fill at the closing edge still
      // belongs to the candle whose tape actually included the fill.
      const t = Math.floor((fill.at - 1) / duration) * duration;
      const side = points[fill.signed > 0 ? 0 : 1];
      const row = side.get(t) || [0, 0];
      row[0] += fill.price * Math.abs(fill.signed);
      row[1] += Math.abs(fill.signed);
      side.set(t, row);
    }
    return points.map(side => Array.from(side, ([t, [value, qty]]) => [String(t), value / qty, qty]));
  }

  class Chart {
    constructor() {
      this.graph = echarts.init($("chart"), null, {renderer: "canvas"});
      this.count = 1;
      this.span = 104;
      this.anchor = null;
      this.hover = null;
      this.graph.on("updateAxisPointer", event => {
        const axis = event.axesInfo?.find(a => a.axisIndex === 0);
        if (axis && Number.isInteger(axis.value)) {
          this.hover = axis.value;
          this.read(axis.value);
        }
      });
      this.graph.getZr().on("globalout", () => {
        this.hover = null;
        this.read(this.right);
      });
      this.graph.on("datazoom", event => {
        const z = event.batch?.[0] ?? event;
        if (!Number.isFinite(z.start) || !Number.isFinite(z.end)) return;
        const last = this.rows.length - 1;
        const end = Math.round(last * z.end / 100);
        this.span = Math.max(16, end - Math.round(last * z.start / 100) + 1);
        this.anchor = end === last ? null : (end - this.pre + 1) * this.duration;
        this.right = end;
        this.followIndicator();
        if (this.hover === null) this.read(this.right);
      });
      $("frames").addEventListener("click", e => {
        const b = e.target.closest("button");
        if (!b || this.count === +b.dataset.bars) return;
        this.count = +b.dataset.bars;
        for (const btn of $("frames").children) btn.setAttribute("aria-pressed", String(b === btn));
        this.hover = null;
        this.draw(this.state, true);
      });
      for (const id of ["macd", "compare", "markers"]) {
        $(id).onclick = () => {
          $(id).setAttribute("aria-pressed", String(!this.active(id)));
          this.draw(this.state, true);
        };
      }
      $("latest").onclick = () => {
        this.anchor = null;
        this.hover = null;
        this.span = 104;
        this.draw(this.state, true);
      };
      for (const id of ["in", "out"]) {
        $(id).onclick = () => {
          this.span = Math.max(16, Math.min(360, Math.round(this.span * (id === "in" ? 0.75 : 1.35))));
          this.draw(this.state, true);
        };
      }
      this.resize = new ResizeObserver(() => {
        this.graph.resize();
        if (this.state) this.draw(this.state, true);
      });
      this.resize.observe($("chart"));
    }

    active(id) { return $(id).getAttribute("aria-pressed") === "true"; }
    followIndicator() {
      $("latest").classList.toggle("away", this.anchor !== null);
      $("latest").textContent = this.anchor === null ? "最新" : "回最新";
    }

    locate(at) {
      this.hover = null;
      this.anchor = at;
      this.draw(this.state, true);
    }

    read(index) {
      const row = this.rows?.[index];
      if (!row) return;
      const [o,h,l,c,v] = row;
      const [dif, dea, hist] = this.macd[index];
      const time = (index - this.pre) * this.duration;
      const delta = c - o;
      const pct = delta * 100 / o;
      const phase = time < 0 ? "局前 " : time + this.duration > this.state.step ? "形成中 " : "";
      const focus = this.anchor === null ? "" : '<span class="gold">回看中 · 交易按最新盘口</span>';
      const other = this.other[index];
      const info = [["开",o],["高",h],["低",l],["收",c]].map(([key, n]) =>
          '<span>' + key + ' <b class="' + direction(n - o) + '">' + n + '</b></span>').join("");
      $("readout").innerHTML = focus + '<strong>' + phase + clock(time) + '</strong>' + info +
        '<b class="' + direction(delta) + '">' + signed(delta) + ' (' + (pct > 0 ? "+" : "") +
        pct.toFixed(2) + '%)</b>' + (this.active("compare") && time >= 0 ?
          '<span class="gold">对照 ' + other + ' (' + signed(c - other) + ' 跳)</span>' : "");
      $("volume-label").innerHTML = '成交量 <b>' + v.toLocaleString("en-US") + '</b> 手';
      $("macd-label").innerHTML = 'MACD (12,26,9) <b style="color:' + blue + '">DIF ' + dif.toFixed(2) +
        '</b> <b style="color:' + gold + '">DEA ' + dea.toFixed(2) + '</b> <b class="' +
        direction(hist) + '">柱 ' + hist.toFixed(2) + '</b>';
    }

    draw(state, rebuild = false) {
      this.state = state;
      const count = this.count;
      const duration = this.duration = count * 20;
      if (state.warm !== this.warm || count !== this.cachedCount) {
        if (state.warm !== this.warm) {
          this.anchor = null;
          this.hover = null;
        }
        this.warm = state.warm;
        this.cachedCount = count;
        // Calculate the indicators from the entire warm-up. Limit only the
        // rendered prehistory, leaving all bars since the fork accessible.
        const all = aggregate(state.warm, count);
        const warmMacd = indicators(all);
        this.seed = warmMacd.seed;
        this.prefix = all.slice(-600);
        this.pre = this.prefix.length;
        this.preMacd = warmMacd.values.slice(-this.pre);
        rebuild = true;
      }
      const live = aggregate(state.live, count);
      const idle = aggregate(state.idle, count);
      const rows = this.rows = this.prefix.concat(live);
      const macd = this.macd = this.preMacd.concat(indicators(live, this.seed).values);
      const other = this.other = new Array(this.pre - 1).fill(null)
        .concat([this.prefix.at(-1)[3]], idle.map(b => b[3]));
      const labels = rows.map((_, i) => String((i - this.pre) * duration));
      const end = this.anchor === null ? rows.length - 1 :
        Math.min(rows.length - 1, Math.max(15, this.pre + Math.ceil(this.anchor / duration) - 1));
      this.right = end;
      const start = Math.max(0, end - this.span + 1);
      this.followIndicator();
      const showMacd = this.active("macd");
      const mobile = this.graph.getWidth() < 620;
      const height = this.graph.getHeight();
      const priceEnd = Math.floor(height * (showMacd ? 0.53 : 0.68));
      const volEnd = showMacd ? Math.floor(height * 0.73) : height - 26;
      const bottom = height - 25;
      const gap = height < 315 ? 15 : 19;
      const grid = (top, end) => ({
        left:mobile ? 6 : 12, right:mobile ? 54 : 66, top, height:Math.max(15,end-top)
      });
      const grids = [grid(12, priceEnd), grid(priceEnd + gap, volEnd)];
      if (showMacd) grids.push(grid(volEnd + gap, bottom));
      $("volume-label").style.top = (priceEnd + 1) + "px";
      $("macd-label").hidden = !showMacd;
      $("macd-label").style.top = (volEnd + 1) + "px";

      const xAxis = grids.map((_, i) => ({
        type:"category", gridIndex:i, data:labels, boundaryGap:true, axisLine:{show:false},
        splitLine:{show:true, lineStyle:{color:"#1c2936"}}, axisTick:{show:false},
        axisLabel:{
          show:i === grids.length - 1, color:"#8598af", fontFamily:"Consolas", fontSize:11,
          hideOverlap:true, showMaxLabel:true, margin:9,
          formatter:value => count === 1 ? clock(+value) : clock(+value).slice(0, -3),
        },
        axisPointer:{
          show:true, type:"line", snap:true, lineStyle:{color:"#889eb9",type:"dashed"},
          label:{ show:i === grids.length-1, formatter:p => clock(+p.value), backgroundColor:"#37536f", padding:[3,5] },
        },
      }));
      const yAxis = grids.map((_, i) => ({
        type:"value", gridIndex:i, position:"right", scale:i === 0, splitNumber:i === 0 ? 5 : 2,
        minInterval: i === 2 ? 0.01 : 1,
        ...(i === 0 ? {
          min: ({min,max}) => Math.floor(min - Math.max((max - min) * 0.06,1)),
          max: ({min,max}) => Math.ceil(max + Math.max((max - min) * 0.06,1))
        } : {}),
        splitLine:{show:true,lineStyle:{color:"#223040",width:1}},
        axisLabel:{
          color:"#93a6ba",fontFamily:"Consolas",fontSize:11,hideOverlap:true,
          formatter:n => i === 2 ? (+n.toFixed(2)).toString() :
            i === 1 && n >= 10000 ? (n/10000).toFixed(1) + "万" : String(Math.round(n)),
        },
        axisPointer:{
          show:true,label:{show:true,backgroundColor:"#37536f",padding:[3,5],precision:i===2?2:0},
          lineStyle:{color:"#849cb2",type:"dashed"}
        }
      }));
      const line = (i, name, data, color, dashed = false) => ({
        type:"line",name,xAxisIndex:i,yAxisIndex:i,data,symbol:"none",silent:true,
        lineStyle:{color,width:dashed ? 1.6 : 1.25,type:dashed?"dashed":"solid"},z:4
      });
      const priceLine = (price, text, color, right = false) => ({
        yAxis:price, lineStyle:{color,type:right?"dotted":"dashed",opacity:0.84,width:1},
        label:{show:true,position:right ? "end":"insideStartTop",color:right?"#0d1620":color,
          backgroundColor:right ? color:"#121a24",fontFamily:"Consolas, Microsoft YaHei UI",
          fontSize:11,padding:[3,4],borderRadius:2,formatter:text}
      });
      const marks = [];
      if (this.anchor === null) {
        marks.push(priceLine(state.last, String(state.last), state.last === this.prefix.at(-1)[3] ? "#b2c5d8" : tint(state.last - this.prefix.at(-1)[3]), true));
      }
      if (live.length) {
        marks.push({xAxis:"0",lineStyle:{color:"#69839d",type:"dashed"},label:{
          position:"insideEndTop", formatter:"开局",color:"#a5b7cc",fontSize:11,padding:[2,3]
        }});
      }
      if (this.active("markers") && this.anchor === null) {
        const a = state.account;
        if (a.position) marks.push(priceLine(a.average, "均价 " + a.average.toFixed(1), blue));
        const lastOrder = state.orders.at(-1);
        if (lastOrder?.status === "open") {
          marks.push(priceLine(lastOrder.limit, "挂单 " + lastOrder.limit, "#ceb1fc"));
        }
      }
      const series = [
        {
          type:"candlestick",name:"成交价",data:rows.map(b => [b[0],b[3],b[2],b[1]]),
          itemStyle:{color:rise,color0:fall,borderColor:rise,borderColor0:fall,borderColorDoji:"#a3b7c9"},
          barMaxWidth:17,large:false,emphasis:{disabled:true},
          markLine:{silent:true,symbol:["none","none"],animation:false,data:marks},
        },
        line(0, "无玩家盘", this.active("compare") ? other : [], gold, true),
        {
          type:"bar",name:"成交量",xAxisIndex:1,yAxisIndex:1,barMaxWidth:18,silent:true,
          data:rows.map(b => b[4]),itemStyle:{opacity:0.72, color:p => tint(rows[p.dataIndex][3]-rows[p.dataIndex][0])}
        },
      ];
      if (showMacd) {
        series.push(
          {type:"bar",name:"MACD",xAxisIndex:2,yAxisIndex:2,barMaxWidth:5,silent:true,
            data:macd.map(m=>m[2]),itemStyle:{color:p=>tint(p.value),opacity:0.83}},
          line(2, "DIF", macd.map(m=>m[0]), blue),
          line(2, "DEA", macd.map(m=>m[1]), gold)
        );
      }
      if (this.active("markers")) {
        const markers = fillMarkers(state.fills, duration);
        markers.forEach((points, side) => series.push({
          type:"scatter",name:side?"卖出":"买入",symbol:"triangle",symbolSize:12,silent:true,
          symbolRotate:side?180:0,symbolOffset:[0,side?-10:10],z:7,clip:true,
          itemStyle:{color:side?fall:rise,borderColor:"#fff",borderWidth:1.2,opacity:1},
          data:points,encode:{x:0,y:1}
        }));
      }
      this.graph.setOption({
        animation:false,backgroundColor:"transparent",grid:grids, xAxis,yAxis,
        tooltip:{trigger:"axis",showContent:false,axisPointer:{type:"cross",animation:false}},
        axisPointer:{link:[{xAxisIndex:"all"}],animation:false},
        dataZoom:[{
          type:"inside", xAxisIndex:grids.map((_,i)=>i), filterMode:"filter",
          zoomOnMouseWheel:true, moveOnMouseMove:true, throttle:28,
          minValueSpan:15, maxValueSpan:359,
          startValue:start,endValue:end,
        }],
        series,
      },{notMerge:rebuild, lazyUpdate:false, silent:true});
      this.read(this.hover ?? this.right);
    }
  }
  return {Chart, aggregate, indicators, clock, direction, signed, fillMarkers};
})();

if (typeof module !== "undefined") module.exports = Tape;
