/* global echarts, marketStudy, caseLibrary */
"use strict";
const $ = id => document.getElementById(id);
const names = {v:"PVC",l:"塑料",pp:"聚丙烯",p:"棕榈油",bu:"沥青"};
const up = "#d44148", down = "#00836b", amber = "#be7400", blue = "#3169c6";
const nf = new Intl.NumberFormat("zh-CN");
const fmt = n => nf.format(n);
const pct = n => (100*n).toFixed(1)+"%";
const signed = n => (n > 0 ? "+" : "") + n;
const pad = n => String(n).padStart(2,"0");
const date = d => String(d).replace(/^(\d{4})(\d\d)(\d\d)$/,"$1-$2-$3");
const time = ms => [ms/3600000,ms/60000%60,ms/1000%60].map(x=>pad(Math.floor(x))).join(":");
const period = n => n < 60 ? n+" 秒" : Math.floor(n/60)+" 分钟"+(n%60?" "+(n%60)+" 秒":"");
const signedTime = n => n===0 ? "冲击当刻" : (n>0 ? "冲击后 " : "冲击前 ")+period(Math.abs(n));
const clocks = ["10 秒","1 分钟","5 分钟","30 分钟"];
const roles = ["急买","急卖","缓买","缓卖"];
const sides = {idle:"无操作",buy:"玩家买入",sell:"玩家卖出"};
const labels = {before:"旧版检索",after:"新版四周期",real:"真实行情"};
const colors = {before:"#8797a9",after:"#0c7e76",real:"#456fae"};
const active = new URLSearchParams(location.search);
let code = active.get("code") || "p", source = "buy", frame = 0, offset = 1;
let charts = [];
let mode = "market", caseStudy, span = 30;
const variantTitles={
  "eval-old":"旧版检索",
  "eval-execution":"新执行与实时报价",
  "eval-curve":"加长 MACD",
  "eval-chain":"加条件续用",
  "eval-follow":"长 MACD 与条件续用",
  "eval-market":"按 30 秒放量调整",
  "eval-relative":"本周期量级 · 全部跟价",
  "eval-final":"分散报价 · 固定参与",
  "eval-response":"分散报价 · 随波动参与"
};
function selectVariant() {
  const m=marketStudy;
  const settings=Object.keys(m.paths).filter(v=>v!=="before");
  $("variantControl").hidden=settings.length===1;
  const name=k=>variantTitles[k==="after"?m.selected:k]||"新版四周期";
  options("variant",settings.map(k=>[k,name(k)]),"after");
  $("variant").onchange=()=>{overview();renderMarket();};
}
function setupLibrary() {
  const catalog=caseLibrary.probes, ids=Object.keys(catalog);
  for (const data of Object.values(catalog)) {
    for (const arm of Object.values(data.arms)) {
      for (const block of arm.records) {
        let prev;
        for (const k of Object.keys(block).map(Number).sort((a,b)=>a-b)) {
          const current=block[k].seen;
          if(prev)for (const field of ["bars","macd"])current[field]=prev[field].slice(1).concat(current[field]);
          prev=current;
        }
      }
    }
  }
  const current=ids.includes(code)?code:caseLibrary.primary;
  caseStudy=catalog[current];
  options("caseCode",ids.map(k=>[k,names[k]]),current);
  $("caseControl").hidden=ids.length===1;
  $("caseCode").onchange=()=>{caseStudy=catalog[$("caseCode").value];renderCase();};
}

