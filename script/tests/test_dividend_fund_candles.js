"use strict";
// Exercise the real ECharts geometry and selectors without a browser or network.
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const vm = require("node:vm");
const ec = require("../common/vendor/echarts-5.6.0.min.js");
const root = path.resolve(__dirname, "../dividend/replay/web");
const read = f => fs.readFileSync(path.join(root, f),"utf8").replaceAll("\r\n","\n");
function check(width, height) {
  let chart;
  const element = id=>({
    id, innerHTML:"", textContent:"", children:[], style:{}, dataset:{}, classList:{toggle(){}},
    attributes:{},clientWidth:width,appendChild(x){this.children.push(x)},
    replaceChildren(){this.children=[]},setAttribute(k,v){this.attributes[k]=v},
    querySelectorAll(key){assert.equal(key,"[data-count]");return controls}
  });
  const controls=[0,120,60].map(count=>({...element("button"),dataset:{count}}));
  const reg=new Map();
  const get=id=>{if(!reg.has(id))reg.set(id,element(id));return reg.get(id)};
  const hooks={};
  const win={innerHeight:height,devicePixelRatio:1.25,addEventListener(name,fn){hooks[name]=fn}};
  const doc={getElementById:get,body:element("body"),createElement:element};
  const echarts={init(){
    const options=()=>({width,height:parseInt(get("barArea").style.height)});
    chart=ec.init(null,null,{...options(),renderer:"svg",ssr:true});
    const resize=chart.resize.bind(chart);
    chart.resize=(args)=>resize({...args,...options()});
    return chart;
  }};
  const context=vm.createContext({window:win,document:doc,location:{hash:""},echarts,console,
                                  clearInterval,setInterval,clearTimeout,setTimeout});
  const assets=["funds-rivals.js","funds-kline.js","funds-data.js","funds-rematch.js","funds-open.js"].map(read);
  const latest=process.argv[2] || path.join(root,"funds-intent.js");
  if(fs.existsSync(latest)) assets.push(fs.readFileSync(latest,"utf8"));
  const page=fs.readFileSync(path.resolve(__dirname,"../../docs/dividend/replay/funds.html"), "utf8");
  const entry=page.match(/<script>([\s\S]*?)<\/script>/)[1];
  const click=id=>get(id).onclick();
  const symbol=i=>get("symbols").children[i].onclick();
  const score=i=>get("rounds").children[i].onclick();
  function verify(count, first, last, expected) {
    const opt=chart.getOption();
    const candles=opt.series.filter(s=>s.type==="candlestick");
    assert.equal(candles.length,count);
    assert.equal(opt.series.filter(s=>s.type==="bar").length,count);
    assert.equal(opt.dataZoom[0].startValue,first-1);
    assert.equal(opt.dataZoom[0].endValue,last-1);
    assert.match(get("rangeText").textContent,new RegExp("第 "+first+"–"+last+" 日"));
    assert.equal(get("barLabels").children.length,count);
    assert.equal(candles.at(-1).data[499][1],expected);
    const svg=chart.renderToSVGString();
    assert(!svg.includes("NaN")&&!svg.includes("undefined"),"nonfinite SVG");
    assert(svg.includes("#ff7676") && svg.includes("#43ceb1"));
    for(let i=0;i<opt.grid.length;i++) {
      const a=chart.convertToPixel({xAxisIndex:i},first-1);
      const b=chart.convertToPixel({xAxisIndex:i},last-1);
      assert(a>0 && b<width && a<b,"visible candlesticks");
    }
  }
  try {
    vm.runInContext(assets.join("\n")+"\n"+entry,context);
    const rows = context => vm.runInContext('game.intent.rows',context);
    const extended = assets.length === 6;
    const offset = extended ? 2 : 0;
    assert.equal(get("rounds").children.length,7+offset);
    if (extended) {
      const last = vm.runInContext("game.tape.rows[4][499][1] / 100",context);
      verify(5,1,500,last);
      assert.equal(get("peak").hidden,false);
      assert.match(get("peak").textContent,/第 427 日回澜反超/);
      click("peak");
      verify(5,407,447,last);
      assert.match(get("observation").textContent,/第 427 日/);
      assert(get("barLabels").children[4].innerHTML.includes("57.57"));
      assert(get("barLabels").children[4].innerHTML.includes("-24.39%"));
      click("viewHold");
      assert.match(get("peak").textContent,/第 427 日对照/);
      verify(5,407,447,49.67);
      click("viewBars");
      controls[0].onclick();
      assert.equal(get("viewRivals").hidden,false);
      if (vm.runInContext("!!game.solo", context)) {
        assert.equal(get("soloModes").children.length, 4);
        for (let j=0;j<3;j++){
          const c=vm.runInContext("game.solo[" + j + "].rows[4][499][1] / 100", context);
          get("soloModes").children[j+1].onclick();
          verify(5,1,500,c);
          assert.match(get("context").textContent,/本版仅/);
        }
      }
      score(1);
      assert.equal(get("soloModes").children.length,4);
      for (const [j, close] of [33.5,34.22,35.2].entries()) {
        get("soloModes").children[j+1].onclick();
        verify(5,1,500,close);
        assert.match(get("context").textContent,/另两家持原仓/);
      }
      click("viewHold");verify(5,1,500,49.67);
      score(0);
      click("viewBars");
      click("viewRivals");
      assert.equal(get("rivalsPanel").hidden,false);
      assert.equal(get("results").hidden,true);
      assert.equal(get("marketPanel").hidden,true);
      assert.equal(rows(context).length,11385);
      assert.equal(get("rivalStocks").children.length,5);
      assert.match(get("rivalScores").innerHTML,/潮汐/);
      assert.match(get("auditCount").textContent,/56,925/);
      assert.match(get("pathComparison").textContent,/盘中判断 .*%.*同场 .*%.*单独交易 .*%/);
      for (let s=0;s<5;s++){
        get("rivalStocks").children[s].onclick();
        for(const id of ["netBuy","netSell","clash","allBuy","allSell","supply","absorb"]) {
          if (get(id).disabled) continue;
          click(id);
          const p=+get("forecastTime").value;
          const r=rows(context)[p][s];
          const x=r.slice(2,5);
          if (id==="supply" || id==="absorb"){
            const sign = id==="supply" ? 1 : -1;
            const seller = x.findIndex(q => q*sign<=-40);
            assert(seller>=0 && x.filter(q=>q*sign>=40).length===2);
            assert.equal(r[5+seller*2],sign);
            assert.equal(r[6+seller*2],sign);
            assert.match(get("calls").innerHTML,/逆向/);
          }
          if (id==="netBuy") assert(Math.min(...x)>=40);
          if (id==="allBuy") assert(Math.min(...x)>=40 && r.slice(5).every(n=>n===1));
          if (id==="allSell") assert(Math.max(...x)<=-40 && r.slice(5).every(n=>n===-1));
          if (id==="netSell") assert(Math.max(...x)<=-40);
          if (id==="clash") assert(Math.min(...x)<=-40&&Math.max(...x)>=40);
          assert(!/NaN|undefined/.test(get("calls").innerHTML));
          assert(get("rivalPrice").textContent.includes((r[0]/100).toFixed(2)));
        }
      }
      get("forecastTime").value=0;
      get("forecastTime").oninput();
      click("earlier");
      assert.equal(+get("forecastTime").value,0);
      click("later");
      assert.match(get("rivalTime").textContent,/45–84/);
      assert.equal(get("intervalLink").href,"#rivals-S5-40");
      context.location.hash="#rivals-S3-1280";
      hooks.hashchange();
      assert.match(get("rivalTime").textContent,/S3 · 第 2 日 .*85–124/);
      assert.equal(+get("forecastTime").value,25);
      assert.equal(get("intervalLink").href,context.location.hash);
      context.location.hash="";
      get("forecastTime").value=23*197;
      get("forecastTime").oninput();
      click("jumpChart");
      assert.match(get("observation").textContent,/第 198 日/);
      assert.equal(get("barLabels").children.length,1);
      assert.equal(get("rivalsPanel").hidden,true);
      score(1);
      assert.equal(get("viewRivals").hidden,true);
      score(2);
    }
    verify(5,1,500,39.72);
    assert(get("barLabels").children[4].innerHTML.includes("39.72"));
    click("worst");
    assert.match(get("observation").textContent,/第 232 日/);
    click("peak");
    assert.match(get("observation").textContent,/第 429 日/);
    assert(get("barLabels").children[4].innerHTML.includes("47.91"));
    const zoom=chart.getOption().dataZoom[0];
    const a=zoom.startValue+1,b=zoom.endValue+1;
    symbol(5);click("divToggle");
    verify(1,a,b,39.72);
    assert.equal(chart.getOption().series[2].data[499],250);
    const day=430;
    chart.getZr().trigger("click",{
      offsetX:chart.convertToPixel({xAxisIndex:0},day-1),
      offsetY:chart.convertToPixel({yAxisIndex:0},38)
    });
    assert.match(get("observation").textContent,/第 430 日/);
    assert(get("barLabels").children[0].innerHTML.includes("-19.03%"));
    score(offset+1);verify(1,a,b,52.84);
    click("viewHold");verify(1,a,b,49.67);
    assert(get("context").textContent.includes("25,814,870"));
    score(offset);verify(1,a,b,39.72);
    click("viewFunds");
    assert.equal(get("results").hidden,false);
    assert.equal(get("date").textContent,"第 430 / 500 日");
    click("viewBars");
    controls[2].onclick();verify(1,371,430,39.72);
    chart.dispatchAction({type:"dataZoom",startValue:44,endValue:101});
    assert.match(get("rangeText").textContent,/第 45–102 日/);
    symbol(0);verify(5,45,102,39.72);
    controls[0].onclick();verify(5,1,500,39.72);
    for(let i=2+offset;i<7+offset;i++){
      score(i);assert.equal(get("barLabels").children.length,5);
      assert.equal(get("viewHold").hidden,true);
    }
    console.log(width+"px verified five stocks, actual session OHLCV, synchronized zoom, selection and historical games");
  } finally {
    if(chart)chart.dispose();
  }
}
try {
  check(1190,900); check(372,760);
} catch (e) {console.error(e.stack.slice(-1300));process.exitCode=1}
