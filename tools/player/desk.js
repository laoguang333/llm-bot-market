"use strict";

(() => {
  const $ = id => document.getElementById(id);
  const names = {p:"棕榈油", v:"PVC", l:"塑料", pp:"聚丙烯", bu:"沥青"};
  const modes = {parent:"继承父案例量", quantile:"父案例量分位校正", rolling:"连续时段"};
  const executionNames = {tasks:"分组任务", curve:"供需曲线"};
  const roles = {background:"背景组", retail:"普通交易者", maker:"做市组"};
  const {direction, clock, signed} = Tape;
  const number = new Intl.NumberFormat("en-US", {maximumFractionDigits:2});
  const fmt = n => number.format(Math.abs(n) < 0.005 ? 0 : n);
  const fmtPrice = n => String(+n.toFixed(2));
  const money = n => (n > 0.005 ? "+" : "") + fmt(n);
  const statusNames = {filled:"已成交",open:"挂单中",ioc:"余量已撤",canceled:"已撤单",expired:"收局撤单"};
  const set = (id, str) => { $(id).textContent = str; };
  const signColor = (id, n) => { $(id).className = direction(Math.abs(n)<0.005?0:n); };
  let state, scene, version, chart;
  let playing = false, busy = false, autoJob = null, timer, tickAt, blocked = false;
  let rest = false, tab = "orders", errorTimer;
  const ended = () => state && state.step >= state.end;
  const openOrder = () => state?.orders.at(-1)?.status === "open" ? state.orders.at(-1) : null;

  function error(message, needSync = false) {
    pause();
    blocked = needSync;
    clearTimeout(errorTimer);
    $("error").hidden = false;
    $("error").querySelector("span").textContent = message;
    $("sync").hidden = !needSync;
    $("dismiss").hidden = needSync;
    if (!needSync) errorTimer = setTimeout(() => { $("error").hidden = true; }, 5000);
    controls();
  }

  // The actor sends corrections starting at the still-open candle and most
  // recent ticket. Refreshes get a complete snapshot, never a second order.
  function apply(message) {
    const s = message.state;
    if (s.warm) {
      state = s;
      scene = message.scenario;
      $("limit").value = s.last;
      $("quantity").max = s.account.cap * 2;
      $("quantity").value = Math.min(Number($("quantity").value) || 50, s.account.cap);
    } else {
      for (const [key, from] of [["live",s.bar_from],["idle",s.bar_from],["orders",s.order_from],["fills",s.fill_from]]) {
        if (from > state[key].length) throw new Error("数据未衔接，请同步本局。");
        const list = state[key];
        list.length = from;
        for (const item of s[key]) list.push(item);
        s[key] = list;
      }
      state = {...state,...s};
    }
    version = message.version;
    if (ended()) pause();
    $("loading").hidden = true;
    document.querySelector("main").hidden = false;
    if (!chart) chart = new Tape.Chart();
    render();
  }

  function loading(visible, title = "正在建立模拟市场", message = "载入历史案例，生成开局前的 4,680 分钟行情…", retry = false) {
    $("loading").hidden = !visible;
    document.querySelector("main").hidden = visible;
    $("loading").querySelector("strong").textContent = title;
    $("loading").querySelector(".loader").hidden = retry;
    set("load-text", message);
    $("reconnect").hidden = !retry;
    for (const btn of document.querySelectorAll("nav button")) btn.disabled = visible;
  }

  async function connect() {
    pause();
    busy = true;
    $("error").hidden = true;
    loading(true);
    try {
      const response = await fetch("/api/state", {cache:"no-store"});
      const message = await response.json();
      if (!response.ok) throw new Error(message.error || "本地服务不可用");
      blocked = false;
      loading(false);
      apply(message);
    } catch (e) {
      blocked = true;
      loading(true,"无法载入模拟盘",e.message,true);
    } finally {
      busy = false;
      controls();
    }
  }

  async function send(cmd) {
    const reset = cmd.op === "new" || cmd.op === "reset";
    if (reset) loading(true);
    try {
      const res = await fetch("/api/action", {
        method:"POST", headers:{"Content-Type":"application/json"},
        body:JSON.stringify({version,cmd})
      });
      const data = await res.json();
      if (reset) loading(false);
      if (!res.ok) {
        error(data.error || "操作失败", res.status === 409 || res.status >= 500);
        return;
      }
      if (data.stopped) {
        blocked = true;
        const launcher = scene?.execution === "curve" ? "启动供需曲线模拟盘.cmd" : "启动模拟盘.cmd";
        loading(true,"本地服务已结束","下次可以双击项目根目录的「" + launcher + "」重新开始。");
        $("loading").querySelector(".loader").hidden = true;
        return;
      }
      $("error").hidden = true;
      apply(data);
      if (reset) {
        setRest(false);
        selectTab("orders");
      }
    } catch (e) {
      if (reset) loading(false);
      error("未确认本次结果，请先同步，避免重复下单。" + e.message, true);
    }
  }

  // One request in flight. Manual orders have priority over the next clock
  // pulse and retain the limit that was visible at click time.
  async function manual(cmd) {
    if (busy || blocked) return;
    busy = true;
    clearTimeout(timer);
    controls();
    try {
      if (autoJob) await autoJob;
      if (!blocked) await send(cmd);
    } finally {
      busy = false;
      controls();
      tickAt = performance.now();
      schedule();
    }
  }

  function schedule() {
    clearTimeout(timer);
    if (!playing || busy || autoJob || blocked || ended()) return;
    const speed = +$("speed").value;
    const interval = Math.max(240, 500 / speed);
    timer = setTimeout(async () => {
      if (!playing || busy || blocked || autoJob) return;
      const elapsed = performance.now() - tickAt;
      const steps = Math.max(1,Math.min(240, Math.floor(elapsed * speed / 500)));
      tickAt += steps * 500 / speed;
      if (performance.now() - tickAt > 1000) tickAt = performance.now();
      autoJob = send({op:"advance",steps});
      await autoJob;
      autoJob = null;
      schedule();
    }, Math.max(15, interval - (performance.now()-tickAt)));
  }

  function pause() {
    playing = false;
    clearTimeout(timer);
    if (state) controls();
  }

  function toggle() {
    if (!state || busy || ended() || blocked) return;
    if (playing) return pause();
    playing = true;
    tickAt = performance.now();
    controls();
    schedule();
  }

  function capPrice(side, useLimit = rest) {
    if (useLimit) return Number($("limit").value);
    const depth = side > 0 ? state.asks : state.bids;
    return depth.length ? Math.max(1,depth[0][0] + side * Number($("slip").value)) : null;
  }

  function controls() {
    if (!state || !$("loading").hidden) return;
    const disabled = busy || blocked || ended();
    const pending = openOrder();
    const pos = state.account.position;
    $("play").classList.toggle("running", playing);
    set("play",playing?"Ⅱ 暂停":"▶ 开始");
    set("status",ended()?"已收局":playing?"运行中":"暂停中");
    $("status").classList.toggle("active",playing);
    for (const b of document.querySelectorAll("[data-step],#play,#speed")) b.disabled = disabled;
    for (const id of ["retry","new","stop"]) $(id).disabled = busy || blocked;
    for (const [id,side] of [["buy",1],["sell",-1]]) {
      const px = capPrice(side);
      $(id).disabled = disabled || !!pending || !Number.isSafeInteger(px) || px <= 0;
      set(id+"-price",px>0 ? (side===1?"≤ ":"≥ ")+px:"暂无报价");
    }
    $("export").disabled = busy;
    $("cancel").disabled = disabled || !pending;
    set("cancel",pending?"撤单 " + fmt(Math.abs(pending.signed) - pending.filled) + " 手":"撤单");
    $("close").disabled = disabled || !!pending || !pos || !capPrice(-Math.sign(pos),false);
    set("close",pos ? "平" + (pos>0?"多":"空") + " " + fmt(Math.abs(pos)) + " 手":"平仓");
    $("close").title = "按对手价，容许 " + $("slip").value + " 跳滑点。余量仍持有";
    if (pos && rest) set("close", "平" + (pos>0?"多":"空") + " · IOC " + $("slip").value + " 跳");
    const order = state.orders.at(-1);
    let note;
    if (ended()) {
      note = pos ? "本局结束，剩余 " + fmt(Math.abs(pos)) + " 手按最新价估值，尚未实际退出。" : "本局结束。已平仓，可导出本局或重来。";
    } else if (order) {
      const price = order.filled ? " · 均价 " + fmtPrice(order.value/order.filled) : "";
      note = (order.signed > 0?"买入 ":"卖出 ") + fmt(order.filled) + " / " + fmt(Math.abs(order.signed)) + " 手" + price +
        " · " + (pending ? "余单挂在 " + order.limit : statusNames[order.status]);
      if (order.status === "ioc" && pos) note += " · 仍持" + (pos>0?"多":"空") + fmt(Math.abs(pos)) + " 手";
    } else {
      note = rest ? "按指定价格成交，余量继续排队。挂新单前需先撤单。" :
        "按对手价加减滑点成交，未成交部分自动撤回。买卖可反向开仓。";
    }
    if (state.account.free < 0 && !pending && !ended()) note = "保证金不足，仅能减仓。 " + note;
    set("notice",note);
    $("notice").classList.toggle("pending",!!pending || state.account.free<0 || ended());
  }

  function book() {
    const {bids,asks} = state;
    const max = Math.max(1,...bids.slice(0,5).concat(asks.slice(0,5)).map(row=>row[1]));
    const pending = openOrder();
    for (const [key,side,levels] of [["asks",-1,asks],["bids",1,bids]]) {
      const list = $(key);
      if (!list.children.length) {
        for (let i = 0; i < 5; i++) {
          const b = document.createElement("button");
          b.innerHTML = "<span></span><span></span><span></span><span></span>";
          b.onclick = () => { setRest(true,Number(b.dataset.px)); };
          list.appendChild(b);
        }
      }
      let sum = 0;
      const totals = levels.slice(0,5).map(level => (sum += level[1]));
      Array.from(list.children).forEach((button, row) => {
        const i = side > 0 ? row : 4-row;
        const level = levels[i];
        const [px,qty,n] = level || [null,0,0];
        const own = pending && pending.limit === px && Math.sign(pending.signed) === side;
        const [title,price,size,total] = button.children;
        button.className = "level " + (side>0?"fall":"rise") + (own?" own":"");
        button.style.setProperty("--size",(qty*100/max).toFixed(1)+"%");
        button.dataset.px = px;
        button.disabled = !level || ended();
        button.title = level ? n + " 笔委托，累计 " + fmt(totals[i]) + " 手，点击填入限价 " + px : "无委托";
        title.textContent = (side>0?"买":"卖") + (i+1) + (own?" · 我":"");
        price.textContent = px ?? "—";
        size.textContent = level ? fmt(qty) : "—";
        total.textContent = level ? fmt(totals[i]) : "—";
      });
    }
    set("spread", bids.length && asks.length ? "差 " + (asks[0][0]-bids[0][0]) + " 跳" : "单边盘口");
  }

  function journal() {
    const a = state.account;
    const log = $("log");
    set("order-count",state.orders.length);
    set("fill-count",state.fills.length);
    if (tab === "wallet") {
      const items = [
        ["初始资金",fmt(a.capital)],["当前权益",fmt(a.equity)],["持仓保证金",fmt(a.margin)],
        ["挂单预留",fmt(a.reserved)],["持仓上限",fmt(a.cap)+" 手"],
        ["累计成交",fmt(a.traded)+" 手"],["累计费用",fmt(a.fees)],["最大回撤",fmt(a.drawdown)],
        ["已实现（扣全部费用）",money(a.realized)],["收益率",(100*a.net/a.capital).toFixed(4)+"%"]
      ];
      log.innerHTML = '<div class="wallet">' + items.map(([key,value]) =>
        '<span>' + key + '<b>' + value + '</b></span>').join("") + '</div>';
      return;
    }
    const orders = tab === "orders";
    const data = state[tab];
    if (!data.length) {
      log.innerHTML = '<div class="empty"><strong>' + (orders?"本局暂无委托":"本局暂无成交") +
        '</strong>' + (orders ? "点「买入」或「卖出」试一笔，推进 10 秒看看价差。" :
          "挂单排队期间，可以在委托页查看未成交的手数。") + '</div>';
      return;
    }
    const columns = orders ? ["时间","方向","类型","限价","成交 / 委托","成交均价","状态"] :
      ["时间","方向","价格","手数","成交方式","对手组别","手续费"];
    const n = Math.min(data.length,200);
    let html = '<table><thead><tr>' + columns.map(k=>'<th>'+k+'</th>').join("") + '</tr></thead><tbody>';
    for (let i = data.length-1; i >= data.length - n; i--) {
      const item = data[i];
      html += '<tr><td><button class="locate" data-at="' + item.at +
        '" title="暂停并定位到所在 K 线">' + clock(item.at,true) + '</button></td><td class="text ' + direction(item.signed) +
        '">' + (item.signed>0?"买入":"卖出") + '</td>';
      if (orders) {
        const status = item.status;
        const part = item.filled > 0 && item.filled < Math.abs(item.signed);
        html += '<td class="text">' + (item.rest?"限价":"IOC") + '</td><td>' + item.limit +
          '</td><td>' + fmt(item.filled) + ' / ' + fmt(Math.abs(item.signed)) + '</td><td>' +
          (item.filled ? fmtPrice(item.value / item.filled) : "—") + '</td><td class="text ' +
          (status==="open"?"gold":"") + '">' + (part?"部分成交 · ":"") + statusNames[status] + '</td>';
      } else {
        html += '<td>' + item.price + '</td><td>' + fmt(Math.abs(item.signed)) + '</td><td class="text">' +
          (item.passive?"挂单":"主动") + '</td><td class="text">' + roles[item.other] + '</td><td>' +
          fmt(Math.abs(item.signed)*0.5) + '</td>';
      }
      html += '</tr>';
    }
    if (data.length > n) html += '<tr><td colspan="7" class="text">显示最新 200 笔，导出可查看全部记录。</td></tr>';
    log.innerHTML = html + '</tbody></table>';
  }

  function render() {
    const s = state, a = s.account, pos = a.position;
    const initial = s.warm.at(-1)[3];
    const delta = s.last-initial;
    set("scene", (executionNames[scene.execution] || "分组任务") + "　·　" + modes[scene.mode] + "　·　种子 " + scene.seed);
    set("product",names[scene.code]);
    set("symbol",scene.code.toUpperCase() + "  ·  模拟");
    set("last",s.last);
    signColor("last",delta);
    set("change",signed(delta) + "  " + (delta>0?"+":"") + (delta*100/initial).toFixed(2)+"%");
    signColor("change",delta);
    set("impact",signed(s.last-s.baseline)+" 跳");
    signColor("impact",s.last-s.baseline);
    set("base","对照价 " + s.baseline);
    set("position",pos ? (pos>0?"多 ":"空 ") + fmt(Math.abs(pos)) + " 手" : "空仓");
    signColor("position",pos);
    set("average","持仓均价 " + (pos?fmtPrice(a.average):"—"));
    set("net",money(a.net)); signColor("net",a.net);
    set("realized","已实现 " + money(a.realized));
    set("floating",money(a.floating)); signColor("floating",a.floating);
    set("fees","手续费 " + fmt(a.fees));
    set("available",fmt(a.free));
    $("available").classList.toggle("gold",a.free<0);
    set("margin","占用 " + fmt(a.margin+a.reserved));
    set("time",clock(s.step,true));
    $("progress").style.width = (s.step*100/s.end) + "%";
    book();
    controls();
    const current = s.orders.at(-1);
    const revision = [s.orders.length, s.fills.length, current?.status].join("/");
    if (tab==="wallet" || s.warm !== render.previous || render.revision !== revision) journal();
    render.previous = s.warm;
    render.revision = revision;
    chart.draw(state);
  }

  function selectTab(value) {
    tab = value;
    for (const btn of $("tabs").children) btn.setAttribute("aria-pressed", String(btn.dataset.tab === tab));
    $("log").scrollTop = 0;
    journal();
  }

  function setRest(value, px) {
    if (value && (!rest || px != null)) $("limit").value = px ?? state.last;
    rest = value;
    $("price-field").hidden = !rest;
    $("slip-field").hidden = rest;
    for (const button of $("type").children) {
      button.setAttribute("aria-pressed", String(+button.dataset.rest === Number(rest)));
    }
    controls();
  }

  function place(side) {
    const q = $("quantity").valueAsNumber;
    if (!$("quantity").checkValidity() || !Number.isSafeInteger(q) || q < 1)
      return error("请填写有效的整数手数。");
    const limit = capPrice(side);
    if (!Number.isSafeInteger(limit) || limit < 1) return error("请输入正整数价格。");
    manual({op:"order",signed:side*q,limit,rest});
  }

  function confirmAction(op) {
    pause();
    const d = $("confirm");
    d.querySelector("h2").textContent = op === "reset" ? "从同一盘口重来？" : "结束本地服务？";
    d.querySelector("p").textContent = (op === "reset" ? "重来后种子与初始盘口不变。" :
      "所有页面都会断开连接。") + "当前记录将被清空，需要留存时请先导出。";
    $("confirm-ok").onclick = () => { d.close(); manual({op}); };
    d.showModal();
  }

  function exportRun() {
    pause();
    const info = {
      format:"retail-lab-player-v1",scenario:scene,
      units:{clock:"half-second, relative to start",prices:"ticks",volume:"lots",
        candles:"10s [open,high,low,close,volume]; last candle may be partial",
        events:"at = end of half-second fill slot, signed > 0 for buy",fee:0.5},
      start:state.warm.at(-1)[3],step:state.step,account:state.account,
      orders:state.orders,fills:state.fills,live:state.live,idle:state.idle,
    };
    const url = URL.createObjectURL(new Blob([JSON.stringify(info)], {type:"application/json"}));
    const a = document.createElement("a");
    a.href = url;
    a.download = "player-" + scene.code + "-" + scene.seed + "-" + scene.mode + "-" + (scene.execution || "tasks") + "-" + state.step + ".json";
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1500);
  }

  $("log").onclick = e => {
    const time = e.target.closest("button[data-at]");
    if (!time) return;
    pause();
    chart.locate(+time.dataset.at);
  };
  $("play").onclick = toggle;
  $("speed").onchange = () => { tickAt = performance.now(); schedule(); };
  for (const b of document.querySelectorAll("[data-step]")) {
    b.onclick = () => { pause(); manual({op:"advance",steps:+b.dataset.step}); };
  }
  for (const b of $("tabs").children) b.onclick = () => selectTab(b.dataset.tab);
  for (const b of $("type").children) b.onclick = () => setRest(b.dataset.rest === "1");
  for (const b of document.querySelectorAll("[data-qty]")) {
    b.onclick = () => { $("quantity").value = b.dataset.qty; };
  }
  for (const b of document.querySelectorAll("[data-delta],[data-price]")) {
    b.onclick = () => {
      const input = $(b.dataset.price ? "limit" : "quantity");
      input.value = Math.max(1,(Number(input.value)||0) + Number(b.dataset.price || b.dataset.delta));
      controls();
    };
  }
  $("limit").oninput = controls;
  $("slip").onchange = controls;
  $("buy").onclick = () => place(1);
  $("sell").onclick = () => place(-1);
  $("cancel").onclick = () => manual({op:"cancel"});
  $("close").onclick = () => manual({op:"close",limit:capPrice(-Math.sign(state.account.position),false)});
  $("retry").onclick = () => confirmAction("reset");
  $("stop").onclick = () => confirmAction("stop");
  $("help").onclick = () => { pause(); $("guide").showModal(); };
  $("new").onclick = () => {
    pause();
    $("code").value = scene.code;
    $("mode").value = scene.mode;
    $("execution").value = scene.execution || "tasks";
    $("execution").disabled = !scene.execution;
    $("seed").value = scene.seed;
    $("settings").showModal();
  };
  $("random").onclick = () => { $("seed").value = 1 + Math.floor(Math.random()*2147483647); };
  $("config").onsubmit = e => {
    e.preventDefault();
    $("settings").close();
    manual({op:"new",code:$("code").value,seed:+$("seed").value,mode:$("mode").value,execution:$("execution").value});
  };
  $("sync").onclick = $("reconnect").onclick = connect;
  $("dismiss").onclick = () => { $("error").hidden = true; };
  $("export").onclick = async () => {
    if (busy) return;
    pause();
    if (autoJob) await autoJob;
    exportRun();
  };
  for (const b of document.querySelectorAll("[data-dismiss]")) b.onclick = () => b.closest("dialog").close();
  document.addEventListener("visibilitychange", () => { if (document.hidden) pause(); });
  window.addEventListener("pagehide",pause);
  document.addEventListener("keydown", e => {
    if (e.code !== "Space" || e.repeat || e.target.closest("input,select,dialog") ||
        document.querySelector("dialog[open]") || !$("loading").hidden) return;
    e.preventDefault();
    toggle();
  });
  connect();
})();