function buttons(id, items, selected, onChange) {
  const holder = $(id);
  holder.replaceChildren();
  for (const [value,label] of items) {
    const b = document.createElement("button");
    b.textContent = label;
    b.setAttribute("aria-pressed",String(value===selected));
    b.onclick=()=>{onChange(value);};
    holder.appendChild(b);
  }
}
function options(id, pairs, value) {
  $(id).replaceChildren(...pairs.map(([v,text])=>new Option(text,v)));
  $(id).value = String(value);
}
function table(id, headers, rows, emphasis=-1) {
  const tr=(r,tag,i)=>`<tr class="${i===emphasis?"emphasis":""}">${r.map(v=>`<${tag}>${v}</${tag}>`).join("")}</tr>`;
  $(id).innerHTML=`<thead>${tr(headers,"th",-2)}</thead><tbody>${rows.map((r,i)=>tr(r,"td",i)).join("")}</tbody>`;
}
function card(title,subtitle,stats,accent) {
  return `<article class="paper"><div class="chartHead" style="--accent:${accent}">
  <div class="row"><h3>${title}</h3><span class="sub">${subtitle}</span></div>
  <div class="stats">${stats.map(([k,v])=>`<span>${k} <b>${v}</b></span>`).join("")}</div></div>
  <div class="chart" role="img" aria-label="${title}量价图"></div></article>`;
}
function dispose() {
  echarts.disconnect("tape");
  charts.forEach(c=>c.dispose());
  charts=[];
}
function priceRange(bars) {
  const opening = bars[0][0];
  return [Math.min(...bars.map(b=>b[2]))-opening,Math.max(...bars.map(b=>b[1]))-opening,Math.max(...bars.map(b=>b[4]))];
}
function plot(dom, bars, macd, limits, highlight=null) {
  const chart=echarts.init(dom,null,{renderer:"canvas"});
  chart.group="tape";
  charts.push(chart);
  const reference=bars[0][0];
  const axisLabels=bars.map((_,i)=>macd ? (i===120?"下一根":String(i-120)) : String(i+1));
  if(macd)axisLabels.splice(120,0,"");
  const seriesData=data=>{if(macd)data.splice(120,0,"-");return data;};
  const grids=macd ? [[6,42],[55,14],[77,16]] : [[6,57],[73,19]];
  const [low,high,volume]=limits || priceRange(bars);
  const gap=Math.max(1,Math.ceil((high-low)*.07));
  const axis={axisLine:{show:false},axisTick:{show:false},axisLabel:{fontSize:10,color:"#637383",hideOverlap:true}};
  const xAxis=grids.map((_,i)=>({
    ...axis,type:"category",gridIndex:i,boundaryGap:true,data:axisLabels,
    axisPointer:{show:true,label:{show:false},lineStyle:{color:"#637887",width:1}},
    axisLabel:{...axis.axisLabel,show:i===grids.length-1,interval:macd?19:9,showMaxLabel:true,margin:6},
    splitLine:{show:true,interval:macd?19:9,lineStyle:{color:"#f0f3f5"}}
  }));
  const yAxis=grids.map((_,i)=>({
    ...axis,type:"value",gridIndex:i,scale:true,splitNumber:i===0?5:2,
    ...(i===0?{min:reference+low-gap,max:reference+high+gap,minInterval:1}:
      i===1?{min:0,max:Math.max(1,Math.ceil(volume*1.04)),minInterval:1}:{}),
    axisLabel:{...axis.axisLabel,formatter:v=>i===1&&v>=1000?(v/1000).toFixed(1)+"k":i===2?String(+v.toFixed(2)):String(v)},
    splitLine:{show:true,lineStyle:{color:"#eaf0f4"}},
    axisPointer:{show:false}
  }));
  const divider=macd?{
    markLine:{symbol:"none",silent:true,label:{show:false},lineStyle:{color:"#8aa0b1",type:"dashed",width:1},data:[{xAxis:120}]}  }:{};
  const series=[
    {type:"candlestick",data:seriesData(bars.map(([o,h,l,c])=>[o,c,l,h])),xAxisIndex:0,yAxisIndex:0,
      itemStyle:{color:up,color0:down,borderColor:up,borderColor0:down,borderColorDoji:"#6b7783"},
      barMaxWidth:14,emphasis:{disabled:true},...divider},
    {type:"bar",data:seriesData(bars.map(([o,,,c,v])=>({value:v,itemStyle:{color:c===o?"#899bab":c>o?up:down,opacity:.78}}))),
      barWidth:"64%",xAxisIndex:1,yAxisIndex:1,...divider}
  ];
  if(highlight) {
    // Use grid boundaries. A bar-axis markArea may snap to major ticks.
    for(const i of [0,1])series.push({
      type:"custom",xAxisIndex:i,yAxisIndex:i,silent:true,z:0,
      data:[highlight.first],encode:{x:0,y:-1},tooltip:{show:false},
      renderItem:({coordSys:g})=>{
        const unit=g.width/bars.length;
        return {type:"rect",silent:true,
          shape:{x:g.x+unit*highlight.first,y:g.y,
            width:unit*(highlight.last-highlight.first+1),height:g.height},
          style:{fill:"rgba(227,161,36,.19)"}};
      }
    });
  }
  if(macd) {
    const line=(n,color)=>({type:"line",xAxisIndex:2,yAxisIndex:2,showSymbol:false,
      lineStyle:{color,width:1.45},data:[...macd.map(v=>v[n]),null]});
    series.push({type:"bar",xAxisIndex:2,yAxisIndex:2,barWidth:"72%",
      data:[...macd.map(m=>({value:m[2],itemStyle:{color:m[2]>=0?up:down,opacity:.67}})),null],...divider},
      line(0,amber),line(1,blue));
  }
  chart.setOption({
    animation:false,textStyle:{fontFamily:'"Segoe UI","Microsoft YaHei",sans-serif'},
    axisPointer:{link:[{xAxisIndex:"all"}],triggerOn:"mousemove|click"},
    grid:grids.map(([top,height])=>({top:top+"%",height:height+"%",left:52,right:20})),
    xAxis,yAxis,series,
    tooltip:{trigger:"axis",confine:true,transitionDuration:0,padding:[8,11],
      axisPointer:{type:"line"},textStyle:{fontSize:12,color:"#173346"},
      formatter(params) {
        if(!params.length)return "";
        const pos=params[0].dataIndex;
        if(macd && pos===120)return "";
        const i=macd && pos===121 ? 120 : pos;
        const [o,h,l,c,v]=bars[i];
        const label=macd?(i===120?"事后 · 下一根":`决策前第 ${120-i} 根`):`第 ${i+1} 分钟`;
        return `<b>${label}</b><br>开 ${o}　收 ${c}　${signed(c-o)} 跳<br>高 ${h}　低 ${l}　量 ${fmt(v)}`+
          (macd?.[i]?`<br>DIF ${macd[i][0].toFixed(2)}　DEA ${macd[i][1].toFixed(2)}<br>柱 ${macd[i][2].toFixed(2)}`:"");
      }},
    graphic:(macd?["价格 · 跳","成交量 · 手","MACD"]:["价格 · 跳","成交量 · 手"]).map((text,i)=>({
      type:"text",left:54,top:(grids[i][0]-4)+"%",silent:true,style:{text,fontSize:10,fill:"#526577"}
    }))
  });
}

