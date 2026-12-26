// Session prices are in cents. Never turn a carried close into a trade.
function createFundKline(onDay) {
  const el = id => document.getElementById(id);
  const pressed = (node, value) => node.setAttribute('aria-pressed', String(!!value));
  const all = el('symbols');
  const up = '#ff7676', down = '#43ceb1', neutral = '#98b5c9', gold = '#e7b563';
  const grids = '#263d4c', ink = '#9eb3c3';
  const fmt = cents => (cents / 100).toFixed(2);
  const selectColor = row => row[0] === row[1] ? neutral : row[1] > row[0] ? up : down;
  const number = n => n.toLocaleString('zh-CN');
  const signed = (n, digits) => (n > 0 ? '+' : '') + n.toFixed(digits);
  let game, hold, tape, chart, active = -1, pinned = 0, left, right, showYield = false;
  let chartMode = location.hash !== '#scores', passive = false;
  let returnToFunds, replayDay, context, previous, axes, labels, days, reading = null;
  const stocks = () => active < 0 ? game.names.map((_, i) => i) : [active];

  function bounds(a, b) {
    const span = Math.min(days, Math.max(1, Math.round(b - a + 1)));
    left = Math.min(days - span + 1, Math.max(1, Math.round(a)));
    right = left + span - 1;
    el('rangeText').textContent = '第 ' + left + '–' + right + ' 日  ·  共 ' +
      span + ' 根  ·  价格为元，成交量为股';
    el('focusButtons').querySelectorAll('[data-count]').forEach(b => {
      const count = +b.dataset.count;
      pressed(b, count ? count < days && count === span : span === days);
      b.hidden = count > 0 && count >= days;
    });
  }

  function read(t) {
    if (!tape || !labels || reading === t || t < 1 || t > days) return;
    reading = t;
    el('observation').textContent = '第 ' + t + ' 日' + (t === pinned ? '  ·  已选' : '') +
      (passive ? '  /  三家持原仓不下单' : '');
    labels.forEach(([s, label]) => {
      const [o, c, low, high, v, center] = tape.rows[s][t - 1];
      const price = (name, value) => '<span><em>' + name + '</em>' + fmt(value) + '</span>';
      const dx = c - previous[s][t - 1];
      const p = previous[s][t - 1];
      label.innerHTML = '<b>' + game.names[s] + '</b>' + (v ?
        '<span class="change" style="color:' + (dx > 0 ? up : dx < 0 ? down : neutral) + '">' +
        signed(dx/100, 2) + '　' + signed(dx/p*100, 2) + '%</span>' +
        price('开', o) + price('高', high) + price('低', low) + price('收', c) +
        '<span class="vol"><em>量</em>' + number(v) + '</span>' :
        '<span class="vol">当日无成交</span>') +
        '<span class="yield"><em>分红中心</em>' + center.toFixed(2) + '</span>';
    });
  }

  function pin(t, follow = false) {
    pinned = Math.max(1, Math.min(days, t));
    reading = null;
    if (follow && (pinned < left || pinned > right)) {
      const offset = pinned < left ? pinned - left : pinned - right;
      bounds(left + offset, right + offset);
      chart.dispatchAction({type:'dataZoom', startValue:left - 1, endValue:right - 1});
    }
    read(pinned);
    onDay(pinned);
  }

  function focus(span, target, move = false) {
    if (move) pin(target);
    const start = !span ? 1 : move ? target - Math.floor(span / 2) : target - span + 1;
    bounds(start, start + (span || days) - 1);
    render();
  }

  function worst() {
    let pick = 1, min = Infinity;
    const ids = stocks();
    for (let i = 0; i < days; i++) {
      let sum = 0, count = 0;
      for (const s of ids) {
        const c = tape.rows[s][i][1];
        if (c == null) continue;
        sum += c / previous[s][i] - 1;
        count++;
      }
      if (count && sum / count < min) {
        min = sum / count;
        pick = i + 1;
      }
    }
    focus(60, pick, true);
  }

  function pickStock(i) {
    active = i;
    Array.from(all.children).forEach((b, k) => pressed(b, k === i + 1));
    el('worst').textContent = i === -1 ? '五股平均跌幅最大日' : '最大跌日';
  }

  function render() {
    if (!chartMode || !tape || el('marketPanel').hidden) return;
    const host = el('candles');
    const single = active >= 0;
    const ids = stocks();
    const w = el('barArea').clientWidth;
    const compact = w >= 750 && !single;
    const header = w < 550 ? 78 : w < 750 ? 57 : 30;
    const inset = w < 550 ? 38 : 55;
    const h = single ? Math.max(230, Math.min(420, window.innerHeight * .45)) :
      compact ? Math.max(66, Math.min(165, (window.innerHeight - 274) / 5 - 66)) : 108;
    const volume = single ? 64 : compact ? Math.max(14,Math.min(26,Math.round(h*.2))) : 24;
    const center = showYield ? (single ? 84 : 47) : 0;
    const stride = header + h + volume + center + (compact && !showYield ? 16 : 29);
    el('barArea').style.height = Math.ceil(stride * ids.length + 62) + 'px';
    if (!chart) {
      chart = echarts.init(host, null, {renderer:'canvas', devicePixelRatio:Math.max(1.5, window.devicePixelRatio || 1)});
      connect();
    } else {
      chart.resize({silent:true});
    }
    const grid = [], xAxis = [], yAxis = [], series = [];
    const dates = Array.from({length:days}, (_, i) => String(i+1));
    const titles = el('barLabels');
    titles.replaceChildren();
    labels = [];
    axes = [];
    function pane(top, height, kind, last) {
      const index = grid.length;
      const isVol = kind === '量';
      grid.push({top, height, left:inset, right:w < 550 ? 12 : 22});
      axes.push(index);
      xAxis.push({
        type:'category', gridIndex:index, data:dates, boundaryGap:true,
        axisLine:{show:last, lineStyle:{color:grids}}, axisTick:{show:false},
        axisLabel:{show:last,color:ink,fontSize:11,hideOverlap:true,showMaxLabel:true},
        splitLine:{show:!isVol,lineStyle:{color:'#1c3040'}},
        axisPointer:{show:true, snap:true, lineStyle:{color:'#b5cdda',type:'dashed'},label:{show:last}}
      });
      yAxis.push({
        type:'value', gridIndex:index, scale:!isVol, splitNumber:isVol ? 1 : kind === '价' ? (single ? 5 : (h < 91 ? 2 : 3)) : 2,
        axisLabel:{show:!isVol,hideOverlap:true,color:kind === '息' ? gold : ink,fontSize:11,
          formatter:v => String(+v.toFixed(2))},
        splitLine:{show:!isVol,lineStyle:{color:grids}}, axisTick:{show:false},axisLine:{show:false},
        axisPointer:{show:false}, min:isVol ? 0 : undefined
      });
      return {xAxisIndex:index, yAxisIndex:index};
    }
    ids.forEach((s, j) => {
      const panel = document.createElement('div');
      panel.className = 'reading';
      panel.style.top = Math.round(j * stride) + 'px';
      titles.appendChild(panel);
      labels.push([s, panel]);
      const base = Math.round(j * stride + header);
      const rows = tape.rows[s];
      const last = j === ids.length - 1;
      const pricePane = pane(base, h, '价', false);
      const vPane = pane(base + h + 8, volume, '量', last && !showYield);
      const line = pinned >= left && pinned <= right ? {
        silent:true, symbol:'none', label:{show:false}, lineStyle:{color:'#bdcde2',width:1,type:'dotted'},
        data:[{xAxis:pinned - 1}]
      } : undefined;
      series.push({
        ...pricePane, type:'candlestick', name:game.names[s], barMaxWidth:26, barMinWidth:1,
        data:rows.map(r=>r[4] ? r.slice(0,4).map(c=>c/100) : ['-','-','-','-']),
        itemStyle:{color:up,color0:down,borderColor:up,borderColor0:down,borderColorDoji:neutral,borderWidth:1},
        markLine:line, emphasis:{disabled:true}
      });
      series.push({
        ...vPane, type:'bar', barMaxWidth:26, name:game.names[s]+' 成交股数',
        data:rows.map(r=>({value:r[4],itemStyle:{color:selectColor(r),opacity:.62}})),
        emphasis:{disabled:true}
      });
      if (showYield) {
        series.push({
          ...pane(base + h + volume + 20,center, '息',last),type:'line',
          name:game.names[s]+' 分红中心', data:rows.map(r=>r[5]),showSymbol:false,
          lineStyle:{color:gold,width:1.6},itemStyle:{color:gold},emphasis:{disabled:true}
        });
      }
    });
    const indices = axes.slice();
    const zoom = {xAxisIndex:indices, filterMode:'filter',startValue:left-1,endValue:right-1,
      minValueSpan:Math.min(7,days-1),throttle:35};
    chart.setOption({
      animation:false, grid, xAxis, yAxis, series, backgroundColor:'transparent',
      axisPointer:{link:[{xAxisIndex:'all'}],triggerTooltip:false},
      tooltip:{trigger:'axis',showContent:false,axisPointer:{type:'line',animation:false}},
      dataZoom:[
        {...zoom,type:'inside',zoomOnMouseWheel:'ctrl',moveOnMouseMove:true,moveOnMouseWheel:false,preventDefaultMouseMove:false},
        {...zoom,type:'slider',bottom:4,left:inset,right:w < 550 ? 12 : 22,height:27,
          showDetail:false,borderColor:'#324858',backgroundColor:'#0e1822',brushSelect:false,
          fillerColor:'rgba(86,199,177,.15)',handleStyle:{color:'#76d5c2',borderColor:'#76d5c2'},
          dataBackground:{lineStyle:{color:'#548da4'},areaStyle:{color:'#2f506c'}}}
      ]
    },{notMerge:true,silent:true});
    pressed(el('divToggle'),showYield);
    el('centerHelp').textContent = (showYield ? '金线显示每日收市时的分红中心' : '分红中心按每日收市时取值') +
      '，单位为 1/' + tape.scale.toLocaleString('en-US') + ' 分。实际收息另看持股和资格。';
    reading = null;
    read(pinned >= left && pinned <= right ? pinned : right);
  }

  function connect() {
    const zr = chart.getZr();
    chart.on('updateAxisPointer', e => {
      const a = e.axesInfo && e.axesInfo.find(x=>x.axisDim==='x');
      if (a && Number.isInteger(a.value)) read(a.value+1);
    });
    chart.on('datazoom', () => {
      const opt = chart.getOption().dataZoom[0];
      bounds(Math.round(opt.startValue)+1, Math.round(opt.endValue)+1);
    });
    zr.on('globalout', () => read(pinned >= left && pinned <= right ? pinned : right));
    zr.on('click', e => {
      const xy = [e.offsetX,e.offsetY];
      const axis = axes.find(i=>chart.containPixel({gridIndex:i},xy));
      if (axis == null) return;
      const t = chart.convertFromPixel({xAxisIndex:axis},xy[0]);
      if (Number.isFinite(t)) {
        pin(Math.round(t) + 1);
        render();
      }
    });
  }

  function display() {
    const enabled = !!game.tape;
    const visible = enabled && chartMode;
    el('screens').hidden = !enabled;
    el('marketPanel').hidden = !visible;
    el('results').hidden = visible;
    document.body.classList.toggle('k-chart',visible);
    pressed(el('viewBars'),visible && !passive);
    pressed(el('viewFunds'),!visible);
    pressed(el('viewHold'),passive);
    el('viewHold').hidden = !hold;
    el('context').textContent = passive ?
      '三家均持有原仓，全程无委托　·　' + days + ' 个交易日　·　' +
      number(hold.trades) + ' 笔成交　·　种子 ' + game.seed : context;
    if (!visible) return;
    tape = passive ? hold : game.tape;
    previous = tape.rows.map((rows,s)=>{
      let c = tape.initial[s];
      return rows.map(r=>{const old = c; if (r[1]!=null) c=r[1]; return old});
    });
    el('peak').hidden = !(game.public_seed && game.seed === 569999045 && days === 500);
    el('peak').textContent = passive || !game.hold ? '第 429 日对照' : '第 429 日冲高回落';
    bounds(left, right);
    render();
  }

  function change(mode) {
    const returning = !chartMode;
    if (returning && mode !== 'scores') returnToFunds();
    passive = mode === 'hold';
    chartMode = mode !== 'scores';
    if (returning && chartMode) {
      pinned = Math.max(1, replayDay());
      if (pinned < left || pinned > right) {
        const span = right - left + 1;
        const begin = pinned - Math.floor(span / 2);
        bounds(begin,begin + span - 1);
      }
    }
    display();
    if (!chartMode) returnToFunds();
  }

  el('viewBars').onclick=()=>change('chart');
  el('viewHold').onclick=()=>change('hold');
  el('viewFunds').onclick=()=>change('scores');
  el('divToggle').onclick=()=>{showYield=!showYield;render()};
  el('worst').onclick=worst;
  el('peak').onclick=()=>{pin(429);bounds(400,455);render()};
  el('focusButtons').querySelectorAll('[data-count]').forEach(b=>{
    b.onclick=()=>focus(+b.dataset.count,pinned);
  });
  el('barArea').onkeydown=e=>{
    if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
    e.preventDefault();
    pin(pinned+(e.key==='ArrowLeft'?-1:1),true);
    render();
  };
  let resize;
  window.addEventListener('resize',()=>{
    clearTimeout(resize);
    resize=setTimeout(render,90);
  });
  return {
    attach(next, day, samePair, match, showScores, getDay) {
      game=next;hold=match?.hold;passive=false;
      context=el('context').textContent;
      returnToFunds=showScores;replayDay=getDay;
      days=game.days;
      if (!game.tape) {tape=null;display();return}
      if (!samePair) {
        active=-1;left=1;right=days;
        pinned=Math.max(1,day);
      }
      all.replaceChildren();
      ['五股同屏', ...game.names].forEach((s,i)=>{
        const b=document.createElement('button');
        b.textContent=s;
        b.onclick=()=>{pickStock(i-1);render()};
        all.appendChild(b);
      });
      pickStock(active);
      display();
    },
    openStock(s, day) {
      pickStock(s);
      pinned=Math.max(1,day);
      change('chart');
      if (pinned<left || pinned>right) focus(right-left+1,pinned,true);
    }
  };
}
