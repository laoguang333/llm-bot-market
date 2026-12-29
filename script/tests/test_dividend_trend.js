// Exercise the actual standalone report and render its linked workbench panels in ECharts.
const { vm, assert, html, ctx, ids, charts, events, WaveBoard, checkTape } = require("./wave_harness.js")(
  process.argv[2],
);
for (const id of ["pace", "tail", "pressure", "filter", "guide", "metric"]) {
  const input = html.match(new RegExp('<select id="' + id + '"[^>]*>([\\s\\S]*?)</select>'))[1];
  ids[id].replaceChildren(...[...input.matchAll(/<option value="(\w+)"/g)].map((m) => ({ value: m[1] })));
}
const load = WaveBoard.load;
let selected, active;
WaveBoard.load = (r, a) => {
  selected = r;
  active = a;
};
vm.runInContext(html.match(/<script id="trend">([\s\S]*?)<\/script>/)[1], ctx);
const { cases, key } = vm.runInContext("({cases,key})", ctx);
assert(cases.length);
for (const metric of ids.metric.options) {
  const old = selected;
  ids.metric.value = metric.value;
  ids.metric.onchange();
  assert.equal(selected, old);
  assert.equal((ids.overview.innerHTML.match(/<button /g) || []).length, 4);
  assert.doesNotMatch(ids.overview.innerHTML, /NaN|undefined|Infinity/);
  const counts = [...ids.overview.innerHTML.matchAll(/<\/i>(\d+) \/ (\d+)/g)];
  let j = 0;
  for (const kind of ids.kind.options) {
    const sub = cases.filter((r) => r.n === +ids.pop.value && r.kind === kind.value);
    for (const dir of ["with", "against"]) {
      const [, actual, total] = counts[j++];
      assert.equal(+total, sub.length);
      assert.equal(+actual, sub.filter((r) => r.results["large-pause"][dir][metric.value]).length);
    }
  }
}
ids.overview.onclick({ target: { closest: () => ({ value: "shortDown" }) } });
assert.equal(ids.kind.value, "shortDown");
assert.equal(ids.filter.value, "all");
let views = 0;
for (const pop of ids.pop.options)
  for (const kind of ids.kind.options) {
    ids.pop.value = pop.value;
    ids.pop.onchange();
    ids.kind.value = kind.value;
    ids.kind.onchange();
    const filter = kind.value.startsWith("long") ? ids.tail : ids.pressure;
    for (const size of ids.size.options)
      for (const pace of ids.pace.options)
        for (const tail of filter.options) {
          ids.size.value = size.value;
          ids.pace.value = pace.value;
          filter.value = tail.value;
          filter.onchange();
          const totals = ids.totals.innerHTML;
          const reading = ids.reading.textContent;
          assert.doesNotMatch(totals, /NaN|undefined|Infinity/);
          for (const f of ids.filter.options) {
            ids.filter.value = f.value;
            ids.filter.onchange();
            assert.equal(ids.totals.innerHTML, totals);
            assert.equal(ids.reading.textContent, reading);
            if (!selected) {
              assert(ids.caseLink.hidden && ids.ledger.hidden && ids.prev.disabled && ids.next.disabled);
              continue;
            }
            assert.equal(selected.kind, kind.value);
            assert.match(reading, /次逆势尝试/);
            assert.equal(active.d, selected.trend);
            assert.equal(active.q, selected.n * (size.value === "large" ? 4.5 : 2.25));
            if (!ids.next.disabled) {
              const prev = selected;
              ids.next.onclick();
              assert.notEqual(selected, prev);
              ids.prev.onclick();
              assert.equal(selected, prev);
            }
            assert.doesNotMatch(
              ids.account.innerHTML + ids.individual.innerHTML + ids.trade.textContent,
              /undefined|NaN|Infinity/,
            );
            views++;
          }
        }
  }