function unpack(data) {
  const first=data[0];
  let open=first;
  return Array.from({length:60},(_,i)=>{
    const j=4*i+1, close=first+data[j+2];
    const bar=[open,first+data[j],first+data[j+1],close,data[j+3]];
    open=close;
    return bar;
  });
}
function local(bars) {
  let range=0,body=0,lots=0;
  for(const [o,h,l,c,v] of bars){range+=h-l;body+=Math.abs(c-o);lots+=v;}
  return [["实体占比",pct(range?body/range:0)],["均幅",(range/60).toFixed(1)+" 跳"],["成交",fmt(lots)]];
}
function marketMenus() {
  const data=marketStudy;
  if(!data.codes.includes(code))code=data.codes[0];
  buttons("products",data.codes.map(k=>[k,names[k]]),code,k=>{
    code=k;marketMenus();renderMarket();
  });
  const seed=Number($("seed").value)||data.seed;
  const hour=Number($("hour").value)||0;
  options("seed",Array.from({length:data.count},(_,i)=>[data.seed+i,data.seed+i]),seed);
  options("hour",Array.from({length:8},(_,i)=>[i,`第 ${i+1} 小时`]),hour);
  const series=data.real[code];
  options("real",series.dates.map((d,i)=>[i,`${date(d).slice(5)} · #${i+1}`]),((seed-data.seed)*8+hour)%series.hours.length);
}
let found=null;
function eventWindows(rows, kind) {
  const windows=[];
  for(let index=0;index<rows.length;index++) {
    const bars=unpack(rows[index]);
    const delta=bars.map(([o,,,c])=>c-o);
    for(let i=0;i<58;i++) {
      const k=i+2;
      if(kind==="volume") {
        const a=bars[i][4],b=bars[i+1][4],c=bars[k][4];
        if(a<b && b<c && c>=a*2)windows.push({index,first:i,last:k});
        continue;
      }
      const sign=Math.sign(delta[i]);
      if(sign===0||delta[i+1]*sign<=0||delta[k]*sign<=0)continue;
      if(kind==="reverse") {
        if(k+1<60 && delta[k+1]*sign<=-Math.abs(delta[k]))
          windows.push({index,first:i,last:k+1});
        continue;
      }
      let size=0;
      for(let j=i;j<=k;j++)size+=bars[j][1]-bars[j][2];
      const body=sign*(bars[k][3]-bars[i][0]);
      if(2*body>=size && (sign>0)===(kind==="rise"))windows.push({index,first:i,last:k});
    }
  }
  return windows;
}
function clearPattern() {
  found=null;
  $("clearPattern").hidden=true;
  $("patternStatus").textContent=$("pattern").value==="reverse"?
    "连续三根同向后，第四根反向并覆盖第三根实体。":"按当前品种全部小时的先后顺序查找";
}
function findPattern(dir) {
  const id=$("patternMarket").value;
  const m=marketStudy;
  const real=id==="real";
  const rows=real?m.real[code].hours:m.paths[id==="after"?$("variant").value:id][code];
  const choices=eventWindows(rows,$("pattern").value);
  const current=real?Number($("real").value):(Number($("seed").value)-m.seed)*8+Number($("hour").value);
  if(!choices.length) {
    renderMarket();
    $("patternStatus").textContent=names[code]+" 的 "+rows.length+" 小时中没有符合条件的窗口。";
    return;
  }
  let pos=found?found.pos+dir:dir>0?choices.findIndex(e=>e.index>=current):choices.findLastIndex(e=>e.index<=current);
  if(!found && pos<0 && dir>0)pos=0;
  pos=(pos+choices.length)%choices.length;
  const hit=choices[pos];
  found={...hit,pos,id};
  if(real)$("real").value=hit.index;
  else {
    if(id==="before")$("old").checked=true;
    $("seed").value=m.seed+Math.floor(hit.index/8);
    $("hour").value=hit.index%8;
  }
  renderMarket(!real,true);
  $("clearPattern").hidden=false;
  $("patternStatus").textContent=`${names[code]} · ${rows.length} 小时 · 第 ${pos+1} / ${choices.length} 处 · 第 ${hit.first+1}–${hit.last+1} 分钟`;
}
function renderMarket(reset=false,keep=false) {
  if(!keep)clearPattern();
  const data=marketStudy;
  const index=(Number($("seed").value)-data.seed)*8+Number($("hour").value);
  const real=data.real[code];
  if(reset)$("real").value = index%real.hours.length;
  const j=Number($("real").value);
  const keys=$("old").checked?["before","after","real"]:["after","real"];
  const bars=keys.map(k=>unpack(k==="real"?real.hours[j]:data.paths[k==="after"?$("variant").value:k][code][index]));
  const z=bars.map(priceRange);
  const limits=$("fixed").checked?[Math.min(...z.map(v=>v[0])),Math.max(...z.map(v=>v[1])),Math.max(...z.map(v=>v[2]))]:null;
  const holder=$("marketCards");
  dispose();
  holder.classList.toggle("pair",keys.length===2);
  holder.innerHTML=keys.map((k,i)=>card(labels[k],k==="real"?date(real.dates[j]):"自由交易 · 无玩家",local(bars[i]),colors[k])).join("");
  holder.querySelectorAll(".chart").forEach((dom,i)=>plot(dom,bars[i],null,limits,keys[i]===found?.id?found:null));
  echarts.connect("tape");
  $("marketNote").textContent=`${names[code]} · 价格单位为跳，每跳 ${real.tick}。模拟采用相同种子和时段，各自独立预热。真实切片依次取自 2026 年 10 月留出样本，未按相似度挑选。${limits?"各图按开盘价对齐，价格与成交量刻度相同。":"各图独立缩放。"}`;
}
function stepHour(delta) {
  const m=marketStudy;
  const span=m.count*8;
  const index=((Number($("seed").value)-m.seed)*8+Number($("hour").value)+delta+span)%span;
  $("seed").value=m.seed+Math.floor(index/8);
  $("hour").value=index%8;
  renderMarket(true);
}
let changeIndex=0;
function showChanges() {
  const m=marketStudy;
  if(!m.changes)return;
  const which=$("variant").value;
  const id=$("changeCode").value;
  buttons("changeClocks",clocks.map((v,i)=>[i,v]),changeIndex,n=>{changeIndex=n;showChanges();});
  const rows=["before","after","real"].map(k=>{
    const s=m.changes[k==="after"?which:k][id][changeIndex];
    return [labels[k],fmt(s.n),s.mean.toFixed(2),s.p95.toFixed(1),pct(s.flat),fmt(s.pairs),
      pct(s.same),pct(s.opposite),s.correlation===null?"—":s.correlation.toFixed(3)];
  });
  table("changes",["市场","K 线数","平均实体（跳）","95% 分位（跳）","收平","有效相邻对","相邻同向","相邻反向","涨跌相关"],rows,1);
  const n=m.changes.real[id][changeIndex].pairs;
  $("adjacent").textContent=changeIndex===3?
    "同一连续交易时段内只找到 "+fmt(n)+" 对真实半小时 K 线。相邻统计仅供参考。":"";
  $("adjacent").hidden=changeIndex!==3;
}
function overview(){
  const m=marketStudy;
  const n=Object.values(m.real).reduce((a,r)=>a+r.hours.length,0);
  $("sample").textContent=`${m.codes.length} 个品种等权 · 新旧各 ${m.count*m.codes.length*8} 小时 · 真实 ${n} 小时`;
  const which=$("variant").value;
  const id=which==="after"?m.selected:which;
  labels.after=variantTitles[id]||"新版四周期";
  showChanges();
  const variants=Object.entries(variantTitles).filter(([key])=>m.variants?.[key]);
  if (variants.length>2) {
    $("variantPanel").hidden=false;
    const details=variants.map(([id,name])=>{
      const z=m.variants[id];
      return [name,pct(z.strong_run),pct(z.body),z.range_ticks.toFixed(2),pct(z.double_rising),
        z.volume_cv.toFixed(3),pct(z.fast_fill),pct(z.reversed),z.distance_all.toFixed(3)];
    });
    table("variants",["实验设置","强同向三连","实体占比","均幅（跳）","三根放量翻倍","量能波动","急单成交率","急单反转率","形态距离 ↓"],details,variants.findIndex(([key])=>key===id));
  }
  const rows=["before","after","real"].map(k=>{
    const s=m.metrics[k==="after"?which:k];
    return [labels[k],pct(s.strong_run),pct(s.body),s.range_ticks.toFixed(2),pct(s.double_rising),
      s.volume_cv.toFixed(3),s.volume_range.toFixed(3),s.fast_fill?pct(s.fast_fill):"—",k==="real"?"参照":s.distance_all.toFixed(3)];
  });
  table("score",["市场","强同向三连","实体占比","均幅（跳）","三根放量翻倍","量能波动","量与振幅相关","急单成交率","形态距离 ↓"],rows,1);
}

