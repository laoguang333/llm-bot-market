'use strict';
(() => {
  const by = id => document.getElementById(id);
  const raw = window.s1Detail;
  if (!raw || !window.echarts) {
    by('plot').textContent = '请从项目目录打开本页，或点上方链接查看静态图。';
    return;
  }
  const chart = echarts.init(by('plot'), null, {renderer:'canvas'});
  const price = n => (n/100).toFixed(2);
  const num = n => n.toLocaleString('zh-CN');
  const signed = n => (n>0 ? '+' : '') + n;
  const runNames = {control:'原局', even:'匀速卖出', guarded:'动态卖出'};
  const scenes = {
    drop:  ['even', 5,-20,160,80],
    zoom:  ['guarded', 1,60,93,74],
    bounce:['even', 5,45,285,215],
    second:['even', 5,1230,1430,1345],
    base:  ['control',5,1380,1560,1480],
    tail:  ['even',5,1440,1600,1565],
    all:   ['even',20,0,1600,80]
  };
  const explanations = {
    even:'卖方计划 80 个 tick 内卖出 1,600 股，累计目标每 tick 增加 20 股。未成交的部分顺延，单次最多 40 股。第 80 个 tick 卖完，此后没有买回。',
    guarded:'同样的进度，加一道 27.72 元限价。买一价低于限价就停，回到限价或以上再卖。第 74、79 个 tick 暂停，最终卖出 1,565 股。其他账户仍能在 27.72 元以下成交。',
    control:'原有 807 户正常交易，五只股票共享同一场模拟。未增加卖盘，S1 在确认后的第 1,242 个开市 tick 最高成交 35.40 元。'
  };
  const labels = {
    drop:'最后一根阴线成交 345 股，其中 245 股在原有账户之间成交，100 股来自新增卖方。',
    zoom:'两种卖法的成交记录到 +73 完全相同。+74 买一 27.70 元，动态卖方暂停，匀速卖方成交 31 股。',
    bounce:'匀速卖方停止卖出后，+125 收回中枢上沿 27.66 元，+215 收在 28.77 元。',
    second:'匀速卖出局在 +1326 至 +1345 平均每根成交 231.25 股，为此前 8 根的 1.51 倍。',
    base:'原局在 +1466 至 +1480 平均每根成交 387.67 股，为此前 8 根的 1.88 倍。最低成交 32.61 元。',
    tail:'高点 36.03 元所在 K 线结束后，余下 7 根均量为此前 8 根的 0.83 倍。',
    all:'确认前 160 个开市 tick 为共同历史。三条路径共用同一开局，确认后只改变新增卖方的行为。'
  };

  let name='even', size=5, scene='drop', focus=80, left=-20, right=160, tape=80;
  let bars=[], other=[], pointer=0, painting=false;
  const colors={even:'#b16816', guarded:'#8046a2',control:'#2459a0'};
  const candleCache=new Map();
  const relativeTime = n => (n>0 ? '+' : '')+n;
  function marketTick(t) {
    const clock = Math.floor(raw.at/1200)*960 + raw.at%1200 + t;
    return Math.floor(clock/960)*1200 + clock%960;
  }
  function candles(path,width) {
    const key = path+'/'+width;
    if (candleCache.has(key)) return candleCache.get(key);
    const values=raw.prefix.concat(raw[path].ticks);
    const out=[];
    for(let i=0;i<values.length;i+=width) {
      const part=values.slice(i,i+width);
      const printed=part.filter(x=>x[4]>0);
      const sum=k=>part.reduce((n,row)=>n+row[k],0);
      const last=out.length ? out[out.length-1].last : 0;
      const tick=i+width-raw.prefix.length;
      const b={tick, prev:last, v:sum(4), sold:sum(5), buy:sum(6), sell:sum(7), funds:sum(8),
        mean:out.length<8?null:out.slice(-8).reduce((n,b)=>n+b.v,0)/8, last};
      if (printed.length) {
        b.o=printed[0][0]; b.c=b.last=printed[printed.length-1][3];
        b.h=Math.max(...printed.map(r=>r[1])); b.l=Math.min(...printed.map(r=>r[2]));
      }
      out.push(b);
    }
    candleCache.set(key,out);
    return out;
  }
  const cell=(k,s)=>'<span>'+k+'<b>'+s+'</b></span>';
  function show(i) {
    const b=bars[i];
    if(!b) return;
    pointer=i; focus=b.tick;
    const sign=b.c && b.prev ? (b.c-b.prev)/b.prev*100 : null;
    const when=(size>1? relativeTime(b.tick-size+1)+'～':'')+relativeTime(b.tick);
    by('quote').innerHTML='<strong>'+runNames[name]+'　'+when+'</strong>'+
      (b.v?cell('开',price(b.o))+cell('高',price(b.h))+cell('低',price(b.l))+cell('收',price(b.c))+
        (sign!==null?cell('涨跌',signed(sign.toFixed(2))+'%'):''):'无成交')+
      cell('成交',num(b.v)+' 股')+cell('前 8 根均量',b.mean===null?'—':(+b.mean.toFixed(3)).toString())+
      cell('较均量',b.mean?(b.v/b.mean).toFixed(2)+' 倍':'—');
    by('extra').innerHTML=cell('原始时间','T'+marketTick(b.tick))+cell('新增卖方',b.sold)+
      cell('原有账户间',b.buy+b.sell)+cell('其中主动买',b.buy)+cell('主动卖',b.sell)+
      cell('三家大户净买',signed(b.funds))+
      (by('compare').checked&&other[i].v ?cell('对照收盘',price(other[i].c)):'');
  }
  function extremum(high=false) {
    const b=bars[pointer];
    if(!b.v) return b.tick;
    const ticks=b.tick<=0?raw.prefix:raw[name].ticks;
    const start=b.tick-size+1;
    for(let t=start;t<=b.tick;t++) {
      const v=ticks[b.tick<=0?t+raw.prefix.length-1:t-1];
      if(v[4] && v[high?1:2]===(high?b.h:b.l))return t;
    }
    return b.tick;
  }
  function drawTape(n) {
    tape=Math.max(1-raw.prefix.length,Math.min(raw[name].ticks.length,n));
    by('tick').value=tape;
    const events=tape>0?raw[name].tape[tape-1]:raw.previous[tape+raw.prefix.length-1];
    const min=Math.min(...events.map(r=>r[0]));
    const bid=raw[name].bids[tape-1];
    const vol=events.reduce((s,e)=>s+Math.abs(e[1]),0);
    by('trail').textContent=runNames[name]+'　'+relativeTime(tape)+'　·　'+events.length+' 笔成交　'+vol+' 股';
    const detail=bid? '新增卖方决策时　买一 '+price(bid[2])+' × '+bid[3]+
      (bid[4]?'　买二 '+price(bid[4])+' × '+bid[5]:'')+
      (bid[7]?'　限价 '+price(bid[6])+'　委托 '+bid[7]+' 股　成交 '+raw[name].ticks[tape-1][5]+' 股':
       '　低于 27.72 元，暂停卖出')
      :tape<=0?'起点前的共同历史。':name==='control'?'原局没有新增卖方。':'第 80 个 tick 已结束卖出。';
    by('order').textContent='T'+marketTick(tape)+'　'+detail;
    by('prints').innerHTML=events.map(([p,q,trial],i)=>
      '<div class="'+(trial?'trial ':'')+(p===min?'low':'')+'"><small>'+(i+1)+' · '+
      (trial?'新增卖方':q>0?'主动买':'主动卖')+'</small><b>'+price(p)+'</b><span>'+Math.abs(q)+' 股</span></div>'
    ).join('')||'<span>当前 tick 无成交</span>';
  }
  function seek(n) {
    drawTape(n);
    const i=idx(tape), [l,h]=range();
    if(i<l || i>h) {
      const first=Math.max(0,Math.min(bars.length-1-h+l,i-Math.floor((h-l)/2)));
      chart.dispatchAction({type:'dataZoom',startValue:first,endValue:first+h-l});
    }
    show(i);
    const [a]=range();
    chart.dispatchAction({type:'showTip',seriesIndex:0,dataIndexInside:i-a});
  }
  function press(id,value) {
    by(id).querySelectorAll('button').forEach(el=>el.setAttribute('aria-pressed',String(el.dataset.key===String(value))));
  }
  const idx=t=>Math.max(0,Math.min(bars.length-1,Math.ceil(t/size)+raw.prefix.length/size-1));
  const axisColor='#52697c',gridColor='#e3eaf0';
  function render() {
    painting=true;
    const ref=name==='even'?'control':'even';
    const compare=by('compare').checked;
    const narrow=by('plot').clientWidth<690;
    bars=candles(name,size); other=candles(ref,size);
    press('path',name); press('period',size); press('scenes',scene);
    by('ref').innerHTML=compare?'<i style="height:2px;vertical-align:4px;background:'+colors[ref]+'"></i>'+runNames[ref]+'收盘价':'';
    by('how').textContent=explanations[name];
    by('why').textContent=scene?labels[scene]:'滚轮缩放，拖动浏览。点选下方成交明细可逐笔核对。';
    const i0=idx(left),i1=idx(right),i=Math.min(i1,Math.max(i0,idx(focus)));
    const keys=bars.map(b=>relativeTime(b.tick));
    const x=[0,1].map(k=>({
      type:'category',gridIndex:k,data:keys,axisLabel:{show:k===1,color:axisColor,hideOverlap:true},
      axisLine:{lineStyle:{color:gridColor}},axisTick:{show:false},axisPointer:{label:{show:false}}
    }));
    const y=[0,1].map(k=>({
      type:'value',scale:k===0,gridIndex:k,splitNumber:k?3:5,
      axisLabel:{color:axisColor,showMaxLabel:false,showMinLabel:!!k,hideOverlap:true,formatter:v=>k?num(v):v.toFixed(2)},splitLine:{lineStyle:{color:gridColor}},
      axisPointer:{show:false},min:k?0:({min,max})=>Math.max(0,min-Math.max(.015,(max-min)*.11)),
      max:({min,max})=>max+Math.max(k?1:.015,(max-min)*.1)
    }));
    const levels=name==='guarded'?[[27.72,'限价 27.72','#8046a2']]:[[28.76,'前高 28.76','#597287']];
    const showZone=left<=160 && size!==20;
    const candle={
      type:'candlestick',name:'股价',data:bars.map(b=>b.v?[b.o/100,b.c/100,b.l/100,b.h/100]:['-','-','-','-']),
      itemStyle:{color:'#c84941',color0:'#058172',borderColor:'#c84941',borderColor0:'#058172'},
      barMaxWidth:22, emphasis:{disabled:true},z:4,
      markArea:showZone?{silent:true,itemStyle:{color:'#a9d1ed42'},data:[[{yAxis:27.51},{yAxis:27.66}]]}:undefined,
      markLine:{silent:true,symbol:['none','none'],data:[...(showZone?levels:[]).map(([value,label,c])=>({
        yAxis:value,lineStyle:{type:'dashed',width:1,color:c},
        label:{formatter:label,position:'insideStartTop',color:c,fontSize:11}
      })),{xAxis:keys[i],lineStyle:{type:'dashed',color:'#BA843F',width:1},label:{show:false}}]}
    };
    const line=(data,c,dash=false,axis=0)=>({
      data,type:'line',symbol:'none',showSymbol:false,silent:true,z:3,
      xAxisIndex:axis,yAxisIndex:axis,lineStyle:{width:1.55,color:c,type:dash?'dashed':'solid'}
    });
    const column=(data,c)=>({type:'bar',data,xAxisIndex:1,yAxisIndex:1,stack:'trades',
      itemStyle:{color:c},emphasis:{disabled:true},barMaxWidth:24,barWidth:'66%'});
    const series=[candle,column(bars.map(b=>b.buy+b.sell),'#66879e'),column(bars.map(b=>b.sold),'#e6a33c'),
        line(bars.map(b=>b.mean===null?'-':b.mean),'#213e56',true,1)];
    if(compare)series.push(line(other.map(b=>b.v?b.c/100:'-'),colors[ref]));
    const dx=narrow?49:62;
    const zoom={xAxisIndex:[0,1],startValue:i0,endValue:i1,minValueSpan:6,filterMode:'filter'};
    chart.setOption({
      animation:false,textStyle:{fontFamily:'Microsoft YaHei, system-ui, sans-serif'},
      grid:[{top:'5%',height:'51%',left:dx,right:16},{top:'64%',bottom:69,left:dx,right:16}],
      title:[['股价（元）',0],['成交量（股）','56.5%']].map(([text,top])=>({text,top,left:1,
         textStyle:{fontSize:11,color:axisColor,fontWeight:'normal'}})),
      tooltip:{trigger:'axis',showContent:false,triggerOn:'mousemove|click'},
      axisPointer:{link:[{xAxisIndex:'all'}],snap:true,lineStyle:{type:'dashed',color:'#5d7691'}},
      xAxis:x,yAxis:y,series,dataZoom:[
        {...zoom,type:'inside',moveOnMouseMove:'shift',preventDefaultMouseMove:false},
        {...zoom,type:'slider',height:23,bottom:8,showDetail:false,
          brushSelect:false,fillerColor:'#30699524',borderColor:gridColor}
      ],
    },true);
    show(i); drawTape(extremum(scene==='tail'));
    painting=false;
  }
  function range() {
    const slider=chart.getOption().dataZoom[0];
    const bounds=['startValue','endValue'].map((k,j)=>Number.isInteger(slider[k])?slider[k]:
        Math.round(slider[j?'end':'start']*(bars.length-1)/100));
    return bounds.map(i=>Math.max(0,Math.min(bars.length-1,i)));
  }
  function move(n) {
    const target=Math.max(0,Math.min(bars.length-1,pointer+n));
    const [l,h]=range();
    if(target<l||target>h) {
      const start=Math.min(bars.length-1-(h-l),Math.max(0,target-(target<l?0:h-l)));
      chart.dispatchAction({type:'dataZoom',startValue:start,endValue:start+(h-l)});
    }
    show(target);
    const [a]=range();
    chart.dispatchAction({type:'showTip',seriesIndex:0,dataIndexInside:target-a});
    drawTape(extremum());
  }
  chart.on('updateAxisPointer',ev=>{
    if(painting) return;
    const entry=(ev.axesInfo||[]).find(axis=>axis.axisDim==='x');
    if(entry && Number.isInteger(entry.value)) show(entry.value);
  });
  chart.on('datazoom',()=>{
    if(painting)return;
    const [l,h]=range();left=bars[l].tick;right=bars[h].tick;
    if(pointer<l||pointer>h){show(Math.floor((l+h)/2));drawTape(extremum());}
  });
  chart.getZr().on('click',e=>{
    const p=[e.offsetX,e.offsetY];
    if(![0,1].some(k=>chart.containPixel({gridIndex:k},p)))return;
    const i=chart.convertFromPixel({xAxisIndex:0},p[0]);
    if(i!==undefined)show(Math.round(i));
    drawTape(extremum());
  });
  function buttons(id,fn){
    by(id).addEventListener('click',e=>{if(e.target.dataset.key)fn(e.target.dataset.key);});
  }
  buttons('scenes',key=>{
    scene=key;[name,size,left,right,focus]=scenes[key];render();
  });
  buttons('path',key=>{name=key;scene='';render();});
  buttons('period',key=>{
    size=Number(key);scene='';
    if(right-left<7*size){left=Math.max(0,focus-5*size);right=Math.min(1600,left+10*size);left=Math.min(left,right-7*size);}
    if(right-left>480*size){left=Math.max(1,focus-75*size);right=Math.min(1600,left+150*size);}
    render();
  });
  by('compare').onchange=render;
  by('prev').onclick=()=>move(-1);
  by('next').onclick=()=>move(1);
  by('plot').onkeydown=e=>{
    if(e.key==='ArrowLeft'||e.key==='ArrowRight'){e.preventDefault();move(e.key==='ArrowLeft'?-1:1);}
  };
  by('tick').oninput=e=>seek(+e.target.value);
  by('back').onclick=()=>seek(tape-1);
  by('forward').onclick=()=>seek(tape+1);
  by('lowTick').onclick=()=>seek(80);
  by('minTick').onclick=()=>seek(extremum());
  by('maxTick').onclick=()=>seek(extremum(true));
  new ResizeObserver(()=>chart.resize()).observe(by('plot'));
  render();
})();
