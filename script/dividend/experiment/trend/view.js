const $ = (id) => document.getElementById(id);
const kinds = { longDown: "长跌", shortDown: "短跌", longUp: "长涨", shortUp: "短涨" };
const options = (id, items) =>
  $(id).replaceChildren(...items.map(([key, label]) => new Option(label, String(key))));
const format = (v, k = 2) => (v > 0 ? "+" : "") + v.toFixed(k);
const pct = (v) => format(v) + "%";
const ratio = (v) => (100 * v).toFixed(1) + "%";
const yn = (x) => (x ? "是" : "否");
const key = (r) => r.seed + "-S" + (r.stock + 1) + "-T" + r.at;
const mode = () => $("size").value + "-" + $("pace").value;
const cap = () => +$("pop").value * ($("size").value === "large" ? 4.5 : 2.25);
const results = (r) => r.results[mode()];
const label = (d, withTrend) => (withTrend ? "顺势" : "逆势") + (d > 0 ? "拉升" : "打压");
const line = (values, em = -1) =>
  "<tr>" +
  values.map((v, i) => "<td" + (i === em ? ' class="em"' : "") + ">" + v + "</td>").join("") +
  "</tr>";
const avg = (rows, fn) => rows.reduce((a, r) => a + fn(r), 0) / rows.length;
const both = [
  ["with", 1],
  ["against", -1],
];
let group = [],
  visible = [],
  chosen = null;

function sizes() {
  const prev = $("size").value;
  const n = +$("pop").value;
  options("size", [
    ["large", n * 4.5 + " 股"],
    ["small", n * 2.25 + " 股"],
  ]);
  if (prev) $("size").value = prev;
}

function overview() {
  const metric = $("metric").value;
  $("overview").innerHTML = Object.entries(kinds)
    .map(([k, name]) => {
      const sample = cases.filter((r) => r.n === +$("pop").value && r.kind === k);
      const bars = both
        .map(([way, dir]) => {
          const count = sample.filter((r) => results(r)[way][metric]).length;
          const width = sample.length ? ratio(count / sample.length) : "0%";
          return (
            "<span>" + (dir === 1 ? "顺势" : "逆势") +
            '<i><em style="width:' + width + '"></em></i>' + count + " / " + sample.length + "</span>"
          );
        })
        .join("");
      return (
        '<button value="' + k + '" aria-pressed="' + (k === $("kind").value) +
        '"><b>' + name + "</b>" + bars + "</button>"
      );
    })
    .join("");
}

function summarize() {
  overview();
  const k = $("kind").value;
  const long = k.startsWith("long");
  $("tailLabel").hidden = !long;
  $("pressureLabel").hidden = long;
  const field = long ? "tail" : "pressure";
  const selected = $(field).value;
  group = cases.filter(
    (r) =>
      r.n === +$("pop").value &&
      r.kind === k &&
      (selected === "all" || selected === r[field] || (long && selected === r.phase)),
  );
  const condition = long
    ? "此前 1,080 tick 至少走出 4%，三个时段同向。"
    : "此前 1,080 tick 净涨跌不到 2.5%，近 120 tick 至少走出 2%。主动成交探索项按近 120 tick 的股数统计。";
  $("rule").textContent =
    condition +
    " 共 " +
    group.length +
    " 个起点，来自 " +
    new Set(group.map((r) => r.seed)).size +
    " 个开局。";
  $("totals").replaceChildren();
  $("reading").textContent = "";
  if (!group.length) return;
  const count = (field) => group.filter((r) => results(r).against[field]).length;
  const held = count("both");
  $("reading").textContent =
    group.length +
    " 次逆势尝试中，" +
    (held
      ? held + " 次流畅且守半，其中 " + count("natural_half") + " 次原局也达到相同的半程价位。"
      : "没有一次既流畅又守半。") +
    "另按扭转方向计算，符合条件的有 " +
    count("turn") +
    " 次。";
  const base = (j) => pct(avg(group, (r) => r.base[j]));
  $("totals").innerHTML =
    line(["原局", "—", "—", base(0), base(2), "—", "—", "—", "—", "—", "—"]) +
    both
      .map(([way, dir]) => {
        const d = group[0].trend * dir;
        const m = (k) => avg(group, (r) => results(r)[way][k]);
        return line(
          [
            label(d, dir > 0),
            m("qty").toFixed(0),
            ratio(m("smooth")),
            pct(d * m("stop")),
            pct(d * m("late")),
            format(d * m("delta_late")),
            ratio(m("both")),
            ratio(m("continuous600")),
            ratio(m("carry")),
            ratio(m("turn")),
            format(m("excess"), 0),
          ],
          6,
        );
      })
      .join("");
}

function filter(row) {
  const { with: f, against: a } = results(row);
  return {
    all: true,
    turn: a.turn,
    holds: a.both,
    fades: a.smooth && !a.half,
    failed: !a.smooth,
    natural: a.natural_half,
    with: f.both && !a.both,
  }[$("filter").value];
}