const reasons={
  start:"首次集齐历史窗口，本次从新候选中抽取。",
  fresh:"此组使用每次重新抽取的检索策略。",
  change:"刚收盘的涨跌与上一案例的涨跌相差过大，停止续用。",
  range:"刚收盘的振幅与上一案例相差过大，停止续用。",
  volume:"刚收盘的量与上一案例相比相差超过两倍，停止续用。",
  length:"这段案例已连续使用四次，重新选择。",
  end:"原案例在同一交易段内没有紧邻的后续样本，重新选择。",
  distance:"后续样本与当前形态差异过大，重新选择。",
  continue:"已重新检索。最新一根与原计划对应行情的差异在容许范围内，下一案例的历史形态也通过检查，继续沿用。"
};
function entry(key,i=frame,t=offset) {
  return caseStudy.arms[key].records[i][String(t)];
}
function selectCase(i,t) {
  frame=i;offset=t;renderCase();
}
function setupCase() {
  const m=caseStudy;
  buttons("scenarios",Object.entries(sides),source,k=>{source=k;renderCase();});
  buttons("clocks",clocks.map((v,i)=>[i,v]),frame,i=>selectCase(i,1));
  const steps=Object.keys(m.arms[source].records[frame]).map(Number).sort((a,b)=>a-b);
  if(!steps.includes(offset))offset=1;
  options("moment",steps.map(t=>[t,signedTime(t*m.seconds[frame])]),offset);
  $("prev").disabled=offset===steps[0];
  $("next").disabled=offset===steps.at(-1);
  $("eventSource").textContent=`${names[m.code]} · 种子 ${m.seed} · 第 60 分钟整开始 · 持续 10 秒`;
}
function nextStats(tape) {
  const [o,h,l,c,v]=tape.next;
  return [["下一根",signed(c-o)+" 跳"],["振幅",h-l+" 跳"],["成交",fmt(v)+" 手"]];
}
function calendar(record) {
  const s=record.source;
  table("orders",["需求","历史代理","计划量","实际成交","完成率"],roles.map((name,i)=>{
    const n=record.plan[i], f=record.fills[i], r=n?f/n:0;
    return [`<b class="${i%2?"down":"up"}">${name}</b>`,fmt(s.proxy[i]),fmt(n),fmt(f),
      `<span class="meter"><i style="width:${pct(r)}"></i></span><span class="pct">${n?pct(r):"—"}</span>`];
  }));
  table("quarters",["进度",...roles],record.calendar.map((r,i)=>[`${25*i}–${25*i+25}%`,...r.map(fmt)]));
  const factor=s.participation_bps||10000;
  const reserve=record.cap.some((v,j)=>v!==record.base[j])?
    `较大一侧仅在成交比例落后时可用预留额度，买入最高 ${record.cap[0]} 跳，卖出最低 ${record.cap[1]} 跳。`:"";
  $("planNote").textContent=`历史代理量由一档盘口和成交估算。按本组份额与 ${(factor/10000).toFixed(3)} 倍参与规模换算。基础急买上限 ${record.base[0]} 跳，急卖下限 ${record.base[1]} 跳。${reserve}${record.limit?"每次最多追 "+record.limit[0]+" 跳。":""}${record.peg?"缓单分 "+record.peg.join(" / ")+" 跳挂出，未成交可到期。":""}`;
}
function participantTable() {
  const minute=caseStudy.arms[source].minute;
  $("participationPanel").hidden=!minute;
  if(!minute)return;
  const ref=caseStudy.arms.idle.minute;
  const cells=minute.map(([change,total,...rest],i)=>{
    const [a,b,c,d,player,others,count]=rest;
    return [i*10+"–"+(i+1)*10+" 秒",signed(change),fmt(total),...[a,b,c,d,player,others,count,ref[i][8]].map(fmt)];
  });
  table("participants",["冲击后","涨跌（跳）","总成交",...clocks,"玩家","其他","普通账户决策次数","无操作时决策次数"],cells);
  $("participationNote").textContent=sides[source]+"分支的第一分钟，逐笔只计主动方，成交量单位为手。其他包括普通账户和补充流动性的账户。普通账户每隔 10 秒按当时已经出现的振幅调整接下来的参与次数，次数包括没有成单的决策。";
}
function checkpointTable() {
  const m=caseStudy;
  const title=source==="idle"?"buy":source;
  table("checkpoints",["周期","重搜时点","无操作涨跌",sides[title]+"后涨跌","无操作案例","玩家分支案例","净急买计划变化"],clocks.map((label,i)=>{
    const a=entry("idle",i,1), b=entry(title,i,1);
    const move=x=>signed(x.seen.bars.at(-1)[3]-x.seen.bars.at(-1)[0])+" 跳";
    const id=x=>date(x.source.day).slice(5)+" · #"+x.source.row;
    const fast=x=>x.plan[0]-x.plan[1];
    return [`<button data-jump="${i}">${label}</button>`,"+"+period(m.seconds[i]),move(a),move(b),id(a),id(b),signed(fast(b)-fast(a))+" 手"];
  }),frame);
  $("checkpoints").querySelectorAll("[data-jump]").forEach(b=>b.onclick=()=>selectCase(+b.dataset.jump,1));
}
function comparePrevious(latest) {
  const prior=entry(source,frame,offset-1);
  $("gates").hidden=!prior;
  if(!prior)return;
  const values=([o,h,l,c,v])=>[c-o,h-l,v];
  const a=values(prior.source.ohlcv), b=values(latest);
  // All three tolerances were known when the previous plan started.
  const diff=[Math.abs(a[0]-b[0]),Math.abs(a[1]-b[1]),
    (1+Math.max(a[2],b[2]))/(1+Math.min(a[2],b[2]))];
  const max=[1+prior.atr/2,1+prior.atr,2];
  table("differences",["指标","上一例 #"+prior.source.row,"模拟收线","差异","容许上限","核对"],
    ["涨跌","振幅","成交量"].map((label,i)=>{
      const render=i===0?signed:fmt;
      const unit=i===2?" 倍":" 跳";
      return [label,render(a[i]),render(b[i]),fmt(diff[i])+unit,fmt(max[i])+unit,diff[i]<=max[i]?"通过":"超出"];
    }));
  $("thresholds").textContent="以开盘前 20 根平均振幅 "+fmt(prior.atr)+" 跳计算。量差为两边各加一手后的大值与小值之比。三项均通过后，还需有连续后继、未达四根上限且距离合格。";
}
function renderCase() {
  setupCase();
  const m=caseStudy, run=m.arms[source], record=entry(source), ref=entry("idle");
  const s=record.source, d=s.search, sample=m.archive[frame][s.row];
  const actual=record.seen, seen=actual.bars.at(-1);
  const selected=s.row===ref.source.row;
  const player=source==="idle"?"无玩家下单。":`玩家委托 <b>${m.orders} 手</b>，10 秒内${source==="buy"?"买入":"卖出"} <b>${Math.abs(run.lots)} 手</b>。`;
  const when=signedTime(offset*m.seconds[frame]);
  const comparison=selected?"与无操作分支选到同一案例。"+(record.plan.some((v,j)=>v!==ref.plan[j])?"参与规模改变，计划手数随之变化。":"本次计划量也相同。"):
    `无操作分支同期选到 #${ref.source.row}，本次改选 <b>#${s.row}</b>。`;
  const state=offset<0?"玩家尚未下单，三条分支的交易计划相同。":offset===0?"四组本期计划都已确定，接下来的撮合会计入玩家成交。":source==="idle"?"当前是无玩家的对照分支。":comparison;
  $("event").innerHTML=`${player} 选中 <b>${clocks[frame]}</b>组，${when}。最近一根涨跌 <b>${signed(seen[3]-seen[0])} 跳</b>，量 <b>${fmt(seen[4])} 手</b>。${state}`;
  const holder=$("caseCards");
  dispose();
  holder.innerHTML=card("模拟盘口形成的走势",sides[source]+" · "+clocks[frame],nextStats(actual),colors.after)
    +card("入选的历史片段",`${s.contract} · ${date(s.day)} · ${time(s.ms)}`,nextStats(sample),colors.real);
  holder.querySelectorAll(".chart").forEach((dom,i)=>{
    const tape=i?sample:actual;
    plot(dom,[...tape.bars,tape.next],tape.macd,null);
  });
  echarts.connect("tape");
  calendar(record);
  comparePrevious(seen);
  $("age").textContent=d.age>1?`同段第 ${d.age} 根`:"新案例";
  $("reason").textContent=reasons[d.reason]+(d.age===1?`从 8 个不同交易日的候选中抽到第 ${s.rank} 名。`:"");
  const facts=[
    ["采用案例","#"+s.row],["本轮新抽候选",`第 ${d.fresh_rank} 名 · #${d.fresh_row}`],
    ["近期特征距离",fmt(d.compact2)],["长 MACD 距离",fmt(d.macd2)],
    ["合计距离",fmt(s.distance2)],["续用上限",fmt(d.cutoff2)]
  ];
  $("matching").innerHTML=facts.map(([k,v])=>`<div><dt>${k}</dt><dd>${v}</dd></div>`).join("");
  $("matchNote").textContent="先选最多 24 个不同交易日，再逐点比较已收盘的 120 根 MACD。合计距离为近期距离加上长 MACD 距离的八分之一取整。续用还要通过涨跌、振幅和成交量检查。";
  checkpointTable();
  participantTable();
  impact();
}