for (const r of cases) {
  assert.equal(Object.keys(r.results).length, 4);
  for (const [mode, arms] of Object.entries(r.results)) {
    const q = r.n * (mode.startsWith("large") ? 4.5 : 2.25);
    const s = mode.endsWith("pause") ? 500 : 0;
    for (const d of [1, -1]) {
      const a = arms[d === r.trend ? "with" : "against"];
      checkTape(r, { q, s, d }, 600);
      assert(a.qty >= 0 && a.qty <= q);
      assert(a.qty60 <= q / 2 && a.qty60 >= 0 && a.qty60 <= a.qty);
      assert(Math.abs(a.late - r.base[2] * d - a.delta_late) < 0.00003);
      assert.equal(a.both, Number(a.smooth && a.half));
    }
  }
}
async function smoke() {
  for (const r of [cases[0], cases.at(-1)]) {
    ctx.location.hash = "#" + key(r) + "-small-fixed";
    events.hashchange();
    assert.equal(selected, r);
    assert.equal(ids.caseLink.href, ctx.location.hash);
    assert.equal(active.s, 0);
    ids.size.value = "large";
    ids.size.onchange();
    ids.pace.value = "pause";
    ids.pace.onchange();
    assert.equal(selected, r);
    await load(r, active, 600);
    assert.equal(charts.length, 3, ids.loadstatus.textContent);
    assert.doesNotMatch(ids.loadstatus.textContent, /无法/);
    assert.match(ids.spread.textContent, /顺势.*逆势/);
    assert.equal(ids.clock.value, 720);
    ids.periods.onclick({ target: { value: "10" } });
    ids.jumpStart.onclick();
    const opt = () => charts.map((c) => c.getOption());
    const first = opt();
    const guides = () => opt().map((c) => c.series[0].markLine.data.filter((m) => "yAxis" in m));
    assert(guides().every((marks) => !marks.length));
    assert.equal(+first[0].xAxis[0].data.at(-1), r.at);
    for (const c of first.slice(1)) assert.deepEqual(c.series[0].data, first[0].series[0].data);
    ids.jumpHalf.onclick();
    assert.equal(ids.clock.value, 60);
    assert(guides().every((marks) => !marks.length));
    ids.jumpStop.onclick();
    assert.equal(ids.clock.value, 120);
    for (const way of ["against", "with", "none", "against"]) {
      ids.guide.value = way;
      ids.guide.onchange();
      const level = active.levels[way];
      for (const marks of guides()) {
        assert.equal(marks.length, level ? 1 : 0);
        if (level) assert.equal(marks[0].yAxis, level.price);
      }
    }
    ids.whole.onclick();
    assert.equal(ids.clock.value, 900);
    ids.ma.onclick();
    ids.macd.onclick();
    ids.volume.onclick();
    for (const width of [10, 60, 360]) {
      ids.periods.onclick({ target: { value: String(width) } });
      const options = opt();
      for (const c of options.slice(1)) {
        assert.deepEqual(options[0].xAxis[0].data, c.xAxis[0].data);
        for (let i = 0; i < 3; i++)
          for (const limit of ["min", "max"]) {
            assert(Number.isFinite(c.yAxis[i][limit]));
            assert.equal(c.yAxis[i][limit], options[0].yAxis[i][limit]);
          }
      }
      for (const c of charts) {
        const svg = c.renderToSVGString();
        assert.match(svg, /MACD/);
        assert.match(svg, /开始|操作段/);
        assert.doesNotMatch(svg, /NaN|Infinity/);
      }
    }
    ids.ma.onclick();
    ids.macd.onclick();
    ids.volume.onclick();
  }
  await load(null);
  assert(ids.paired.hidden);
  console.log(
    "Verified",
    views,
    "nonempty filter states,",
    cases.length,
    "matched starts,",
    cases.length * 8,
    "arms and all three charts.",
  );
}
smoke()
  .catch((e) => {
    console.error(e);
    process.exitCode = 1;
  })
  .finally(() => charts.forEach((c) => c.dispose()));