function populate(preferred = chosen) {
  visible = group.filter(filter);
  options(
    "which",
    visible.map((r, i) => [
      key(r),
      i + 1 + " / " + visible.length + "　" + r.seed + " · S" + (r.stock + 1) + " · T" + r.at,
    ]),
  );
  if (preferred && visible.includes(preferred)) $("which").value = key(preferred);
  $("which").disabled = !visible.length;
  show();
}

function show() {
  const i = $("which").selectedIndex;
  const r = visible[i];
  chosen = r || null;
  $("prev").disabled = i <= 0;
  $("next").disabled = i < 0 || i + 1 >= visible.length;
  $("ledger").hidden = $("trade").hidden = $("caseLink").hidden = !r;
  if (!r) {
    $("context").textContent = "此条件下没有样本。可将逐例筛选改回全部尝试。";
    WaveBoard.load(null);
    return;
  }
  $("caseLink").href = "#" + key(r) + "-" + mode();
  $("context").textContent =
    "起价 " +
    price(r.price) +
    " 元　此前 1,080 tick " +
    pct(r.ret * 100) +
    "　最近 120 tick " +
    pct(r.recent * 100) +
    "，成交 " +
    number(r.volume) +
    " 股，主动买入占 " +
    ratio(r.prior_buy) +
    (r.kind.startsWith("long") ? "　" + (r.tail === "fast" ? "原趋势仍快" : "原趋势放慢或回头") : "");
  const arms = results(r);
  $("individual").innerHTML =
    line(["原局", "—", pct(r.middle), "—", "—", "—", ...r.base.map(pct), "—", "—", "—"]) +
    both
      .map(([way, dir]) => {
        const a = arms[way],
          d = r.trend * dir;
        return line(
          [
            label(d, dir > 0),
            number(a.qty60),
            pct(d * a.mid60),
            number(a.qty),
            a.steps + " / 12",
            yn(a.smooth),
            pct(d * a.stop),
            pct(d * a.early),
            pct(d * a.late),
            format(d * a.delta_late),
            yn(a.half),
            yn(a.turn),
          ],
          9,
        );
      })
      .join("");
  $("account").innerHTML = both
    .map(([way, dir]) => {
      const a = arms[way],
        d = r.trend * dir;
      return line([
        label(d, dir > 0),
        number(a.exit_qty),
        format(a.net, 0),
        a.fees.toFixed(2),
        format(a.cash),
        format(a.absolute),
        format(a.excess),
      ]);
    })
    .join("");
  $("trade").textContent =
    "金额单位为元。停手后首 120 tick 原账户主动买量减主动卖量，原局 " +
    format(r.trend * arms.with.base_flow, 0) +
    " 股，顺势 " +
    format(r.trend * arms.with.flow, 0) +
    " 股，逆势 " +
    format(-r.trend * arms.against.flow, 0) +
    " 股。";
  const levels = {};
  for (const [way, dir] of both) {
    if (arms[way].stop < 2) continue;
    levels[way] = {
      name: dir === 1 ? "顺势" : "逆势",
      price: (r.price / 100) * (1 + (r.trend * dir * arms[way].stop) / 200),
    };
  }
  WaveBoard.load(r, { d: r.trend, q: cap(), s: $("pace").value === "pause" ? 500 : 0, levels }, 600);
}

function start() {
  const hash = location.hash.slice(1);
  const target = hash ? cases.find((r) => hash.startsWith(key(r) + "-")) : null;
  if (target) {
    $("pop").value = String(target.n);
    $("kind").value = target.kind;
    $("pressure").value = $("tail").value = $("filter").value = "all";
  }
  sizes();
  if (target) {
    const plan = hash.slice(key(target).length + 1);
    if (Object.hasOwn(target.results, plan)) {
      const [size, pace] = plan.split("-");
      $("size").value = size;
      $("pace").value = pace;
    }
  }
  summarize();
  populate(target);
}
options(
  "pop",
  [...new Set(cases.map((r) => r.n))].sort((a, b) => b - a).map((n) => [n, n + " 户"]),
);
options("kind", Object.entries(kinds));
$("metric").onchange = overview;
$("overview").onclick = (e) => {
  const button = e.target.closest("button");
  if (!button) return;
  $("kind").value = button.value;
  $("pressure").value = $("tail").value = $("filter").value = "all";
  summarize();
  populate();
};
$("pop").onchange = () => {
  sizes();
  summarize();
  populate();
};
for (const id of ["size", "kind", "pace", "tail", "pressure"])
  $(id).onchange = () => {
    summarize();
    populate();
  };
$("filter").onchange = () => populate();
$("which").onchange = show;
for (const [id, dir] of [
  ["prev", -1],
  ["next", 1],
])
  $(id).onclick = () => {
    $("which").selectedIndex += dir;
    show();
  };
window.addEventListener("hashchange", start);
start();