let impactChart;
function impact() {
  if (!$("impactPanel").open || mode!=="case")return;
  buttons("spanControl",[[1,"1 分钟"],[5,"5 分钟"],[30,"30 分钟"]],span,t=>{span=t;impact();});
  impactChart??=echarts.init($("impactPlot"));
  const colors={idle:"#53667c",buy:up,sell:down};
  const series=Object.keys(sides).map(k=>{
    const z=caseStudy.arms[k].prices;
    return {
      name:sides[k],type:"line",showSymbol:false,step:"end",
      data:z.slice(0,1+span*6).map(v=>v-z[0]),
      lineStyle:{width:source===k?2.4:1.6},itemStyle:{color:colors[k]}
    };
  });
  const t=Array.from({length:1+span*6},(_,i)=>Math.floor(i/6)+":"+pad(i%6*10));
  impactChart.setOption({
    animation:false,grid:{left:46,right:26,top:37,bottom:29},
    tooltip:{trigger:"axis",confine:true,transitionDuration:0},
    xAxis:{type:"category",boundaryGap:false,data:t,axisLabel:{hideOverlap:true}},
    yAxis:{type:"value",splitNumber:4,minInterval:1},legend:{top:3,selectedMode:false},series
  },true);
  impactChart.resize();
}

let pressureSide=-1, wave=1;
const stressLabels={"stress-old":"旧版检索","stress-new":"全部跟价对照","stress-final":"固定参与对照","stress-response":"新版四周期"};
const stressColors={"stress-old":"#64738d","stress-new":"#c67524","stress-final":"#7864ba","stress-response":"#017d72"};

