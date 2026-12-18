"use strict";
const $=id=>document.getElementById(id);
const codes={p:"棕榈油",v:"PVC",l:"聚乙烯",pp:"聚丙烯",bu:"沥青"};
const fields=["量能水平","振幅水平","价格路径","K 线形态","放量节奏","短窗 MACD"];
const fmt=n=>Number(n).toLocaleString("zh-CN",{maximumFractionDigits:2});
const signed=n=>(n>0?"+":"")+fmt(n);
const date=n=>String(n).replace(/^(\d{4})(\d{2})(\d{2})$/,"$1-$2-$3");
const atMinute=t=>[Math.floor(t/60)%24,t%60].map(v=>String(v).padStart(2,"0")).join(":");
const timeAt=(t,n)=>atMinute((t.minute+1080+n)%1440);
const shift=(b,n)=>b.map((v,i)=>i<4?v+n:v);
const equal=(a,b)=>a.length===b.length&&a.every((v,i)=>v===b[i]);
const sum=a=>a.reduce((s,v)=>s+v,0);
const tone=(o,c)=>c>o?"#c34f45":c<o?"#11816c":"#778999";
const start=24;
let width=5, external=null, item, origin, truth, pos=0, step, adopted, selected;
const plot={};
function options(id,rows,value){
  const s=$(id);
  s.replaceChildren(...rows.map(([v,label])=>new Option(label,v)));
  if(value!=null)s.value=String(value);
}
function originText(s){
  if(!s.day)return s.file+" · "+s.time;
  return date(s.day)+" · "+(s.contract||s.file)+" · "+(s.time||"文件末行");
}
function priceAxis(data){
  const lo=Math.min(...data.map(b=>b[2])),hi=Math.max(...data.map(b=>b[1]));
  const rough=Math.max(1,(hi-lo)/4);
  const scale=10**Math.floor(Math.log10(rough));
  const delta=[1,2,2.5,5,10].find(x=>x*scale>=rough)*scale;
  return {min:Math.floor((lo-.1)/delta)*delta,max:Math.ceil((hi+.1)/delta)*delta,interval:delta};
}
function draw(chart,bars,domain,overview,extras=[]){
  const rows=bars.map(([o,h,l,c])=>[o,c,l,h]),labels=bars.map((_,i)=>String(i-start+1));
  const volume=Math.max(1,...domain.map(b=>b[4]));
  const bands=[];
  function highlight(left,right,color){
    if(right>=left)bands.push([{xAxis:left,itemStyle:{color}},{xAxis:right}]);
  }
  if(overview)highlight(0,start-1,"#eaf4f5");
  const left=start+(overview?step.start:0);
  if(bars.length>start)highlight(left,left+step.length-1,"#fff0cf");
  const axis={type:"value",position:"right",axisLabel:{color:"#5b7384",fontSize:10},
    axisPointer:{show:false},splitLine:{lineStyle:{color:"#e7edf0"}}};
  const axes=[0,1].map(i=>({
    gridIndex:i,type:"category",data:labels,axisTick:{show:false},axisLine:{show:!!i,lineStyle:{color:"#d8e0e7"}},
    axisPointer:{label:{show:false},lineStyle:{color:"#366a7f"}},
    axisLabel:{show:!!i,interval:0,fontSize:10,margin:6,color:"#576f7c",formatter:v=>{
      const j=Number(v);
      if(j===0)return "末收";
      return j%(overview?10:5)===0?(j>0?"+"+j:j):"";
    }}
  }));
  const series=[
    {type:"candlestick",name:"OHLC",data:rows,barMaxWidth:21,emphasis:{disabled:true},
     itemStyle:{color:tone(0,1),color0:tone(1,0),borderColor:tone(0,1),borderColor0:tone(1,0),borderColorDoji:tone(0,0)},
     markArea:{silent:true,data:bands},markLine:{silent:true,symbol:"none",label:{show:false},lineStyle:{color:"#7a96a0",width:1,type:"dashed"},
       data:[{yAxis:bars[start-1][3]}]}},
    {type:"bar",name:"成交量",data:bars.map(([o,,,c,v])=>({value:v,itemStyle:{color:tone(o,c),opacity:.74}})),
     xAxisIndex:1,yAxisIndex:1,barMaxWidth:21,emphasis:{disabled:true},markArea:{silent:true,data:bands}}
  ];
  if(step.length===1&&bars.length>start){
    series[0].markLine.data.push({xAxis:left,lineStyle:{width:3,color:"#d58720",type:"solid",opacity:.65}});
  }
  if(extras.length)series.push({type:"line",name:"真实收盘",showSymbol:false,lineStyle:{type:"dashed",width:1.7,color:"#495ec2"},
    data:[...Array(start-1).fill(null),bars[start-1][3],...extras.map(b=>b[3])]});
  chart.setOption({animation:false,grid:[{left:6,right:53,top:7,height:"61%"},{left:6,right:53,top:"73%",bottom:22}],
    xAxis:axes,yAxis:[{...axis,gridIndex:0,...priceAxis(domain)},
      {...axis,gridIndex:1,min:0,max:volume,interval:volume,axisLabel:{...axis.axisLabel,formatter:v=>v?fmt(v):"手"}}],
    tooltip:{trigger:"axis",showContent:false,axisPointer:{type:"line"}},axisPointer:{link:[{xAxisIndex:"all"}]},
    dataZoom:overview?[]:[{type:"inside",xAxisIndex:[0,1],minValueSpan:5,filterMode:"none",start:0,end:100}],
    series},{notMerge:true});
}
function readings(i) {
  const q=item.past.concat(item.bars).slice(step.start,step.start+start+step.length);
  const prefix=i<start?"前 "+(start-i)+" 根":"接入第 "+(i-start+1)+" 根";
  const info=b=>"开 "+fmt(b[0])+"　高 "+fmt(b[1])+"　低 "+fmt(b[2])+"　收 "+fmt(b[3])+"　量 "+fmt(b[4]);
  if(!q[i]||!selected.raw[i])return;
  $("queryRead").textContent=prefix+"　"+info(q[i]);
  $("matchRead").textContent=timeAt(selected.first,i)+"　"+info(selected.raw[i]);
}
function recentPattern(bars,output){
  const rows=bars.slice(start-3,start),v=rows.map(b=>b[4]);
  const last=bars.slice(start-4,start-1).map(b=>b[3]);
  const moves=rows.map((b,i)=>b[3]-last[i]),[a,b,c]=moves;
  const amplitude=sum(rows.map((r,i)=>Math.max(r[1],last[i])-Math.min(r[2],last[i])));
  const tags=[];
  if(a*b>0&&b*c>0&&sum(moves.map(Math.abs))*2>=amplitude)tags.push(c>0?"强三连涨":"强三连跌");
  if(v[0]<v[1]&&v[1]<v[2]&&v[2]>=2*v[0])tags.push("放量翻倍");
  if(a*b>0&&b*c<0&&2*Math.abs(c)>=Math.abs(a+b))tags.push(c>0?"反转向上":"反转向下");
  if(output){
    const label=document.createElement("b");
    label.textContent=tags.length?tags.join(" · "):"末三根";
    $(output).replaceChildren(label,document.createTextNode("收盘变化 "+moves.map(signed).join(" / ")+" 跳　成交量 "+v.map(fmt).join(" / ")+" 手"));
  }
  return tags;
}
function comparePatterns(a,b){
  const required=recentPattern(a,"queryPattern");
  recentPattern(b,"matchPattern");
  $("patternCount").hidden=!required.length||step.matches.length<2;
  if($("patternCount").hidden)return;
  const count=step.matches.filter(m=>{
    const seen=recentPattern(m.raw);
    return required.every(t=>seen.includes(t));
  }).length;
  $("patternCount").textContent="检索前已有 "+count+" / "+step.matches.length+" 个候选符合「"+required.join(" + ")+"」"+
    (item.strict?"，本轮已要求同形。":"，本轮没有强制同形。");
}
function alternatives(){
  const box=$("alternatives");
  box.replaceChildren();
  $("outcomes").hidden=$("blind").checked||step.matches.length<2;
  if($("outcomes").hidden)return;
  const tally=[0,0,0];
  for(const entry of step.matches){
    const block=entry.raw.slice(start),change=block.at(-1)[3]-entry.raw[start-1][3];
    tally[1+Math.sign(change)]++;
    const btn=document.createElement("button"),move=document.createElement("b");
    btn.setAttribute("aria-pressed",String(entry.rank===selected.rank));
    btn.title=originText(entry.source);
    move.style.color=tone(0,change);move.textContent=signed(change)+" 跳";
    btn.append(document.createTextNode("#"+entry.rank+"　"+date(entry.source.day).slice(2)+(entry.rank===adopted.rank?" ✓":"")),
      move,document.createTextNode(fmt(sum(block.map(b=>b[4])))+" 手"));
    btn.onclick=()=>{$("rank").value=entry.rank;detail();};
    box.append(btn);
  }
  $("counts").textContent=step.length+" 分钟后　"+tally[2]+" 涨　"+tally[1]+" 平　"+tally[0]+" 跌";
}
function explain(){
  alternatives();
  const mode=item.mode||"shape", k=mode==="activity"?2:6;
  const total=sum(selected.cost), random=mode==="random";
  $("costTitle").textContent=random?"随机对照 · 未按距离排序":"相似度分解　平方距离 "+total.toFixed(4);
  $("channels").replaceChildren();
  if(!random)fields.slice(0,k).forEach((name,i)=>{
    const part=total>0?selected.cost[i]/total:0;
    const group=document.createElement("div"),text=document.createElement("b"),meter=document.createElement("meter");
    text.textContent=(100*part).toFixed(1)+"%";
    meter.value=part;meter.max=1;meter.setAttribute("aria-label",name);
    group.append(text,document.createTextNode(name),meter);$("channels").append(group);
  });
  $("numbers").hidden=$("blind").checked;
  const adoptedLabel=random?"选中案例":"第 "+adopted.rank+" 名";
  const m=adopted.source;
  $("message").textContent=$("blind").checked?"已隐藏下方两图的后续 K 线和核对表。":
    "实际采用"+adoptedLabel+"，来源为 "+originText(m)+" 起的 "+step.length+" 根，价格统一平移 "+signed(step.shift)+" 跳，成交量保持原值。";
  $("rows").replaceChildren();
  for(let i=0;i<step.length;i++){
    const original=adopted.raw[start+i],pasted=item.bars[step.start+i],tr=document.createElement("tr");
    const valid=equal(shift(original,step.shift),pasted);
    for(const value of [timeAt(m,i),original.slice(0,4).join(" / "),signed(step.shift),pasted.slice(0,4).join(" / "),fmt(pasted[4]),valid?"✓ 相同":"不一致"]){
      const td=document.createElement("td");td.textContent=value;tr.append(td);
    }
    if(!valid)tr.lastChild.className="bad";
    $("rows").append(tr);
  }
}
function detail(){
  selected=step.matches.find(m=>m.rank===Number($("rank").value));
  const count=start+($("blind").checked?0:step.length),aligned=$("align").checked;
  let a=item.past.concat(item.bars).slice(step.start,step.start+count),b=selected.raw.slice(0,count);
  comparePatterns(a,b);
  $("rankNote").textContent=selected.rank===adopted.rank?"已采用的来源":"仅对比，路径仍采用第 "+adopted.rank+" 名";
  const before=Math.min(step.start,start);
  $("queryTitle").textContent=(before===0?originText(origin):"已生成 "+step.start+" 根 · 输入含 "+before+" 根接入行情");
  $("matchTitle").textContent=date(selected.first.day)+" · "+selected.first.contract+" · "+selected.first.time+"–"+selected.last.time;
  if(aligned){
    a=a.map(row=>shift(row,-a[start-1][3]));
    b=b.map(row=>shift(row,-b[start-1][3]));
  }
  draw(plot.query,a,aligned?a.concat(b):a,false);
  draw(plot.match,b,aligned?a.concat(b):b,false);
  readings(start-1);explain();
}
function overview(){
  const all=item.past.concat(item.bars);
  const actual=truth&&$("truth").checked?truth:[];
  $("actualLine").hidden=!actual.length;
  draw(plot.path,all,all.concat(actual),true,actual);
}
function choose(i){
  pos=Math.max(0,Math.min(i,item.decisions.length-1));
  step=item.decisions[pos];adopted=step.matches.find(m=>m.rank===step.rank);
  $("step").value=$("slider").value=pos;$("prev").disabled=pos===0;
  $("next").disabled=pos===item.decisions.length-1;
  $("stepInfo").textContent="新行情第 "+(step.start+1)+(step.length>1?"–"+(step.start+step.length):"")+" 分钟　·　"+originText(adopted.source);
  options("rank",step.matches.map(m=>[m.rank,(item.mode==="random"?"随机":"#"+m.rank)+"　"+date(m.first.day)+(m.rank===step.rank?"　已采用":"")]),step.rank);
  $("rank").disabled=step.matches.length<2;
  overview();detail();
}
function load(){
  const code=$("code").value,e=$("event").value;
  const stress=e.startsWith("from_")&&!external;
  const c=stress?({anchor:anchorCases,recent:recentCases,stress:stressCases})[$("pool").value][code][e]:historicalCases[code];
  const hourly=(e==="hour"||stress)&&!external, legacy=stress&&e==="from_sim";
  const w=stress?5:width;
  $("poolLabel").hidden=!stress;
  $("strictLabel").hidden=!!external||hourly;
  if(stress&&$("method").value==="nearest")$("method").value="shape";
  $("method").querySelector('[value="nearest"]').disabled=stress;
  for(const id of ["code","event"])$(id).closest("label").hidden=!!external;
  $("method").closest("label").hidden=!hourly;
  document.querySelector(".segments").hidden=!hourly||stress;
  for(const button of document.querySelectorAll("[data-width]")){
    button.disabled=!hourly||stress;
    button.setAttribute("aria-pressed",String(Number(button.dataset.width)===(hourly?w:external?.width||5)));
  }
  $("exit").hidden=!external;
  item=external||(hourly?c.paths[$("method").value+w]:($("strict").checked?c.strict:c.events)[e]);
  if(!item)throw Error("此品种没有对应样本。");
  origin=item.origin||c.origin;truth=item.actual||(hourly?c.actual:null);
  $("truthName").textContent=legacy?"叠加旧版模拟收盘":"叠加后来真实收盘";
  $("actualLine").textContent=legacy?"┄ 旧版模拟收盘":"┄ 真实收盘";
  $("truth").disabled=!truth;
  const mode=item.mode==="activity"?"量能与振幅":item.mode==="random"?"随机对照":item.nearest||(!hourly&&!external)?"完整形态 · 最近一例":"完整形态";
  $("title").textContent=(codes[item.code]||item.code)+" · "+originText(origin)+"　"+mode+(item.strict?" · 要求同形":"");
  $("summary").textContent="用前 24 根查询 "+fmt(item.candidates)+" 个同品种窗口，共 "+fmt(item.days)+" 个历史交易日。"+
    (item.grid?"价格间隔 "+item.grid+" 跳。":"")+(item.anchor&&item.mode!=="random"?"第二轮起参考开局量能和振幅。":"")+
    (hourly?"每 "+w+" 根重搜，点击新行情查看来源。":"本次共接入 "+item.bars.length+" 根。")+" 水平虚线为起点末收。";
  $("source").textContent="快照 "+item.snapshot+"，从 "+date(item.since||20220101)+" 到 "+date(item.before)+" 之前。原始品种文件 SHA-256 为 "+item.sha256+"。";
  $("slider").max=item.decisions.length-1;$("slider").disabled=item.decisions.length===1;
  options("step",item.decisions.map((d,i)=>[i,(i+1)+" / "+item.decisions.length]),0);
  choose(0);
}
function checkFile(x){
  const rows=(z,n)=>Array.isArray(z)&&z.length===n&&z.every(r=>Array.isArray(r)&&r.length===5&&r.every(Number.isSafeInteger));
  if(!x.origin||!rows(x.past,start)||!Array.isArray(x.bars)||!rows(x.bars,x.bars.length)||x.bars.length>60||!x.bars.length||
      x.actual&&(!rows(x.actual,x.actual.length)||x.actual.length>x.bars.length))throw Error("查询文件缺少有效的量价记录。");
  let n=0;
  for(const d of x.decisions){
    if(d.start!==n||!Number.isInteger(d.length)||d.length<1||d.length>5||!d.matches.some(m=>m.rank===d.rank)||
        d.matches.some(m=>!m.first||!m.last||!m.source||!rows(m.raw,start+d.length)||m.cost.length!==6||!m.cost.every(Number.isFinite)))throw Error("检索记录无效。");
    n+=d.length;
  }
  if(n!==x.bars.length)throw Error("检索记录与接入的 K 线数不符。");
}
function setup(){
  options("code",Object.keys(historicalCases).map(c=>[c,codes[c]+" · "+c.toUpperCase()]),"p");
  options("symbol",Object.keys(historicalCases).map(c=>[c,codes[c]+" · "+c.toUpperCase()]),"p");
  const local=location.hostname==="127.0.0.1"&&location.protocol==="http:";
  $("offline").hidden=local;$("lookup").hidden=!local;
  $("search").onclick=()=>{$("custom").hidden=!$("custom").hidden;};
  $("searchMode").onchange=()=>{$("requirePatterns").disabled=$("searchMode").value!=="shape";};
  $("lookup").onsubmit=async evt=>{
    evt.preventDefault();
    $("status").textContent="正在从历史快照检索…";$("submit").disabled=true;
    try{
      const query=new URLSearchParams(new FormData(evt.currentTarget));
      const r=await fetch("/query?"+query,{headers:{"X-Local-Query":"1"}});
      if(!r.ok)throw Error(r.status===400?await r.text():"请确认本地行情库和检索服务可用。");
      const x=await r.json();checkFile(x);external=x;load();
      $("status").textContent="已检索 "+fmt(x.candidates)+" 个窗口，结果已显示。";
    }catch(e){$("status").textContent="未更新结果。"+e.message;}
    finally{$("submit").disabled=false;}
  };
  for(const name of ["path","query","match"]){
    const el=$(name),chart=echarts.init(el);
    plot[name]=chart;
    new ResizeObserver(()=>chart.resize()).observe(el);
    if(name!=="path")chart.on("updateAxisPointer",evt=>{
      const i=evt.axesInfo?.find(a=>a.axisDim==="x")?.value;
      if(Number.isInteger(i)&&selected)readings(i);
    });
  }
  echarts.connect([plot.query,plot.match]);
  plot.path.getZr().on("click",evt=>{
    const point=[evt.offsetX,evt.offsetY];
    for(const i of [0,1])if(plot.path.containPixel({gridIndex:i},point)){
      const j=plot.path.convertFromPixel({gridIndex:i},point)[0]-start;
      const index=item.decisions.findIndex(d=>j>=d.start&&j<d.start+d.length);
      if(index>=0)choose(index);
    }
  });
  for(const id of ["code","event","method","pool","strict"])$(id).onchange=load;
  for(const button of document.querySelectorAll("[data-width]"))button.onclick=()=>{width=Number(button.dataset.width);load();};
  $("prev").onclick=()=>choose(pos-1);$("next").onclick=()=>choose(pos+1);
  $("step").onchange=()=>choose(Number($("step").value));
  $("slider").oninput=()=>choose(Number($("slider").value));
  $("rank").onchange=$("align").onchange=$("blind").onchange=$("reset").onclick=detail;
  $("truth").onchange=overview;
  $("file").onchange=async()=>{
    try{
      const f=$("file").files[0];if(!f)return;
      if(f.size>3000000)throw Error("请导入 historical.py 生成的单次查询 JSON。");
      const x=JSON.parse(await f.text());checkFile(x);external=x;$("error").textContent="";load();
    }catch(e){external=null;$("error").textContent="加载失败，"+e.message;load();}
    finally{$("file").value="";}
  };
  $("exit").onclick=()=>{external=null;$("error").textContent="";load();};
  load();
}
try{setup();}catch(err){$("error").textContent="无法加载，请确认页面与 cases.js 和项目图表库一起打开。"+err.message;}
