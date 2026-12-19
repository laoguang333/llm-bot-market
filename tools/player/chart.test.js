// Run with node --test tools/player/chart.test.js. No DOM or npm packages.
"use strict";

const {test} = require("node:test");
const assert = require("node:assert/strict");
const {aggregate, clock, fillMarkers, indicators} = require("./chart.js");

test("aggregate only traded data, including a single unfinished bar", () => {
  const bars = [[12,19,10,18,70],[18,18,5,7,3],[7,8,7,8,9]];
  assert.deepEqual(aggregate(bars,2), [[12,19,5,7,73],[7,8,7,8,9]]);
  assert.deepEqual(aggregate(bars,180), [[12,19,5,8,82]]);
  assert.deepEqual(aggregate([],6), []);
  assert.deepEqual(bars[0],[12,19,10,18,70]);
});

test("a pause or the warm/live boundary cannot reset the chart indicators", () => {
  const raw = Array.from({length:375}, (_,i) => [100+i,102+i,99+i,101+i,i%17]);
  for (const span of [1,6,30,180]) {
    const warm = indicators(aggregate(raw.slice(0,360),span));
    const live = indicators(aggregate(raw.slice(360),span),warm.seed);
    assert.deepEqual(warm.values.concat(live.values), indicators(aggregate(raw,span)).values);
  }
  assert.deepEqual(indicators([[10,10,10,10,0]]).values,[[0,0,0]]);
});

test("buy and sell markers use actual volume-weighted price and closing slot", () => {
  const points = fillMarkers([
    {at:1,signed:2,price:10},{at:20,signed:3,price:15},
    {at:20,signed:-5,price:9},{at:21,signed:1,price:7},
  ],20);
  assert.deepEqual(points,[[["0",13,5],["20",7,1]],[["0",9,5]]]);
});

test("time is relative to the fork and does not wrap at 24 hours", () => {
  assert.equal(clock(-4680*120),"−78:00:00");
  assert.equal(clock(-20),"−00:00:10");
  assert.equal(clock(1,true),"00:00:00.5");
  assert.equal(clock(480*120),"08:00:00");
});
