/* Offline reader. The only inputs are the paired aggregates in evidence.js. */
(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const colors = ["#79ded2", "#ffbf79", "#90afff", "#ee97c1", "#c2d595", "#c8a6fe"];
  const labels = {p:"P 棕榈油",v:"V PVC",l:"L 塑料",pp:"PP 聚丙烯",bu:"BU 沥青"};
  const views = {orders:"执行方式", slip:"滑点", wait:"补单间隔", rules:"报价与检索", phase:"下单时点"};
  const methods = {
    orders:[["size","同样 500 手"],["price","守价和追价"],["big","持续 1 分钟"]],
    wait:[["ioc500","单笔 500 手"],["pace500","分批 500 手"],["wide5000","宽限价 5,000 手"]],
    rules:[["pace2000","分批 2,000 手"],["pace500","分批 500 手"],["ioc500","单笔 500 手"]],
    phase:[["pace500","分批 500 手"],["pace2000","分批 2,000 手"]]
  };
  let code = "p", view = "orders";
  const num = (v,n=1) => v == null ? "—" : v.toLocaleString("zh-CN",{minimumFractionDigits:n,maximumFractionDigits:n});
  const pct = x => num(x*100)+"%";
  const round = x => num(x,0);
  const chart = echarts.init($("chart"),null,{renderer:"svg"});
  const card = (k,v,u,note) => '<article><p>'+k+'</p><div class="num">'+v+'<span>'+u+'</span></div><small>'+note+'</small></article>';
  const row = (k,v) => '<div class="row"><span>'+k+'</span><b>'+v+'</b></div>';
  const get = (a,t,i=1) => a.path.find(r=>r[0]===t)?.[i];
  function buttons(id, choices, action) {
    for (const [k,name] of Object.entries(choices)) {
      const b=document.createElement("button");
      b.dataset.key=k; b.textContent=name;
      b.onclick=()=>{action(k);draw();};
      $(id).append(b);
    }
  }
  function switchView(k) {
    view=k;
    const select=$("variant");
    select.innerHTML=(methods[k]||[]).map(([key,label])=>'<option value="'+key+'">'+label+'</option>').join("");
    select.hidden=!methods[k];
    $("span").disabled=k==="phase";
    if(k==="phase") $("span").value="60";
    if(k==="wait") $("span").value="10";
    if(k==="rules" || k==="orders") $("span").value="60";
  }

  function draw() {
    for(const b of document.querySelectorAll("button[data-key]")) {
      b.setAttribute("aria-pressed",String(b.dataset.key===(b.parentElement.id==="products"?code:view)));
    }
    const d=EVIDENCE[code], main=d.main, probe=d.probe, c=d.compare, l=d.natural;
    const variant=$("variant").value, phase=view==="phase", rules=view==="rules";
    const same=pct(c.identical/c.n);
    $("cards").innerHTML=
      card("一档挂量中位数",l.sim.depth.median,"手","真实样本 "+l.real.depth.median+" 手，买卖两侧合并")+
      card("单侧总挂量中位数",l.sim.all.median,"手","其中对手价外 5 跳内中位数 "+l.sim.band.median+" 手")+
      card("500 和 5,000 手成交相同",same,"","默认 IOC，对手价外 5 跳")+
      card("1 秒时新挂量的来源",pct(c.refill[2].by[2]),"背景组","按 1 秒时原价格范围内的新挂量计算");
    $("l1").innerHTML="<h3>无玩家盘口 · 模拟 / 真实</h3>"+
      row("厚挂单 · 一档 P99",l.sim.depth.p99+" / "+l.real.depth.p99+" 手")+
      row("半秒内无成交",pct(l.sim.blank)+" / "+pct(l.real.blank))+
      row("一跳价差",pct(l.sim.touch)+" / "+pct(l.real.touch))+
      row("一跳冲击后 1 秒内回价",pct(l.matched.sweep.sim[1])+" / "+pct(l.matched.sweep.real[1]))+
      "<p>回价按一档快照匹配。报价回到原价，不代表挂量已恢复。</p>";
    let lines=[],title,method,question,insight;
    if (view==="orders") {
      if(variant==="size") {
        title="同样提交 500 手";
        lines=[["一次 IOC",main.ioc500],["剩余挂单",main.rest500],["分 10 秒追价",main.pace500]];
        method="单笔 IOC 的余量当即撤销。限价单把余量留到第 60 秒。分批组每半秒根据最新对手价重算限价并追补欠量。三组容许滑点均为 5 跳。";
        question="同一笔预算，能用掉多少？";
        insight="单笔平均成交 <strong>"+num(main.ioc500.final)+" 手</strong>。分批平均成交 <strong>"+num(main.pace500.final)+" 手</strong>。第 10 秒的平均价格冲击分别为 "+num(get(main.ioc500,10))+" 和 "+num(get(main.pace500,10))+" 跳。";
      } else if(variant==="price") {
        title="先把限价固定，再比较追价";
        lines=[["单笔 IOC",probe.ioc500],["分批守价",probe.fixed500],["分批追价",probe.pace500],["全量追单",probe.retry500]];
        question="新供给出现在哪里？";
        method="目标均为 500 手。分批组每半秒累计释放 25 手，持续 10 秒。守价始终沿用首单限价。追价逐笔更新限价。全量追单每次提交全部剩余量。";
        insight="只延长时间，分批守价成交 <strong>"+num(probe.fixed500.final)+" 手</strong>。再允许价格跟随盘口，增加到 <strong>"+num(probe.pace500.final)+" 手</strong>。";
      } else {
        title="参与一分钟，再尝试退出";
        lines=[["2,000 手",main.pace2000],["5,000 手",main.pace5000]];
        question="账面收益能否兑现？";
        method="两组均在 60 秒内按进度提交，分支从第 60 秒开始尝试清仓。图中始终是没有退出的持仓分支。";
        const a=main.pace2000;
        insight="2,000 手组中，<strong>"+pct(a.positive)+"</strong> 在第 60 秒账面盈利。再给 60 秒反向退出，<strong>"+pct(1-a.exit.flat/a.exit.n)+"</strong> 的已成交样本还留有仓位。";
      }
    } else if(view==="slip") {
      title="单笔 IOC · 5,000 手";
      lines=[["0 跳",probe.touch],["1 跳",probe.one],["5 跳",probe.ioc5000],["10 跳",probe.ten],["20 跳",probe.twenty],["50 跳",probe.wide5000]];
      question="限价放宽后，还剩多少单？";
      method="从当时看见的对手最优价算起。买单向上、卖单向下，未完成部分当即撤销。";
      insight="容许 50 跳时，撮合刚结束的一刻有 <strong>"+pct(probe.wide5000.no_quote)+"</strong> 扫空整个对手侧。到半秒末仍有 "+pct(probe.wide5000.gap)+" 缺该侧报价。";
    } else if(view==="wait") {
      title="只改变被玩家吃完的背景挂单";
      lines=[["正常补单",probe[variant]],["最早 2 秒",probe[variant+"_wait4"]],["最早 5 秒",probe[variant+"_wait10"]]];
      question="延后再挂，会发生什么？";
      method="只在研究分支延后同一背景席位的新挂单。原有计划到期后限制解除。仍可主动成交，普通交易者及做市组照常运行。";
      const diff=d.delays[variant+"_wait10"].last10;
      insight="最早 5 秒再挂时，第 5 秒的冲击比正常组变化 <strong>"+num(diff[0],2)+" 跳</strong>，按整局重抽的 95% 区间为 "+num(diff[1],2)+" 至 "+num(diff[2],2)+" 跳。";
    } else if (rules) {
      title="整分钟起点 · 每组都有无玩家对照";
      const r=d.mechanisms[variant];
      lines=[["原规则",r.base],["沿用案例",r.history],["连同基准价固定",r.anchor],["固定决策次数",r.flat],["全部跟现价",r.live]];
      question="什么会压住持续冲击？";
      method="沿用无玩家盘的历史案例，可保留或固定重新定价的基准。另两组分别固定普通交易者决策次数，或令普通限价始终跟随最新成交价。";
      insight="第 60 秒原规则移动 <strong>"+num(get(r.base,60))+" 跳</strong>。普通限价全部跟现价时为 <strong>"+num(get(r.live,60))+" 跳</strong>。可点击图例隐藏某组，放大其余差异。";
    } else {
      title="同一分钟内，改变第一笔订单的时点";
      const rows=Object.entries(d.phase[variant]);
      lines=[["10 秒后","20"],["60 秒后","120"],["120 秒后","240"]].map(([name,s])=>[name,{
        sample:rows[0][1].n,path:rows.map(([k,p])=>[+k/2,p.mean["last"+s],null,p.mean[s==="20"?"q20":"q120"]])
      }]);
      question="时钟对结果有多大影响？";
      method="横轴为第一笔订单在分钟内的秒数，各组都从相应时刻开始计时。500 手组用 10 秒提交，2,000 手组用 60 秒。只比较所有时点均有对手报价的分钟与方向。";
      insight="整分钟启动，60 秒后冲击 <strong>"+num(rows[0][1].mean.last120)+" 跳</strong>。在第 30 秒启动则为 <strong>"+num(d.phase[variant][60].mean.last120)+" 跳</strong>。";
    }
    $("title").textContent=title;
    $("size").textContent=labels[code]+" · 每组 "+round(lines[0][1].n||lines[0][1].sample)+" 次";
    $("hint").textContent=phase?"上图看价格，下图看成交。横轴为开始下单时的秒数。":"上图看相对无玩家盘的成交价变化，下图看玩家累计成交量。";
    $("question").textContent=question;
    $("method").textContent=method;
    $("insight").innerHTML="<p>"+insight+"</p>";
    $("caption").textContent=phase?"起点不同，成交前的盘口也会不同。线段仅连接观测点。":"横轴为首次下单后经过的秒数。悬停查看均值，点击图例可隐藏或恢复曲线。";
    render(lines,phase);
    table(lines,phase,rules);
  }
  function render(lines,phase) {
    const max=+$("span").value;
    const series=[];
    for(const [i,[name,a]] of lines.entries()){
      for(const [j,col] of [[0,1],[1,3]]){
        const data=a.path.filter(p=>p[0]<=max).map(p=>[p[0],p[col]]);
        if(!phase) data.unshift([0,0]);
        series.push({
          name,type:"line",xAxisIndex:j,yAxisIndex:j,data,
          symbol:"circle",symbolSize:5,showSymbol:true,clip:true,
          itemStyle:{color:colors[i]},lineStyle:{width:2.3,color:colors[i]},
          emphasis:{focus:"series"}
        });
      }
    }
    const axisColor="#90a4b9";
    const opts={
      animation:false,
      textStyle:{fontFamily:'system-ui, "Microsoft YaHei", sans-serif'},
      legend:{type:"scroll",top:8,left:0,right:0,textStyle:{color:"#d0deed",fontSize:12},
        pageTextStyle:{color:axisColor},pageIconColor:axisColor,data:lines.map(([name])=>name)},
      grid:[{left:50,top:70,right:20,height:142},{left:50,top:274,right:20,bottom:30}],
      axisPointer:{link:[{xAxisIndex:"all"}]},
      xAxis:[0,1].map(i=>({type:"value",min:0,max,gridIndex:i,splitNumber:6,
        axisLine:{show:true,lineStyle:{color:"#3a4a5d"},onZero:false},
        axisLabel:{color:axisColor,formatter:"{value}s",hideOverlap:true},
        splitLine:{lineStyle:{color:"#202d3b"}}})),
      yAxis:["价格冲击 / 跳","累计成交 / 手"].map((name,i)=>({
        type:"value",gridIndex:i,name,nameLocation:"end",nameGap:10,
        nameTextStyle:{color:"#a6bacf",align:"left",padding:[0,0,0,-45]},
        splitNumber:4,axisLabel:{color:axisColor},splitLine:{lineStyle:{color:"#2a3849"}}
      })),
      tooltip:{trigger:"axis",confine:true,backgroundColor:"#0c1520",borderColor:"#384b5d",
        textStyle:{color:"#deebf7",fontSize:12},
        formatter:items=>{
          const time=items[0].value[0];
          const included=new Set(items.map(i=>i.seriesName));
          return (phase?"第 "+time+" 秒开始":time+" 秒后")+
            lines.map(([name,a],i)=>{
              if(!included.has(name)) return "";
              const t=(!phase && time===0)?[0,0,0,0]:a.path.find(p=>p[0]===time);
              if(!t)return "";
              return '<br><i style="background:'+colors[i]+'"></i>'+name+"　"+num(t[1],2)+" 跳　"+num(t[3])+" 手";
            }).join("");
        }
      },series
    };
    chart.setOption(opts,true);
  }

  function table(lines,phase,rules) {
    const th=xs=>"<thead><tr>"+xs.map(x=>"<th>"+x+"</th>").join("")+"</tr></thead>";
    const tr=xs=>"<tr>"+xs.map(x=>"<td>"+x+"</td>").join("")+"</tr>";
    let headers,rows;
    if(phase){
      $("tabletitle").textContent="各起点的平均冲击";
      headers=["起点","10 秒后","60 秒后","120 秒后","10 秒成交","60 秒成交","60 秒冲击相对整分之差","差值的 95% 区间"];
      rows=Object.entries(EVIDENCE[code].phase[$("variant").value]).map(([k,r])=>{
        const m=r.mean;
        return tr([+k/2+" 秒",num(m.last20,2),num(m.last120,2),num(m.last240,2),num(m.q20),num(m.q120),
          num(r.diff,2),num(r.ci[0],2)+" 至 "+num(r.ci[1],2)]);
      });
      $("tablehint").textContent="区间按同一种子整局配对重抽 4,000 次。0 秒指整分钟开始。";
    } else {
      $("tabletitle").textContent=rules?"第 60 秒的市场反应":"各时点的冲击和退出结果";
      headers=["组别","0.5 秒","10 秒","60 秒","6 分钟","60 秒成交"];
      headers.push(...(rules?["新增普通决策","其他人成交增量","相对原规则差值","差值的 95% 区间"]:
        ["账面盈利率","清仓率","清仓后盈利率","清仓后平均净收益"]));
      rows=lines.map(([name,a],i)=>{
        const e=a.exit,z=a.one_min;
        const cells=['<i style="background:'+colors[i]+'"></i>'+name,...[0.5,10,60,360].map(t=>num(get(a,t),2)),num(get(a,60,3))];
        cells.push(...(rules?
          [round(z.decisions),round(z.extra),num(z.change,2),num(z.diff_ci[0],2)+" 至 "+num(z.diff_ci[1],2)]:
          [pct(a.positive),e?pct(e.flat/e.n):"—",e?pct(e.win):"—",e?round(e.mean)+" 点":"—"]));
        return tr(cells);
      });
      $("tablehint").textContent=rules?
        "决策和成交增量相对各自无玩家盘，排除玩家直接参与的成交。冲击差值相对原规则，按整局配对重抽。":
        "账面盈利率以第 60 秒有仓位的样本为分母。清仓率按已建仓样本计算，退出盈利率和平均净收益只统计再用 60 秒清仓成功者，已扣双边费用。横线表示未做退出测试。";
    }
    $("table").innerHTML=th(headers)+"<tbody>"+rows.join("")+"</tbody>";
  }
  buttons("products",labels,k=>{code=k;});
  buttons("views",views,switchView);
  $("span").onchange=draw;
  $("variant").onchange=draw;
  new ResizeObserver(()=>chart.resize()).observe($("chart"));
  switchView(view);
  draw();
})();
