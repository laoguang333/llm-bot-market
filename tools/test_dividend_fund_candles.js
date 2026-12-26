"use strict";
// Exercise the real ECharts geometry and selectors without a browser or network.
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const vm = require("node:vm");
const ec = require("./debugger/vendor/echarts-5.6.0.min.js");
const root = path.resolve(__dirname, "../docs/dividend-lab");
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
  const win={innerHeight:height,devicePixelRatio:1.25,addEventListener(){}};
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
  const assets=["funds-kline.js","funds-data.js","funds-rematch.js","funds-open.js"].map(read);
  const page=read("funds.html");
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
    assert.equal(get("rounds").children.length,7);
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
    score(1);verify(1,a,b,52.84);
    click("viewHold");verify(1,a,b,49.67);
    assert(get("context").textContent.includes("25,814,870"));
    score(0);verify(1,a,b,39.72);
    click("viewFunds");
    assert.equal(get("results").hidden,false);
    assert.equal(get("date").textContent,"第 430 / 500 日");
    click("viewBars");
    controls[2].onclick();verify(1,371,430,39.72);
    chart.dispatchAction({type:"dataZoom",startValue:44,endValue:101});
    assert.match(get("rangeText").textContent,/第 45–102 日/);
    symbol(0);verify(5,45,102,39.72);
    controls[0].onclick();verify(5,1,500,39.72);
    for(let i=2;i<7;i++){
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
