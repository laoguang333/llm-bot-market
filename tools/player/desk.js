"use strict";

(() => {
  const $ = id => document.getElementById(id);
  const names = {p:"棕榈油", v:"PVC", l:"塑料", pp:"聚丙烯", bu:"沥青"};
  const modes = {parent:"继承父案例量", quantile:"父案例量分位校正", rolling:"连续时段"};
  const executionNames = {tasks:"分组任务", curve:"供需曲线"};
  const roles = {background:"背景组", retail:"普通交易者", maker:"做市组"};
  const botRules = {
    ambush:["远价承接","急涨急跌时在更远的价位等待。只在真实成交后挂反向单，争取赚取回摆。"],
    nudge:["承接后小推","同样等待远价成交。接到至少 12 手后，尝试两次各 3 手的同向主动单。"],
    fade:["一档承接","遇到快速单边行情，在反方向的一档排队，等待价格回摆。"],
    wait:["建仓等待","顺着行情排队建仓。成交至少 18 手后等待五次观察机会，再尝试退出。"],
    push:["建仓试推","顺势排队建仓。成交至少 18 手后尝试五次各 24 手的主动单，再尝试退出。"],
    follow:["顺势追单","发现量价信号就主动追单，然后挂反向单退出。"],
    random:["一档随机","出现同一量价信号后随机选方向，在一档排队建仓，作为对照。"],
    far_random:["远价随机","出现同一量价信号后随机选方向。沿用远价承接的距离和退出规则。"]
  };
  const phases = {scan:"观察",build:"建仓",test:"观察反应",offer:"挂单退出",exit:"主动退出",pause:"等待"};
  const actions = {reserve:"远价埋单",build:"排队建仓",push:"试推",nudge:"小推",follow:"追单",
    offer:"挂单退出",exit:"主动退出",finish:"收局减仓",margin:"保证金减仓"};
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
        const launcher = scene?.crowd ? "启动行为模拟盘.cmd" :
          scene?.execution === "curve" ? "启动供需曲线模拟盘.cmd" : "启动模拟盘.cmd";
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
    $("finish").disabled = disabled;
    $("review").hidden = !scene.crowd || (!!state.bot && !ended());
    $("review").disabled = busy || blocked || (!ended() && (!!pos || !!pending));
    $("review").title = ended() ? "对照无玩家盘，查看行为成交" : "平仓并撤单后可快进到收局";
    set("review", ended() ? "行为复盘" : "快进复盘");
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
          b.onclick = () => { if (!state.bot) setRest(true,Number(b.dataset.px)); };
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
        button.setAttribute("aria-disabled", String(button.disabled || !!state.bot));
        button.title = level ? n + " 笔委托，累计 " + fmt(totals[i]) + " 手" +
          (state.bot ? "" : "，点击填入限价 " + px) : "无委托";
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
        '</strong>' + (state.bot ? "开始播放或向前推进，查看操盘 bot 的委托与成交。" :
          orders ? "点「买入」或「卖出」试一笔，推进 10 秒看看价差。" :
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
        const tag = actions[item.tag] ? actions[item.tag] + " · " : "";
        html += '<td class="text">' + tag + (item.rest?"限价":"IOC") + '</td><td>' + item.limit +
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

  function operatorPanel() {
    const bot = state.bot, a = state.account;
    $("manual-ticket").hidden = !!bot;
    $("auto-ticket").hidden = !bot;
    set("book-hint", bot ? "含本方挂单" : "点选价格挂单");
    if (!bot) return;
    const [name,rule] = botRules[scene.operator];
    const order = state.orders.at(-1);
    set("bot-name","操盘 bot · " + name);
    set("bot-rule",rule);
    set("bot-stage",ended() ? (a.position ? "未平完" : "已收局") : phases[bot.stage]);
    set("bot-net",money(bot.closed_net));
    signColor("bot-net",bot.closed_net);
    set("bot-rounds",fmt(bot.wins)+" / "+fmt(bot.rounds));
    set("bot-drawdown",fmt(a.drawdown));
    set("bot-last",actions[order?.tag] || "尚无委托");
    $("bot-buttons").hidden = ended();
    let note = "按空格播放，可暂停逐步观察。最后两分钟只减仓。";
    if (order) {
      note = (order.signed > 0 ? "买入 " : "卖出 ") + fmt(order.filled) + " / " +
        fmt(Math.abs(order.signed)) + " 手 · " + statusNames[order.status] + " · 限价 " + order.limit;
    }
    if (ended()) {
      note = a.position ? "仍持有 " + fmt(Math.abs(a.position)) + " 手，浮盈未计入已平回合。" :
        (a.traded ? "已平仓，净收益已扣双边手续费。" : "本局未成交。");
      if (state.crowd) note += " 点「行为复盘」查看对照。";
    }
    if (bot.margin_call) note += " 已触发保证金减仓。";
    if (bot.rejected) note += " 拒单 " + fmt(bot.rejected) + " 笔。";
    set("bot-note",note);
  }

  function receiptSamples(examples) {
    // Only an explicitly audited, finished game has these records.
    const details = $("receipts"), select = $("receipt-select");
    details.hidden = !examples?.length;
    if (details.hidden) return;
    const rows = [...examples].sort((a,b) => a.at-b.at);
    const names = {
      chase:["追涨","追跌"], stop:["空头止损","多头止损"], bank:["空头止盈","多头止盈"],
      margin:["空头强平","多头强平"], rotate:["空头减仓","多头减仓"], quote:["试挂买入","试挂卖出"]
    };
    const reason = e => names[e.reason][e.filled > 0 ? 0 : 1];
    select.replaceChildren(...rows.map((e,i) => new Option(clock(e.at,true) + "　" +
      reason(e) + "　账户 " + e.account + (e.player_lots ? "　与玩家成交 " + e.player_lots + " 手" : ""),i)));
    const first = rows.findIndex(e => e.player_lots && e.reason === "stop");
    select.selectedIndex = first < 0 ? 0 : first;
    select.onchange = () => {
      const e = rows[select.selectedIndex];
      const inventory = e.before ? "原持有 " + Math.abs(e.before) + " 手" +
        (e.before > 0 ? "多单" : "空单") + "，成本 " + fmtPrice(e.cost) : "原为空仓";
      const signal = "观察到的 23 秒涨跌为 " + money(e.swing) + " 跳，信号延迟 " + fmt(e.lag/2) + " 秒。";
      set("receipt-detail", inventory + "，决策时最新价 " + e.mark + "。" + signal +
        "本次" + (e.filled > 0 ? "买入" : "卖出") + Math.abs(e.filled) + " 手，均价 " +
        fmtPrice(e.price) + "，其中 " + e.player_lots + " 手与玩家成交。" +
        (e.after ? "剩余 " + Math.abs(e.after) + " 手" + (e.after > 0 ? "多单。" : "空单。") : "已空仓。"));
      $("receipt-locate").onclick = () => {
        $("recap").close();
        chart.locate(e.at);
      };
    };
    select.onchange();
  }

  function review() {
    const {live,idle} = state.crowd;
    set("review-intro", "共 " + fmt(live.accounts) + " 个行为账户，" + fmt(live.active) +
      " 个有成交。下表按行为账户的买卖方向统计。");
    const labels = {chase:"追涨 / 追跌",stop:"亏损止损",bank:"止盈",margin:"保证金强平",
      rotate:"到期减仓",quote:"试挂时成交",passive:"挂单被动成交"};
    $("behavior-rows").innerHTML = Object.entries(labels).map(([key,label]) => {
      const [buy,sell] = live.fills[key], [ib,is] = idle.fills[key];
      const net = (buy-sell) - (ib-is);
      const [directBuy,directSell] = live.against_player[key];
      return '<tr><td class="text">'+label+'</td><td>'+fmt(buy)+'</td><td>'+fmt(sell)+
        '</td><td class="'+direction(net)+'">'+money(net)+'</td><td>'+fmt(directBuy+directSell)+'</td></tr>';
    }).join("");
    set("review-summary", "行为账户合计盯市盈亏为 " + money(live.net_mark) +
      " 点，无玩家盘为 " + money(idle.net_mark) + " 点，差额 " + money(live.net_mark - idle.net_mark) +
      " 点。已扣本局手续费，含未平仓部分。本局 " + fmt(live.positive_mark) +
      " 个账户盯市盈利，仍持仓合计 " + fmt(live.gross_inventory) + " 手（多空绝对值相加）。");
    receiptSamples(live.examples);
    $("recap").showModal();
  }

  function render() {
    const s = state, a = s.account, pos = a.position;
    const initial = s.warm.at(-1)[3];
    const delta = s.last-initial;
    set("scene", [executionNames[scene.execution] || "分组任务", modes[scene.mode],
      scene.crowd ? "韭菜 bot 20%" : "", "种子 " + scene.seed].filter(Boolean).join(" · "));
    operatorPanel();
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
    if (op === "finish") {
      d.querySelector("h2").textContent = "快进到收局？";
      d.querySelector("p").textContent = (state.bot ? "操盘 bot 将继续按原规则交易。" : "你的账户将保持空仓。") +
        "撮合完成后可回看全部行情与成交，无法退回当前时点。";
    }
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
      bot:state.bot,crowd:state.crowd,
    };
    const url = URL.createObjectURL(new Blob([JSON.stringify(info)], {type:"application/json"}));
    const a = document.createElement("a");
    a.href = url;
    const suffix = (scene.crowd ? "-crowd" : "") + (state.bot ? "-" + scene.operator : "");
    a.download = "player-" + scene.code + "-" + scene.seed + "-" + scene.mode + "-" + (scene.execution || "tasks") + suffix + "-" + state.step + ".json";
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
  $("finish").onclick = () => confirmAction("finish");
  $("review").onclick = () => state.crowd ? review() : confirmAction("finish");
  $("retry").onclick = () => confirmAction("reset");
  $("stop").onclick = () => confirmAction("stop");
  $("help").onclick = () => { pause(); $("guide").showModal(); };
  $("new").onclick = () => {
    pause();
    $("code").value = scene.code;
    $("mode").value = scene.mode;
    $("execution").value = scene.execution || "tasks";
    $("execution").disabled = !scene.execution;
    $("crowd").value = scene.crowd ? "on" : "off";
    $("operator").value = scene.operator || "manual";
    $("seed").value = scene.seed;
    $("settings").showModal();
  };
  $("random").onclick = () => { $("seed").value = 1 + Math.floor(Math.random()*2147483647); };
  $("config").onsubmit = e => {
    e.preventDefault();
    $("settings").close();
    manual({op:"new",code:$("code").value,seed:+$("seed").value,mode:$("mode").value,
      execution:$("execution").value, crowd:$("crowd").value === "on", operator:$("operator").value});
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