function setupStress() {
  const s=marketStudy.stress;
  if(!s)return;
  $("stressTab").hidden=false;
  const first=Object.values(s.runs["stress-response"]||{})[0];
  $("feedbackPanel").hidden=!first?.first;
  $("feedbackPanel").open=location.hash==="#feedback" && !$("feedbackPanel").hidden;
  $("feedbackPanel").ontoggle=()=>{if(mode==="stress")renderStress();};
  options("stressCode",s.codes.map(k=>[k,names[k]]),code);
  options("stressSeed",Array.from({length:s.count},(_,i)=>[s.seed+i,s.seed+i]),s.seed);
  for(const id of ["stressSeed","stressCode","experimental","fixedActivity"])$(id).onchange=renderStress;
}
function pressurePlot(id, lines, count, rounds) {
  const chart=echarts.init($(id));
  charts.push(chart);
  const series=lines.map(({name,values,color,skip})=>({
    type:"line",name,data:values,showSymbol:false,animation:false,
    itemStyle:{color},lineStyle:{width:skip?1.4:2,type:skip?"dashed":"solid"}
  }));
  series[0].markArea={silent:true,itemStyle:{color:pressureSide>0?"#eba4ad26":"#84c9ba2a"},
    data:Array.from({length:rounds},(_,i)=>[{xAxis:i*50},{xAxis:i*50+30}])};
  chart.setOption({
    animation:false,legend:{type:"scroll",top:4,selectedMode:false,textStyle:{fontSize:12}},
    tooltip:{trigger:"axis",confine:true,transitionDuration:0,formatter:points=>
      "第 "+points[0].dataIndex+" 分钟<br>"+points.map(x=>x.marker+x.seriesName+"　"+signed(x.value)+" 跳").join("<br>")},
    grid:{top:42,left:62,bottom:37,right:26},
    xAxis:{type:"category",boundaryGap:false,axisLabel:{interval:count===250?24:4,hideOverlap:true},
      data:Array.from({length:count+1},(_,i)=>i+" 分")},
    yAxis:{type:"value",minInterval:1,axisLabel:{fontSize:11},splitLine:{lineStyle:{color:"#eaf0f4"}}},series
  });
}
function firstFeedback() {
  const panel=$("feedbackPanel");
  if(panel.hidden||!panel.open||mode!=="stress")return;
  const k=$("stressCode").value, seed=$("stressSeed").value;
  const run=marketStudy.stress.runs["stress-response"][[k,seed,pressureSide].join("/")];
  const start=run.close[0];
  const variants=[
    ["无操作", "#65718a", {close:run.skip[0],fills:0}],
    ["保留原起价", "#966ab4", run.first.frozen],
    ["只更新起价", "#c67524", run.first.relative],
    ["更新起价并重搜", "#017d72", {close:run.close.slice(1,51),fills:run.fills[0]}]
  ];
  const lines=variants.map(([name,color,record],i)=>({
    name,color,skip:i===0,values:[0,...record.close.map(px=>px-start)]
  }));
  const cells=variants.map(([name,,rec],i)=>{
    const v=lines[i].values;
    const effect=t=>signed(pressureSide*(v[t]-lines[0].values[t]));
    return [name,fmt(rec.fills),signed(v[30]),effect(30),effect(50)];
  });
  table("feedback",["四组后续计划","玩家成交（手）","30 分钟涨跌","相对无操作的影响","停手 20 分钟后影响"],cells,3);
  const d=pressureSide*(lines[3].values[30]-lines[2].values[30]);
  $("feedbackNote").textContent=names[k]+" · "+seed+" · "+(pressureSide>0?"买入":"卖出")+
    "。相对只更新起价，开放重搜和手数换算后，第一轮结束时沿玩家交易方向的价格影响"+
    (d===0?"相同。":(d>0?"多了 ":"少了 ")+Math.abs(d)+" 跳。");
  pressurePlot("feedbackTrace",lines,50,1);
}
function renderStress() {
  dispose();
  const s=marketStudy.stress;
  const k=$("stressCode").value, seed=$("stressSeed").value;
  buttons("stressSide",[[1,"连续买入"],[-1,"连续卖出"]],pressureSide,n=>{pressureSide=n;renderStress();});
  buttons("rounds",Array.from({length:5},(_,i)=>[i,"第 "+(i+1)+" 轮"]),wave,i=>{wave=i;renderStress();});
  $("stressSetup").textContent=`每轮计划 ${fmt(s.doses[k])} 手 · 约每 2 秒一次 · 单位为跳`;
  const full=[], part=[], cells=[];
  for (const [id,runs] of Object.entries(s.runs)) {
    if(id==="stress-new"&&!$("experimental").checked)continue;
    if(id==="stress-final"&&s.runs["stress-response"]&&!$("fixedActivity").checked)continue;
    const record=runs[[k,seed,pressureSide].join("/")], name=stressLabels[id]||id;
    const color=stressColors[id], t=wave*50, q=record.close, start=q[t];
    const live=q.slice(t,t+51).map(v=>v-start);
    const without=[0,...record.skip[wave].map(v=>v-start)];
    const effect=n=>signed(pressureSide*(live[n]-without[n]));
    cells.push([name,fmt(start),fmt(record.fills[wave]),signed(live[30]),signed(without[30]),effect(30),effect(50)]);
    full.push({color,name,values:q.map(v=>v-q[0])});
    part.push({name,color,values:live},{name:name+" · 跳过",color,values:without,skip:true});
  }
  table("responses",["配置","起始价","玩家成交","下单 30 分钟涨跌","跳过时涨跌","本轮影响","暂停 20 分钟后影响"],cells,cells.length-1);
  firstFeedback();
  pressurePlot("fullTrace",full,250,5);
  pressurePlot("waveTrace",part,50,1);
}
function view(next){
  mode=next;
  $("cases").hidden=next!=="case";
  $("markets").hidden=next!=="market";
  $("stress").hidden=next!=="stress";
  $("stressTab").setAttribute("aria-pressed",String(next==="stress"));
  $("marketTab").setAttribute("aria-pressed",String(next==="market"));
  $("caseTab").setAttribute("aria-pressed",String(next==="case"));
  if(next==="case")renderCase();else if(next==="stress")renderStress();else renderMarket();
}
function init() {
  if(!window.echarts||!window.marketStudy||!window.caseLibrary)throw Error("请保留两个数据文件和项目内的 ECharts 依赖。");
  marketMenus();
  selectVariant();
  setupLibrary();
  setupStress();
  if(marketStudy.changes){
    $("changePanel").hidden=false;
    options("changeCode",[["all","全品种"],...marketStudy.codes.map(k=>[k,names[k]])],"all");
    $("changeCode").onchange=showChanges;
  }
  overview();
  $("impactPanel").ontoggle=impact;
  $("marketTab").onclick=()=>view("market");
  $("caseTab").onclick=()=>view("case");
  $("stressTab").onclick=()=>view("stress");
  $("goCase").onclick=()=>{
    if(caseLibrary.probes[code]) {
      caseStudy=caseLibrary.probes[code];
      $("caseCode").value=code;
    }
    view("case");window.scrollTo(0,0);
  };
  for (const id of ["seed","hour","real","fixed","old"]) {
    $(id).onchange=()=>renderMarket(id==="seed"||id==="hour");
  }
  $("findPrev").onclick=()=>findPattern(-1);
  $("findNext").onclick=()=>findPattern(1);
  $("clearPattern").onclick=()=>renderMarket();
  $("pattern").onchange=$("patternMarket").onchange=()=>{clearPattern();findPattern(1);};
  $("nextHour").onclick=()=>stepHour(1);
  $("prevHour").onclick=()=>stepHour(-1);
  $("prev").onclick=()=>selectCase(frame,offset-1);
  $("next").onclick=()=>selectCase(frame,offset+1);
  $("first").onclick=()=>selectCase(frame,1);
  $("moment").onchange=()=>selectCase(frame,Number($("moment").value));
  document.addEventListener("keydown",e=>{
    if(e.altKey||e.ctrlKey||e.metaKey||e.shiftKey||e.target.matches("input,select")||
      !["ArrowLeft","ArrowRight"].includes(e.key))return;
    e.preventDefault();
    const dir=e.key==="ArrowLeft"?-1:1;
    if(mode==="market")stepHour(dir);
    else if(mode==="stress"){wave=(wave+dir+5)%5;renderStress();}
    else if(entry(source,frame,offset+dir))selectCase(frame,offset+dir);
  });
  window.addEventListener("resize",()=>{
    charts.forEach(chart=>chart.resize());
    if(mode==="case" && $("impactPanel").open)impactChart?.resize();
  });
  view(location.hash==="#case"?"case":["#stress","#feedback"].includes(location.hash)&&marketStudy.stress?"stress":"market");
}
try {init();} catch(e) {
  $("error").textContent="加载失败。"+e.message;
  $("error").hidden=false;
  throw e;
}
