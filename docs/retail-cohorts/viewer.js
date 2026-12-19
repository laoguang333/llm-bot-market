"use strict";

(() => {
  const D = window.cohort;
  const $ = id => document.getElementById(id);
  if (!D || !window.echarts) {
    document.querySelector("main").textContent = "数据或 ECharts 没有加载。请通过完整项目或导出的离线目录打开此页。";
    return;
  }
  const label = {
    real: "真实行情", free: "独立检索", shared: "同一段历史", nested: "逐层筛选", flex: "筛选后可退出",
    adaptive: "偏离后重搜", volume: "只共享大周期量", tasks: "分组执行", long: "大周期优先",
    rolling: "连续时段 · 超额参与", aligned: "同步时段起点", unpaced: "保留原释放时间", mixed:"日程量混合",
    thin:"可选量不跟随", partial:"可选量跟随一半", wider:"到期追四跳",
    equal: "四周期等权", fast: "小周期优先", slow: "大周期加权",
    neutral: "独立检索＋时段", original: "原执行＋时段",
    slice0:"展示量保持原值", slice25:"展示量跟随 25%", slice50:"展示量跟随 50%", slice75:"展示量跟随 75%",
    half_full:"供给跟随 50% · 展示跟随 100%", matched25:"匹配节奏 · 展示跟随 25%", parent25:"继承父量 · 展示跟随 25%",
    quantile: "父案例量 · 分位校正", quantile200: "分位校正 · 200%",
    parent: "继承父案例量", strong_parent: "继承父案例量 · 200%", parent50: "继承父量 · 跟随一半", parent_mix: "父案例量混合",
    sampled: "随机半小时", matched: "匹配半小时放量节奏", matched50: "匹配节奏 · 跟随一半",
  };
  const meaning = {
    free: "四个周期分别在全库重搜，允许短暂延续上一个案例。",
    shared: "小周期沿用父案例中对应时间的片段，直至父周期收线。",
    nested: "先选多段相似的 30 分钟历史，再在父候选的相同位置逐层重排，不能跳出候选池。",
    flex: "在父候选中重排。全部超过距离上限时，允许全库重搜。",
    adaptive: "优先沿用父案例。刚收盘的涨跌、振幅或成交量偏差过大，或长短期距离过远时，重新全库搜索。",
    volume: "方向和委托结构独立检索，交易量主要来自 30 分钟案例的同一时段。",
  };
  const names = {v:"PVC", l:"塑料", pp:"聚丙烯", p:"棕榈油", bu:"沥青"};
  const why = {fresh:"全库选择", shared:"沿用父案例", nested:"父候选重排", reopen:"退出父案例", continue:"续接上次", change:"涨跌偏离", range:"振幅偏离", volume:"成交量偏离", distance:"距离过远", end:"案例结束", limit:"续接到期", reset:"重置", start:"初始搜索", length:"到达续接上限"};
  const tasks = ["短期限", "本根限时", "近档可选", "中档可选", "远档可选"];
  const clocks = ["10 秒", "1 分钟", "5 分钟", "30 分钟"];
  const S = {tab:"market", search:D.main, route:D.main, code:D.codes.includes("p")?"p":D.codes[0], model:D.main, ref:"real", hour:0, real:0, side:"buy", min:5, clock:1, trade:0, task:1, part:"taker"};
  const charts = new Map();
  const controls = Object.keys(D.paths);
  const groups = {
    main:["free","shared","adaptive","tasks","parent","quantile","matched","rolling","slice25","slow"],
    cases:["free","shared","nested","flex","adaptive","volume","neutral","rolling"],
    schedules:["tasks","mixed","rolling","aligned","unpaced","parent","strong_parent","quantile","quantile200","parent50","parent_mix","sampled","matched","matched50"],
    tasks:["adaptive","tasks","long","original","rolling","wider","equal","fast","slow"],
    display:["rolling","slice75","slice50","slice25","slice0","partial","half_full","thin","matched","matched25","parent","parent25"],
    all: controls,
  };
  const font = '"Segoe UI","Microsoft YaHei UI",sans-serif';
  const green="#097869", red="#cc534e", grey="#71838e", blue="#3c67a1", orange="#b77225", ink="#253f4a";
  const flat = n => n.toLocaleString("zh-CN");
  const num = (v,n=2) => Number.isFinite(v) ? v.toFixed(n) : "—";
  const pct = (x,n=1) => Number.isFinite(x) ? num(100*x,n)+"%" : "—";
  const signed = (x,n=0) => (x>0?"+":"")+num(x,n);
  const pad = x => String(x).padStart(2,"0");
  const sec = x => pad(Math.floor(x/60))+":"+pad(x%60);
  const date = x => String(x).replace(/^(\d{4})(\d\d)(\d\d)$/,"$1-$2-$3");
  const time = x => pad(Math.floor(x/3600000))+":"+sec(Math.floor(x/1000)%3600);
  const sideName = () => S.side==="buy"?"玩家买入":"玩家卖出";
  const root = () => D.examples[S.code];
  const pick = () => root().forks[S.route];
  const fold = a => a.reduce((x,y)=>x+y,0);
  const btn = (attr,value,name) => `<button data-${attr}="${value}">${name}</button>`;
  const opts = (id,values,text) => { $(id).replaceChildren(...values.map((v,i)=>new Option(text(v,i),v))); };

  function table(id, headings, rows) {
    $(id).innerHTML = `<div class="scroll"><table><thead><tr>${headings.map(k=>`<th scope="col">${k}</th>`).join("")}</tr></thead><tbody>${rows.map(([cls,values,select])=>
      `<tr class="${cls}" ${select!==undefined?'data-id="'+select+'"':""}>${values.map(text=>`<td>${text}</td>`).join("")}</tr>`
    ).join("")}</tbody></table></div>`;
  }
  function chosen(id,key,value) {
    $(id).querySelectorAll("button").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset[key]===String(value))));
  }
  function show(id,text) { $(id).textContent=text; }
  function info(id,pairs) {
    $(id).innerHTML='<div class="detail">'+pairs.map(([k,v])=>`<span>${k}<b>${v}</b></span>`).join("")+"</div>";
  }
  function explain(k) {
    const c=D.settings[k], bits=[meaning[c.coupling || "free"]];
    if (c.volume_clock) {
      bits.push({
        rolling:"连续参考训练期的真实分钟量，从随机分钟起步。",
        aligned:"每小时抽一段完整训练小时的分钟量，时段边界同步。",
        parent:"取刚选中的 30 分钟案例所含的 30 根真实分钟成交量，保留各分钟的先后顺序。",
        quantile:"沿用 30 分钟组已选案例的分钟次序。每分钟对照可检索样本中的成交量排名，取同品种完整训练时段相应分位的量。原始参考量和校正后日程量可在下方逐分核对。",
        sampled:"从训练期完整小时的前半或后半抽取一段真实分钟量，作为匹配放量节奏的对照。",
        matched:"用刚选中父案例的分钟量占比，在至多 16 段真实半小时中选节奏最相似的一段。",
      }[c.volume_clock]);
      if (c.excess_only) bits.push(`保留本地意愿，仅将超过训练期分钟量中位数两倍的部分按 ${c.burst_pct}% 转为额外需求。`);
      else if (c.burst_pct) bits.push(`超过训练期分钟量中位数的部分先增加 ${c.burst_pct}%，再按日程量的 75% 与本地量的 25% 混合。`);
      if (c.supply_pct!=null || c.display_pct!=null) {
        bits.push(`可选任务总量跟随调整幅度的 ${c.supply_pct??100}%，单次展示量跟随 ${c.display_pct??c.supply_pct??100}%。`);
      }
      if (c.rephase) bits.push("5 分钟和 30 分钟任务按该日程调整释放节奏。");
    }
    if (c.execution==="tasks") bits.push(`限时任务占有期限需求的 ${c.timed_pct}%。`);
    if(c.deadline_ticks) bits.push(`到期允许追至 ${c.deadline_ticks} 跳，仍受计划边界约束。`);
    bits.push(`四周期权重按 ${(c.clock_weights||[20,25,20,15]).join("∶")} 分配。`);
    if (!c.activity_response) bits.push("普通交易者不再随即时波动增加参与次数。");
    return bits.join("");
  }
  function draw(id, option) {
    const node=$(id);
    let chart=charts.get(id);
    if (!chart) {
      chart=echarts.init(node,null,{renderer:"canvas"});
      charts.set(id,chart);
    } else chart.resize();
    chart.setOption({animation:false,textStyle:{fontFamily:font,color:ink},backgroundColor:"transparent",
      tooltip:{trigger:"axis",confine:true,axisPointer:{type:"line"},textStyle:{fontSize:12}},...option},true);
    return chart;
  }
  const xaxis = (data,index=0,show=true) => ({
    type:"category", data, gridIndex:index, axisTick:{show:false}, axisLine:{lineStyle:{color:"#dce5e7"}},
    axisLabel:{show,color:grey,fontSize:11,hideOverlap:true},axisPointer:{show:true,label:{show:false}}
  });
  const yaxis = (index,min,max,more={}) => ({
    type:"value",gridIndex:index,min,max,scale:true,splitNumber:4,axisLabel:{color:grey,fontSize:11},
    splitLine:{lineStyle:{color:"#e8eeee",type:"dashed"}}, ...more
  });
  const legend = (top=4) => ({top,itemHeight:8,itemWidth:19,icon:"roundRect",textStyle:{fontSize:12,color:ink}});
  const line = (name,data,color,index=0,extra={}) => ({
    name,type:"line",data,xAxisIndex:index,yAxisIndex:index,showSymbol:false,symbolSize:4,
    itemStyle:{color},lineStyle:{width:2,color}, ...extra
  });
  const histogram = (name,data,color,index=0,extra={}) => ({
    name,type:"bar",data,xAxisIndex:index,yAxisIndex:index,barMaxWidth:16,itemStyle:{color}, ...extra
  });
  function bounds(a) {
    const low=Math.min(0,...a.map(r=>r[2])),high=Math.max(0,...a.map(r=>r[1]));
    const step=Math.max(1,Math.ceil((high-low)/15));
    return [low-step,high+step,Math.ceil(1.06*Math.max(1,...a.map(r=>r[4])))];
  }
  function rel(a) {
    return a.map(r=>r.map((v,i)=>i<4?v-a[0][0]:v));
  }
  function candles(id, raw, size, title, count=0) {
    const z=rel(raw), x=z.map((_,i)=>count?(i===count?"后续":`前 ${count-i} 根`):`${i+1} 分`);
    const marker=count&&z.length>count?{silent:true,symbol:"none",label:{show:false},lineStyle:{color:orange,type:"dashed",width:2},data:[{xAxis:count}]}:undefined;
    const [low,high,max]=size||bounds(z);
    const ret=z[z.length-1][3];
    $("title-"+id).innerHTML=`${title}<span>净变动 <b class="${ret>0?"pos":"neg"}">${signed(ret)}</b> 跳　总量 ${flat(fold(raw.map(r=>r[4])))}</span>`;
    return draw(id,{
      grid:[{left:60,right:15,top:12,height:"62%"},{left:60,right:15,top:"70%",bottom:33}],
      xAxis:[xaxis(x,0,false),xaxis(x,1)],
      yAxis:[yaxis(0,low,high),yaxis(1,0,max,{splitNumber:2,axisLabel:{color:grey,fontSize:10,formatter:v=>v>=10000?num(v/10000,1)+"万":v}})],
      axisPointer:{link:[{xAxisIndex:"all"}]},
      tooltip:{trigger:"axis",confine:true,axisPointer:{type:"cross"},formatter:p=>{
        if(!p.length) return "";
        const i=p[0].dataIndex, [o,h,l,c,v]=raw[i];
        return `${count?x[i]:"第 "+(i+1)+" 分钟"}（绝对跳数）<br>开 ${o}　收 ${c}<br>高 ${h}　低 ${l}<br>成交量 ${flat(v)} 手`;
      }},
      series:[
        {type:"candlestick",name:"价格",markLine:marker,data:z.map(([o,h,l,c])=>[o,c,l,h]),itemStyle:{color:red,color0:green,borderColor:red,borderColor0:green},barMaxWidth:15},
        histogram("成交量",raw.map(([o,,,c,v])=>({value:v,itemStyle:{color:c>o?red:c<o?green:grey,opacity:.74}})),grey,1),
      ]
    });
  }

  function market() {
    $("model").value=S.model; $("ref").value=S.ref;
    const d=D.metrics[S.model], r=D.metrics[S.ref];
    const fields=[["综合距离","distance_all",v=>num(v,3)],["强同向三连","strong_run",v=>pct(v,2)],["分钟量 P99","volume_p99",v=>flat(Math.round(v))],["量变异系数","volume_cv",v=>num(v,3)],["平均振幅（跳）","range_ticks",num]];
    $("metrics").innerHTML=fields.map(([name,key,f],i)=>
      `<div>${name}<b class="${i===0?"main":""}">${f(d[key])}</b><span>对照　${f(r[key])}</span></div>`
    ).join("");
    show("hour",`第 ${S.hour+1} / 8 小时`);
    const real=S.ref==="real";
    $("another").hidden=!real;
    const k=(S.real+S.hour)%D.real[S.code].length;
    const segment=id=>D.paths[id][S.code].slice(S.hour*60,(S.hour+1)*60);
    const a=real?D.real[S.code][k]:segment(S.ref), b=segment(S.model);
    const size=$("lock").checked?bounds([...rel(a),...rel(b)]):null;
    const left=candles("left",a,size,real?`真实 · ${date(D.days[S.code][k])} · 样本 ${k+1}`:label[S.ref]);
    const right=candles("right",b,size,label[S.model]);
    left.group=right.group="hours";
    echarts.connect("hours");
    show("caption",`${names[S.code]} · 模拟种子 ${D.seed} · 以各自首根开盘为零点 · 红涨绿跌 · 上方为全样本统计`);
    $("method").innerHTML=`<em>${label[S.model]}</em>　${explain(S.model)}`+
      (real?" 两侧分别展示一小时，不要求逐根相同。":" 两侧从相同的预热市场出发。");
    show("sample-size",`五品种等权 · 真实 ${fold(Object.values(D.real).map(a=>a.length))} 小时 · 每方案 ${D.count*D.codes.length} 场，合计 ${D.count*8*D.codes.length} 小时`);
    const rows = [...new Set([...groups[$("breakdown").value],S.model,S.ref])].filter(k=>k!=="real");
    table("comparison",["机制","综合距离 ↓","实体占比","强同向三连","振幅 / 跳","价格变化自相关","量变异系数","量与振幅相关","连续放量","分钟量 P99","极端量占比","限期完成率"],
      ["real",...rows].map(key=>{
        const m=D.metrics[key], real=key==="real";
        return [real?"truth":key===S.model?"picked":"",[
          real?label[key]:btn("model",key,label[key]),num(m.distance_all,3),pct(m.body),pct(m.strong_run,2),
          num(m.range_ticks),num(m.return_ac,3),num(m.volume_cv,3),num(m.volume_range,3),pct(m.double_rising,2),flat(Math.round(m.volume_p99)),pct(m.above_real_p99,2),pct(m.fast_fill),
        ],real?undefined:key];
      }));
    weightTable();
    sourceTable();
    flow();
  }
  function sourceTable() {
    const name=$("source-mode").value, sample=D.sources[name][S.code], unit=$("source-clock").value;
    const data=sample[unit], minute=sample.minute["1m"];
    const n=sample.simultaneous, total=n.reduce((a,b,i)=>a+b*i,0);
    show("source-caption",`${label[name]} · ${names[S.code]} · 独立审计样本 ${flat(minute.samples)} 分钟 · 只用无玩家路径`);
    table("source-table",["参考来源","样本数","参考量 P99","与本组释放量相关","与本组主动成交相关","与全市场量相关","高量时参考量","高量时市场量"],
      D.clocks.map((t,i)=>{
        const a=data[t];
        return ["",[clocks[i],flat(a.samples),flat(Math.round(a.p99[0])),
          ...[a.reference_target,a.reference_taker,a.reference_market].map(x=>num(x,3)),
          flat(Math.round(a.top_means[0])),flat(Math.round(a.top_means[3]))]];
      }));
    const method=unit==="minute"?"10 秒组按 6 次求和，5 分钟和 30 分钟组取案例中对应的真实分钟。":"按各组本根汇总。各周期时间长度不同，手数不宜直接横比。";
    show("source-note",method+`参考量来自该周期自己选中的历史案例。最后两列的高量按本行参考量最大的 1% 选出，未按模拟结果挑选。按分钟统计，四组共入选 ${total} 次，其中 ${n[1]} 分钟只有一组入选，${n[4]} 分钟四组同时入选。相关性描述同一时段的联动，不能说明因果。`);
  }
  function weightTable() {
    const act=S.part==="taker";
    chosen("portion","part",S.part);
    const rows=["rolling","equal","fast","slow"].map(key=>{
      const m=D.metrics[key], w=D.settings[key].clock_weights||[20,25,20,15];
      return [key===S.model?"picked":"",[label[key],w.join("∶"),...D.clocks.map(t=>pct(m[S.part+"_share_"+t])),
        ...(act?[pct(m.taker_share_others)]:[]),pct(m.fast_fill),num(m.distance_all,3)]];
    });
    table("weight-table",["机制","计划权重",...clocks,...(act?["普通与做市"]:[]),"限期完成率","综合距离 ↓"],rows);
    show("weight-foot",act?"每笔成交只记一次。分母是全市场成交量，分别计算四组主动吃单量和其他交易者主动成交量，不把另一侧的挂单再加一次。":"分母是四组实际下达的限期任务量，不含可选任务。起始权重还会受到参考案例量、活跃时段、取整与上限的影响。");
  }

  function flow() {
    const t=+$("flow-hour").value;
    const data=pick().minutes.slice(t*60,t*60+60);
    const calibrated=S.route==="quantile";
    const calendar=pick().calendar.slice(t*60,t*60+60);
    const col=j=>data.map(x=>x[j]);
    const due=data.map(x=>fold(x.slice(3,7)));
    const max=data.reduce((m,r,i)=>r[1]>data[m][1]?i:m,0);
    show("origin",`${label[S.route]} · ${names[S.code]} · 独立审计种子 ${D.sample} · 无玩家 · 点图例开关曲线`);
    const plot=draw("flow",{
      grid:{left:65,right:24,top:58,bottom:35},legend:legend(),
      xAxis:xaxis(data.map((_,i)=>`${i+1} 分`)), yAxis:yaxis(0,0),
      series:[
        histogram("四周期主动成交",col(7),"#8cbdb2",0,{stack:"tape"}),
        histogram("其他主动成交",col(8),"#c9d6de",0,{stack:"tape"}),
        ...(calibrated?[line("父案例原量",calendar.map(row=>row[3]),grey,0,{lineStyle:{width:1.6,type:"dotted"}})]:[]),
        line(calibrated?"分位校正量":"真实日程量",col(1),orange,0,{lineStyle:{width:1.6,type:"dashed"}}),
        line("限期释放",due,blue),line("总成交量",col(9),green),
      ]
    });
    function explainMinute(i) {
      const row=data[i];
      const [local,ref]=row;
      table("origin-table",["释放分钟","日程量","四组新任务","当分主动","当分挂单成交","以后主动","以后挂单成交","最终过期"],
        [["picked",[i+1,flat(ref),flat(due[i]),...[11,12,13,14,10].map(j=>flat(row[j]))]]]);
      const [symbol,day,minute,raw]=calendar[i];
      show("flow-note",`点图中任一列核对任务去向。日程来源为 ${symbol}，交易日 ${date(day)} ${time(minute)}。该分钟的 1 分钟检索案例量为 ${flat(local)} 手，${calibrated?`父案例原量 ${flat(raw)} 手，分位校正后为 ${flat(ref)} 手。`:S.route==="parent"?"日程量来自 30 分钟组已选案例的对应分钟。":S.route==="matched"?"日程量取自与父案例放量节奏相似的真实半小时。":"日程量独立抽自真实历史。"}上表跟踪新释放的限期任务到期为止，同组按先释放先成交归属。全市场本分钟共成交 ${flat(row[9])} 手，按主动方计算，四组贡献 ${flat(row[7])} 手（含此前释放的 ${flat(row[15])} 手），其余交易者贡献 ${flat(row[8])} 手。挂单成交已有对手方，不能再加一次。`);
    }
    const zr=plot.getZr();
    if(plot.minuteClick) zr.off("click",plot.minuteClick);
    plot.minuteClick=e=>{
      const p=[e.offsetX,e.offsetY];
      if(plot.containPixel({gridIndex:0},p)) explainMinute(Math.max(0,Math.min(59,Math.round(plot.convertFromPixel({xAxisIndex:0},p[0])))));
    };
    zr.on("click",plot.minuteClick);
    explainMinute(max);
  }

  function unpack(block) {
    const first=block[0], result=[];
    let o=first;
    for(let i=1;i<block.length;i+=4) {
      const c=first+block[i+2];
      result.push([o,first+block[i],first+block[i+1],c,block[i+3]]);
      o=c;
    }
    return result;
  }

  function historyCharts(e, pair, phase) {
    const point=pair[phase], c=point.case, n=+$("history-length").value;
    const a=unpack(pair[0].past), b=unpack(e.history[S.clock][String(c.row)]);
    if(phase) {a.shift();a.push(point.closed);}
    const x=a.slice(-n), y=b.slice(-n);
    const compare=$("following").checked;
    if (compare) { x.push(point.after);y.push(c.ohlcv); }
    const from=candles("sim",x,null,"模拟市场",n);
    const to=candles("source",y,null,"历史案例",n);
    from.group=to.group="examples";
    echarts.connect("examples");
    const next=r=>`${signed(r[3]-r[0])} 跳、${flat(r[4])} 手`;
    show("after-note", "各自以图中首根开盘为零点，纵轴独立。缩短显示范围不会改变检索。"+
        (compare?`虚线位置是未参与检索的后续一根。模拟市场 ${next(point.after)}，历史案例 ${next(c.ohlcv)}。`:"当前只画检索时已知的行情。"));
  }

  function search() {
    show("hold-caption",`${flat(D.n)} 个真实收线时点 · 按品种与周期等权 · 检索所得的计划量评分`);
    table("holdout",["检索方式",...clocks,"等权均值 ↓","相对独立检索的差值区间"],Object.entries(D.holdout.all).map(([k,v])=>
      [k==="adaptive"?"picked":k==="free"?"truth":"",[label[k],...D.clocks.map(c=>num(D.holdout[c][k].allocated,4)),num(v.allocated,4),
        k==="free"?"基准":v.minus_free_95.allocated.map(x=>signed(x,4)).join("　至　")]]));
    const phase=+$("phase").value;
    const e=root();
    const cases=e.forks[S.search] ? e.forks[S.search][S.side].decisions : e.searches[S.search][S.side];
    const record=cases[S.clock][phase], c=record.case, z=c.search;
    show("case-info",`${label[S.search]} · 种子 ${D.sample}`);
    const link=z.link;
    const extra=[];
    if(link) {
      extra.push(`上级选中 #${link.parent_row}，本段位于第 ${link.offset+1} 个子周期。`);
      if(link.options>1) extra.push(`在 ${link.options} 个父候选中重新排序。`);
      extra.push(`按上级原案例应取 #${link.aligned_row}。`);
      if(link.via!=null && link.via!==link.parent_row) extra.push(`本次沿用了另一个父候选 #${link.via} 的子段。`);
    }
    extra.push(`全局候选中抽到 #${z.fresh_row}，最终采用 #${c.row}。`);
    if(c.session)extra.push(`该时段共同日程的成交量为 ${flat(c.session.volume)} 手${S.clock===0?"（所在整分钟）":""}。`);
    if(z.activity)extra.push(`共同量来自 #${z.activity[0]}，原始量 ${flat(z.activity[1])} 手。`);
    show("selection-note",extra.join("")+" 上表用相同的真实输入评分。下图切换方案会切换整个模拟市场，此前的实际收线也会不同。");
    historyCharts(e,cases[S.clock],phase);
    const actual=record.signature, donor=e.archive[S.clock][String(c.row)];
    const split=(values,i)=>values.filter((_,k)=>k%3===i).map(x=>x/24);
    const reason=z.link?.deviation;
    show("macd-info",`${label[S.search]} · ${names[S.code]} · ${phase?sideName()+"后":"计划锁定时"} · 采用 ${c.contract} 在 ${date(c.day)} ${time(c.ms)} 的案例 #${c.row}`);
    info("case-meta",[
      ["选择", (why[z.reason]||z.reason)+(reason?" · "+(why[reason]||reason):"")],
      ["短期距离",flat(z.compact2)],["长曲线贡献",flat(Math.floor(z.macd2/8))],["总距离",flat(c.distance2)],["参考上限",flat(z.cutoff2)],
      ["案例下一根量",flat(c.ohlcv[4])+" 手"],
    ]);
    const x=Array.from({length:120},(_,i)=>`前 ${120-i} 根`);
    const m=Math.ceil(Math.max(...donor.map(Math.abs),...actual.map(Math.abs))/24*1.1);
    const sets=(a,i)=>[
      histogram("柱值",split(a,2).map(v=>({value:v,itemStyle:{color:v>=0?"#e6a29a":"#80b8a9"}})),grey,i),
      line("DIF",split(a,0),blue,i),line("DEA",split(a,1),orange,i)
    ];
    draw("signature",{
      title:["模拟市场收线前","历史案例此前"].map((text,i)=>({text,left:15,top:i===0?4:"49%",textStyle:{color:ink,fontSize:13,fontWeight:500}})),
      legend:{...legend(4),right:16},axisPointer:{link:[{xAxisIndex:"all"}]},
      grid:[{left:48,right:20,top:"10%",height:"33%"},{left:48,right:20,top:"58%",height:"33%"}],
      xAxis:[xaxis(x,0,false),xaxis(x,1)],yAxis:[yaxis(0,-m,m),yaxis(1,-m,m)],
      tooltip:{trigger:"axis",confine:true,valueFormatter:v=>num(v,3)},
      series:[...sets(actual,0),...sets(donor,1)],
    });
  }

  function impact() {
    const e=pick(), a=e.idle, b=e[S.side];
    const size=Math.abs(b.player), n=S.min*6, anchor=b.bars[0][0];
    const path=w=>[0,...w.bars.slice(0,n).map(r=>r[3]-anchor)];
    const volume=w=>[0,...w.bars.slice(0,n).map(r=>r[4])];
    const names=["无玩家",sideName()];
    show("pulse-caption",`${label[S.route]} · 玩家在第 61 分钟开始时发出 ${flat(e.size)} 手，实际成交 ${flat(size)} 手 · 价格相对入场前，成交量按 10 秒汇总`);
    const x=Array.from({length:n+1},(_,i)=>sec(i*10));
    const ticks=b.bars[n-1][3]-a.bars[n-1][3];
    draw("pulse",{
      grid:[{left:60,right:26,top:48,height:"48%"},{left:60,right:26,top:"70%",bottom:35}],
      legend:legend(),axisPointer:{link:[{xAxisIndex:"all"}]}, xAxis:[xaxis(x,0,false),xaxis(x,1)],
      yAxis:[yaxis(0,undefined,undefined,{name:"跳",nameGap:10}),yaxis(1,0,undefined,{splitNumber:2,name:"手",nameGap:8})],
      series:[
        line(names[0],path(a),grey),line(names[1],path(b),green),
        histogram(names[0],volume(a),"#acbbc5",1),histogram(names[1],volume(b),"#53a496",1),
      ]
    });
    table("reaction",["收线后","已锁定案例","无玩家 → 下根","有玩家 → 下根","收盘差 / 跳","下根限期买量","下根限期卖量","可选买 / 卖"],
      clocks.map((clock,i)=>{
        const [now,x]=a.decisions[i], y=b.decisions[i][1];
        const change=j=>x.total[j]===y.total[j]?flat(y.total[j]):flat(x.total[j])+" → "+flat(y.total[j]);
        return [x.case.row!==y.case.row?"picked":"",[clock,"#"+now.case.row,"#"+x.case.row,"#"+y.case.row,
            signed(y.closed[3]-x.closed[3]),change(0),change(1),change(2)+" / "+change(3)]];
      }));
    show("pulse-sample",`每方案 ${Object.values(D.probes)[0].pairs} 次买卖冲击 · 上图两条路径在 ${S.min} 分钟时的收盘差为 ${signed(ticks)} 跳`);
    table("switches",["机制","有成交的冲击",...clocks],Object.entries(D.probes).map(([k,r])=>
      [k===S.route?"picked":"",[label[k],`${r.filled_pairs} 次，共 ${r.pairs} 次`,...D.clocks.map(t=>{
        const c=r.times[t].changed;
        return `换例 ${c.changed_case} 次 · 改量 ${c.changed_budget} 次`;
      })]]));
  }

  function cumulative(items,k,s,release) {
    const path=Array(120).fill(0);
    for (const [t,task,side,q] of items) if(task===k && side===s) {
      if(release) path.fill(q,t);
      else path[t]+=Math.abs(q);
    }
    if(!release) for(let i=1;i<path.length;i++) path[i]+=path[i-1];
    return path;
  }
  function fills(w,k,s) {
    return w.events.filter(r=>r[1]===k && r[2]===s);
  }
  function evaluation(w,k,s) {
    const events=fills(w,k,s), goal=w.goal[k][s];
    const taker=fold(events.map(v=>Math.max(v[3],0))), maker=fold(events.map(v=>Math.max(-v[3],0)));
    const ref=k<2?w.anchor:w.limits[k][s];
    const gain=fold(events.map(v=>Math.abs(v[3])*(1-2*s)*(ref-v[4])));
    const penalty=k<2?w.penalty[k][s]*(goal-taker-maker):0;
    return {taker,maker,total:taker+maker,score:gain-penalty,gain,penalty};
  }

  function capacity() {
    const e=pick(), t=+$("elapsed").value;
    const b=e[S.side].ledger, base=e.idle.ledger;
    const limits=b.limits.flat(), lo=Math.max(1,Math.min(...limits)-1), hi=Math.max(...limits)+1;
    const prices=Array.from({length:hi-lo+1},(_,i)=>lo+i);
    const estimate=(ledger,s,p)=>ledger.remaining[t-1].reduce((q,r,i)=>{
      const compatible=s?p>=ledger.limits[i][s]:p<=ledger.limits[i][s];
      return q+(compatible?r[s]:0);
    },0);
    const curve=(ledger,s,ref)=>{
      const pen=s?green:red;
      return line((s?"卖量":"买量")+(ref?" · 无玩家":" · 有玩家"),prices.map(p=>estimate(ledger,s,p)),pen,0,{
        step:"end",lineStyle:{color:pen,width:ref?1.8:2.6,opacity:ref?0.7:1,type:ref?"dashed":"solid"}
      });
    };
    const all=[curve(b,0,false),curve(b,1,false),curve(base,0,true),curve(base,1,true)];
    const max=Math.max(1,...all.flatMap(r=>r.data));
    $("when").value=num(t/2,1)+" 秒";
    show("capacity-info",`基准价 ${b.anchor} 跳处 · 当前可接受买量 ${flat(estimate(b,0,b.anchor))} 手，卖量 ${flat(estimate(b,1,b.anchor))} 手`);
    draw("capacity",{
      grid:{left:56,right:32,top:65,bottom:44}, legend:legend(),
      xAxis:{...xaxis(prices.map(String)),name:"价格 / 跳",nameLocation:"middle",nameGap:26,boundaryGap:false},
      yAxis:yaxis(0,0,Math.ceil(max*1.1),{name:"手",minInterval:1}),
      series:all
    });
  }

  function execution() {
    capacity();
    const e=pick(), a=e.idle.ledger, b=e[S.side].ledger, s=S.trade, k=S.task;
    show("ledger-info",`${label[S.route]} · 初始价 ${b.anchor} 跳 · 短任务每 ${b.window/2} 秒到期 · 选择任意一行查看释放、成交与计分过程`);
    table("ledger",["任务","目标量","价格边界","单次挂量上限","无玩家成交","有玩家成交","其中主动 / 挂单","价差得分","未完成扣分","净得分"],tasks.map((name,j)=>{
      const x=evaluation(a,j,s), y=evaluation(b,j,s);
      return [k===j?"picked":"",[btn("task",j,name),flat(b.goal[j][s]),(s?"≥ ":"≤ ")+b.limits[j][s],j?flat(b.display[s]):"—",x.total,y.total,
        y.taker+" / "+y.maker,signed(y.gain),y.penalty,signed(y.score)],j];
    }));
    const x=Array.from({length:120},(_,i)=>num((i+1)/2,1)+" 秒");
    const traces=[line("已释放任务",cumulative(b.due,k,s,true),blue,0,{step:"end"}),
      line("无玩家成交",cumulative(a.events,k,s,false),grey,0,{step:"end"}),
      line("有玩家成交",cumulative(b.events,k,s,false),green,0,{step:"end"})];
    if(k===0) traces[0].markLine={silent:true,symbol:"none",label:{formatter:"到期",fontSize:11},lineStyle:{color:orange,type:"dashed"},
      data:Array.from({length:120/b.window-1},(_,i)=>({xAxis:b.window*(i+1)-1}))};
    draw("timeline",{legend:legend(),grid:{left:54,right:30,top:57,bottom:36},
      xAxis:xaxis(x), yAxis:yaxis(0,0,Math.max(1,b.goal[k][s]),{minInterval:1,name:"手"}),series:traces});
    const val=evaluation(b,k,s);
    const ref=k<2?b.anchor:b.limits[k][s];
    const delta=k<2?b.penalty[k][s]:0;
    show("ledger-note",`${tasks[k]} · ${s?"卖出":"买入"}。每成交一手，相对 ${ref} 跳的基准价每改善一跳得一分。未完成 ${b.goal[k][s]-val.total} 手，每手扣 ${delta} 分。本图为累计量，短期限任务到期的余量不会转到下一个窗口。`);
    const trades=fills(b,k,s);
    $("details").open=false;
    show("trade-caption",`查看有玩家时的 ${trades.length} 笔成交`);
    table("events",["半秒区间起点","成交方式","单笔手数","成交价 / 跳","价差得分"],trades.map(([t,,,q,p])=>["",[
      num(t/2,1)+" 秒",q>0?"主动成交":"挂单成交",Math.abs(q),p,signed(Math.abs(q)*(ref-p)*(1-2*s))
    ]]));
    show("matched-caption",`${label[D.main]} · 另做 ${D.markets} 场配对测试 · 固定案例、数量和节奏，重新锚定价格 · 得分按每手任务平均`);
    const keys=["short","timed","near","middle","deep","deadline"];
    table("matched",["组别","直接吃单完成率","先等后追完成率","其中挂单完成","直接吃单得分","先等后追得分","得分差的 95% 区间"],keys.map((key,i)=>{
      const z=D.scores[key], base=z.reference, m=z.matched;
      return [key==="timed"?"picked":"",[tasks[i]||"两类期限合计",pct(base.filled),pct(m.filled),pct(m.resting),
        num(base.score,3),num(m.score,3),z.matched_minus_reference_95.score.map(v=>signed(v,3)).join("　至　")]];
    }));
  }

  function stability() {
    const sample=D.stability, blocks=sample.blocks, n=+$("block").value;
    const ref=$("tail-control").value, focus=n<0?blocks:[blocks[n]];
    const start=n<0?0:n*30, rows=focus.flatMap(b=>b.bars), z=rel(rows);
    const from=focus.flatMap(b=>b.original), mapped=focus.flatMap(b=>b.mapped);
    const tape=rows.map(r=>r[4]), control=focus.flatMap(b=>b.controls[ref]);
    const limit=sample.threshold, count=a=>a.filter(q=>q>=limit).length;
    const avg=a=>flat(Math.round(fold(a)/a.length)), x=tape.map((_,i)=>(i+start+1)+" 分");
    const size=b=>b.bars.map(r=>r[4]);
    const title=n<0?"全部 8 小时":`第 ${start+1} 至 ${start+30} 分钟`;
    show("tail-caption",`${names[sample.code]} · 复验种子 ${sample.seed} · 无玩家 · ${title} · 按各段第一根开盘归零`);
    const cards=[
      ["本段平均成交量",avg(tape)+" 手","对照 "+avg(control)+" 手"],
      ["过线分钟",count(tape)+" / "+rows.length,"对照 "+count(control)+" / "+rows.length],
      ["真实分钟量 P99",flat(Math.round(limit))+" 手","按品种固定门槛"],
      ["案例平均量",avg(from)+" 手","分位校正后 "+avg(mapped)+" 手"],
      ["本段收盘变化",signed(z.at(-1)[3])+" 跳","最高量 "+flat(Math.max(...tape))+" 手"]
    ];
    $("tail-summary").innerHTML=cards.map(([name,value,note])=>
      `<div>${name}<b>${value}</b><span>${note}</span></div>`).join("");
    draw("tail-chart",{
      grid:[{left:70,right:22,top:60,height:"36%"},{left:70,right:22,top:"57%",bottom:37}],
      legend:{...legend(),type:"scroll"},
      tooltip:{trigger:"axis",confine:true,axisPointer:{type:"cross"},formatter:p=>{
        if(!p.length)return "";
        const i=p[0].dataIndex,b=blocks[Math.floor((i+start)/30)],r=z[i];
        return [`第 ${i+start+1} 分钟 · 案例 #${b.row}`,`${b.contract}　${date(b.day)} ${time(b.ms)} 起`,
          `开 ${r[0]}　高 ${r[1]}　低 ${r[2]}　收 ${r[3]}`,
          "实际成交　"+flat(tape[i])+(tape[i]>=limit?"　超过门槛":""),
          "父案例原量　"+flat(from[i]),"校正后　"+flat(mapped[i]),"对照成交　"+flat(control[i])].join("<br>");
      }},
      xAxis:[xaxis(x,0,false),xaxis(x,1)],axisPointer:{link:[{xAxisIndex:"all"}]},
      yAxis:[yaxis(0,undefined,undefined,{name:"跳",nameGap:8}),yaxis(1,0,undefined,{name:"手",nameGap:8})],
      series:[
        {type:"candlestick",name:"分位校正 · 200%",data:z.map(r=>[r[0],r[3],r[2],r[1]]),
          itemStyle:{color:red,color0:green,borderColor:red,borderColor0:green},barMaxWidth:16},
        histogram("市场成交",tape.map(value=>({value,itemStyle:{color:value>=limit?red:"#b2ceca"}})),green,1,{
          markLine:{symbol:"none",silent:true,lineStyle:{type:"dashed",color:red},label:{position:"insideEndTop",formatter:"真实 P99"},data:[{yAxis:limit}]}
        }),
        line("父案例原量",from,grey,1,{lineStyle:{width:1.4,type:"dotted"}}),
        line("分位校正量",mapped,orange,1,{lineStyle:{width:1.5}}),
        line("对照成交",control,blue,1,{lineStyle:{width:1.5}})
      ]
    });
    table("tail-blocks",["模拟分钟","父案例","历史交易日","历史起点","原始均量","校正均量","市场均量","对照均量","过线分钟","收盘变化 / 跳"],
      blocks.map((b,i)=>[i===n?"picked":"",[
        btn("block",i,`${i*30+1} 至 ${i*30+30}`),"#"+b.row,date(b.day),b.contract+" "+time(b.ms),
        avg(b.original),avg(b.mapped),avg(size(b)),avg(b.controls[ref]),b.over,signed(b.bars.at(-1)[3]-b.bars[0][0])
      ],i]));
    const peak=fold(blocks.map(b=>b.over));
    show("tail-note",`全程共 ${peak} 分钟达到真实成交量门槛，红色成交柱标出这些分钟。16 次检索选中 ${new Set(blocks.map(b=>b.row)).size} 个案例，来自 ${new Set(blocks.map(b=>b.day)).size} 个交易日。下表可切换到其中一个半小时。对照路径使用相同的起始盘口和种子，沿途会重新选例。`);
  }

  const periods=D.stability.blocks.map((_,i)=>i);
  opts("block",[-1,...periods],i=>i<0?"全部 8 小时":`第 ${30*i+1} 至 ${30*i+30} 分钟`);
  opts("tail-control",["strong_parent","quantile","parent","matched"],k=>label[k]);
  $("block").onchange=$("tail-control").onchange=stability;

  const renders={market,search,impact,tasks:execution,stability};
  function render() {
    chosen("nav","tab",S.tab); chosen("products","code",S.code);
    chosen("scale","min",S.min); chosen("direction","side",S.side);
    chosen("task-side","trade",S.trade);
    document.querySelectorAll("[data-clock]").forEach(b=>b.setAttribute("aria-pressed",String(+b.dataset.clock===S.clock)));
    for(const key of Object.keys(renders)) $(key).hidden=S.tab!==key;
    $("shared-controls").hidden=S.tab==="stability";
    $("case-controls").hidden=S.tab==="market";
    $("model-controls").hidden=S.tab!=="market";
    $("route-label").hidden=S.tab==="search";
    show("case-info",`种子 ${D.sample} · 订单 ${flat(pick().size)} 手`);
    renders[S.tab]();
  }
  $("products").innerHTML=D.codes.map(k=>btn("code",k,names[k])).join("");
  document.querySelector(".clock").innerHTML=clocks.map((c,i)=>btn("clock",i,c)).join("");
  opts("model",controls,k=>label[k]);
  opts("ref",["real",...controls],k=>label[k]);
  const hours=Array.from({length:8},(_,i)=>i);
  opts("flow-hour",hours,i=>"第 "+(i+1)+" 小时");
  function busiestHour() {
    const busy=pick().minutes.reduce((m,r,i,a)=>r[1]>a[m][1]?i:m,0);
    $("flow-hour").value=Math.floor(busy/60);
  }
  function setRoute(key) {
    S.route=S.search=key;
    $("route").value=$("flow-model").value=$("case-mode").value=key;
    busiestHour();
  }
  for(const id of ["route","flow-model"]) {
    opts(id,Object.keys(root().forks),k=>label[k]);
    $(id).value=S.route;
    $(id).onchange=()=>{setRoute($(id).value);render();};
  }
  busiestHour();
  $("flow-hour").onchange=flow;
  opts("source-mode",Object.keys(D.sources),k=>label[k]);
  $("source-mode").value=D.main;
  $("source-mode").onchange=sourceTable;
  $("source-clock").onchange=sourceTable;
  $("elapsed").oninput=capacity;
  function setModel(name) {
    S.model=name;
    if (D.sources[name]) $("source-mode").value=name;
    if (root().forks[name]) setRoute(name);
  }
  $("model").onchange=()=>{setModel($("model").value);market();};
  $("ref").onchange=()=>{S.ref=$("ref").value;market();};
  $("breakdown").onchange=market;
  opts("case-mode",[...Object.keys(root().forks),...Object.keys(D.holdout.all)],k=>label[k]);
  $("case-mode").onchange=()=>{
    S.search=$("case-mode").value;
    if(root().forks[S.search]) setRoute(S.search);
    search();
  };
  $("following").onchange=search;
  $("history-length").onchange=search;
  $("lock").onchange=market; $("phase").onchange=search;
  $("prev").onclick=()=>{S.hour=(S.hour+7)%8;market();};
  $("next").onclick=()=>{S.hour=(S.hour+1)%8;market();};
  $("another").onclick=()=>{S.real=(S.real+1)%D.real[S.code].length;market();};
  document.addEventListener("click",evt=>{
    const tab=evt.target.closest("[data-tab]");
    if (tab) {
      location.hash="view-"+tab.dataset.tab;
      return;
    }
    const target=evt.target.closest("button");
    if(target?.dataset.part) {S.part=target.dataset.part;weightTable();return;}
    if(target) for(const key of ["code","side","trade","clock","min"]) {
      if(Object.hasOwn(target.dataset,key)) {
        S[key]=typeof S[key]==="string"?target.dataset[key]:+target.dataset[key];
        if(key==="code") {S.real=0;busiestHour();}
        render(); return;
      }
    }
    const row=evt.target.closest("tr[data-id]");
    if(!row)return;
    if(row.closest("#comparison")) setModel(row.dataset.id);
    else if(row.closest("#ledger")) S.task=+row.dataset.id;
    else if(row.closest("#tail-blocks")) $("block").value=row.dataset.id;
    render();
    if(S.tab==="market" || S.tab==="stability") window.scrollTo({top:0});
  });
  let resizeId;
  window.addEventListener("resize",()=>{
    cancelAnimationFrame(resizeId);
    resizeId=requestAnimationFrame(()=>charts.forEach((view,id)=>{if($(id).clientWidth)view.resize();}));
  });
  function route() {
    const tab=location.hash.slice(6);
    S.tab=Object.hasOwn(renders,tab)?tab:"market";
    render();
  }
  window.addEventListener("hashchange",route);
  route();
})();
