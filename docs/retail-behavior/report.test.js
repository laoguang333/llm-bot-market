"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = ["evidence.js", "report.js", "replay.js"]
  .map(file => fs.readFileSync(path.join(__dirname, file), "utf8")).join("\n");
const { study, opening, example, seeds, clock_seeds, receiptIndex, bucket, tradeMarks } = vm.runInNewContext(
  source + "\n;({ ...evidence, receiptIndex, bucket, tradeMarks })",
  { document: { addEventListener() {} } }
);

test("each selected cohort includes all methods, products and real settlements", () => {
  const products = ["p", "v", "l", "pp", "bu"];
  assert.equal(seeds.length, 32);
  assert.equal(new Set([...seeds, ...clock_seeds]).size, seeds.length + clock_seeds.length);
  for (const side of ["on","off"]) {
    const groups = products.map(k => study[k][side]);
    const all = study.all[side].operators;
    assert.equal(Object.keys(all).length, 7);
    for (const [name, r] of Object.entries(all)) {
      for (const key of ["n","lots","flat","positive","rounds","residual","skipped","win"]) {
        assert.equal(r[key], groups.reduce((v, group) => v + group.operators[name][key], 0));
      }
      assert.equal(r.flat + r.residual + r.skipped, r.n);
      assert.ok(Math.abs(r.mean * r.flat - r.pnl.reduce((a,b) => a+b,0)) < 0.1);
      assert.ok(Object.values(r.direct).reduce((a,b) => a+b,0) <= r.lots);
    }
    for (const panel of [study.all[side], ...groups]) {
      const r = panel.operators.ambush;
      assert.ok(Math.abs(r.mean - r.fees - r.double_fees)<0.002);
      assert.equal(panel.direction.fixed.mean, r.mean);
      if (side === "on") {
        const idle = panel.crowd.manual;
        assert.equal(idle.accounts, panel.market.accounts.accounts);
        assert.equal(idle.positive, panel.market.accounts.positive_mark);
        assert.equal(idle.delta, 0);
        for (const acct of Object.values(panel.crowd)) {
          assert.equal(acct.accounts, idle.accounts);
          assert.equal(acct.n, r.n);
          assert.ok(acct.positive <= acct.accounts);
          assert.ok(Math.abs(acct.net-idle.net-acct.delta) < 0.002);
          assert.ok(Math.abs(acct.net*acct.n/acct.accounts-acct.per_account) < 0.001);
        }
      } else {
        assert.equal(panel.crowd, null);
      }
      for (const t of [panel.direction, panel.reserve]) {
        assert.equal(t.random.n, t.fixed.n);
        assert.ok(t.interaction.n <= t.n && t.n <= t.fixed.n);
        if (t.n === t.fixed.n) assert.ok(Math.abs(t.fixed.mean-t.random.mean-t.mean)<0.002);
      }
      for (const s of Object.values(panel.stress)) {
        assert.equal(s.n, s.flat+s.skipped+s.residual);
      }
      assert.equal(panel.blocks.n, r.n);
      assert.ok(Math.abs(panel.blocks.net.reduce((a,b) => a+b,0) - r.mean) < 0.004);
      for (const t of Object.values(panel.paired)) {
        assert.ok(t.flat <= t.n);
        const { long, short } = t.sides;
        assert.equal(long.n+short.n, t.flat);
        assert.ok(Math.abs((long.n*long.mean + short.n*short.mean) / t.flat - t.means.delta)<0.002);
        assert.ok(t.win + t.tie <= t.flat);
        assert.ok(Math.abs(t.means.test - t.means.quiet - t.means.delta) < 0.002);
      }
    }
  }
  for (const {on,off} of Object.values(study)) {
    for (const name of ["direction", "reserve"]) {
      const a = on[name], b = off[name];
      assert.deepEqual(a.interaction, b.interaction);
      if (a.n === b.n && a.n === a.interaction.n) {
        assert.ok(Math.abs(a.mean - b.mean - a.interaction.mean) < 0.002);
      }
    }
  }
  assert.equal(opening.handover.n, opening.transfer.n);
  assert.ok(Math.abs(opening.full.mean - opening.transfer.mean + opening.handover.mean) < 0.002);
});

test("clocked probes are balanced, paired and reproduced using completed public bars", () => {
  for (const [code, variants] of Object.entries(study)) {
    for (const panel of Object.values(variants)) {
      const products = code === "all" ? 5 : 1;
      for (const mode of Object.values(panel.clock)) {
        assert.equal(mode.points.length, 12);
        const {buy, sell} = mode.late_sides;
        const late = mode.points.find(p => p.sec === 50);
        assert.equal(buy.n, sell.n);
        assert.equal(buy.n + sell.n, late.n);
        assert.equal(buy.flat + sell.flat, late.flat);
        assert.ok(Math.abs((buy.impact+sell.impact)/2 - late.impact)<0.002);
        for (const [j,p] of mode.points.entries()) {
          assert.equal(p.sec, j*5);
          assert.equal(p.n, products * clock_seeds.length * 12 * 2);
          assert.equal(p.flat + p.residual + p.none, p.n);
          assert.ok(p.won <= p.flat && p.qty <= 500);
        }
      }
      for (const [j,p] of panel.alignment.aligned.points.entries()) {
        assert.deepEqual(p, panel.clock.normal.points[2*j]);
      }
      for (const [lots, row] of Object.entries(panel.sizes)) {
        assert.equal(row.points.length,3);
        assert.ok(row.full <= row.points[0].n);
        for (const p of row.points) assert.ok(p.qty <= Number(lots));
      }
      for (const mode of Object.values(panel.natural)) {
        assert.equal(mode.all.n, products * clock_seeds.length * 456 * 120);
        assert.equal(mode.after.length, 6);
        assert.ok(mode.all.abs >= 0);
      }
    }
  }
});

test("example prints are inside the correct candle and reproduce every fee and point", () => {
  const { bars, idle, trades, account } = example;
  assert.equal(bars.length, 480 * 6);
  assert.equal(idle.length, bars.length);
  let cash = 0, total = 0, end = 0;
  for (const t of trades) {
    let pos = 0, fees = 0, net = 0;
    assert.ok(t.start > end);
    assert.equal(t.start, t.events[0][0]);
    assert.equal(t.end, t.events.at(-1)[0]);
    end = t.end;
    for (const [at, price, signed] of t.events) {
      const [,h,l,,volume] = bars[bucket(at)];
      assert.ok(l <= price && price <= h && volume >= Math.abs(signed));
      pos += signed;
      fees += Math.abs(signed) / 2;
      net -= signed * price;
    }
    for (const side of [1,-1]) {
      assert.equal(tradeMarks(t, side).reduce((v,m) => v+m.value[2],0), fees);
    }
    assert.equal(pos,0);
    assert.equal(net-fees,t.net);
    assert.equal(fees,t.fees);
    total += fees;
    cash += t.net;
  }
  assert.equal(total,account.fees);
  assert.equal(cash,account.net);
  assert.equal(account.position,0);
  for (const e of example.examples) {
    assert.equal(e.before+e.filled,e.after);
    const idx = receiptIndex(e);
    if (!e.player_lots) {
      assert.equal(idx,-1);
      continue;
    }
    assert.ok(idx >= 0);
    const lots = trades[idx].events.filter(([at,,qty,passive]) =>
      at === e.at && passive && qty*e.filled < 0).reduce((v,f) => v+Math.abs(f[2]),0);
    assert.ok(e.player_lots <= lots);
  }
});
