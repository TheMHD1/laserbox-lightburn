#!/usr/bin/env node
/* Run with node tests/check_offcuts.js. No image, server or device needed. */
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const file = require.resolve("../laserbox/connect/web/offcuts.js");
const api = require(file);
const {suggest,verify} = api;
assert.equal(globalThis.LaserboxOffcuts,api);
const browser = {};
vm.runInNewContext(fs.readFileSync(file,"utf8"),browser);

const rect = (l,t,r,b) => [[l,t],[r,t],[r,b],[l,b]];
const stock = {allowed:rect(0,0,490,290),width:60,height:20,margin:5};
const expected = {ok:true,center:[245,145],bounds:[215,135,275,155],
                  padded:[210,130,280,160],margin:5};
assert.deepEqual(suggest(stock),expected);
assert.deepEqual(verify(stock,[245,145]),expected);
assert.deepEqual(JSON.parse(JSON.stringify(browser.LaserboxOffcuts.suggest(stock))),expected);
assert.deepEqual(suggest({...stock,allowed:stock.allowed.slice().reverse()}),expected);

function refused(r) {
  assert.equal(r.ok,false);
  assert.equal(typeof r.reason,"string");
  assert.ok(r.reason.length);
  assert.equal("center" in r,false);
}

for (const bad of [
  {width:0},{height:-1},{width:Infinity},{height:NaN},{height:"20"},
  {margin:undefined},{margin:null},{margin:-1},{margin:Infinity},{margin:NaN},
  {width:480},{height:280},{allowed:[]},{allowed:null},{allowed:new Array(3)},
  {allowed:Array(49).fill([1,1])},{allowed:[[1,1],[100,1],[10,Infinity]]},
  {allowed:[[-1,0],[100,0],[100,100]]},{allowed:[[0,0],[100,0],[100,291]]},
  {allowed:[[0,0],[100,0],[100,100,0]]},{allowed:[[0,0],[100,100],[200,200]]},
  {allowed:[...stock.allowed,[0,0]]},{allowed:[[0,0],[250,0],[250,0],[200,120],[0,120]]},
  {allowed:[[0,0],[200,0],[100,0],[200,120],[0,120]]}, // adjacent overlap
  {allowed:[[0,0],[200,120],[0,120],[200,0]]},          // bow tie
  {allowed:[[0,0],[200,0],[200,120],[100,0],[0,120]]},  // non-adjacent touch
  {allowed:[[0,0],[200,0],[200,120],[180,0],[90,0],[0,120]]},
  {excluded:null},{excluded:new Array(2)},{excluded:Array(49).fill([0,0,1,1])},
  ...[[1,1,1,20],[1,1,21,1],[20,1,10,20],[1,1,20,NaN],[1,1,491,12],
      [0,0,20,300],[-1,1,2,2],[1,2,3],[1,2,3,4,5],[1,2,"3",4]].map(box=>({excluded:[box]}))
]) {
  refused(suggest({...stock,...bad}));
  refused(verify({...stock,...bad},[245,145]));
}
refused(suggest(null));
refused(verify(undefined,[1,2]));
for (const p of [null,undefined,[100],[100,100,0],["100",100],[NaN,100],[100,Infinity],
                 [-1,100],[100,300],[35,145],[245,275],[35+1e-9,145]]) refused(verify(stock,p));
assert.ok(verify(stock,[35.01,15.01]).ok);
assert.ok(suggest({...stock,allowed:[[0,0],[200,0],[490,0],[490,290],[0,290]]}).ok);

// A narrow notch passes the four corners and centre. A corner-only test
// would also miss a tiny excluded island or a thin barrier across the box.
const notch = {...stock,allowed:[[0,0],[230,0],[230,150],[230.001,150],
                                 [230.001,0],[490,0],[490,290],[0,290]]};
refused(verify(notch,[245,145]));
assert.ok(verify(notch,suggest(notch).center).ok);
for (const box of [[228,140,228.01,140.01],[228,0,228.001,290],
                   [280,160,282,162],[0,130,210,160],[210,130,280,160]])
  refused(verify({...stock,excluded:[box]},[245,145]));
assert.ok(verify({...stock,excluded:[[280.001,160,282,162]]},[245,145]).ok);
refused(suggest({...stock,excluded:[[0,0,245,290],[240,0,490,290]]}));
const triangle = {allowed:[[0,0],[100,0],[0,100]],width:20,height:20,margin:0};
refused(verify(triangle,[40,40])); // one corner tangent to the sloping edge
refused(verify(triangle,[45,45]));
refused(verify(triangle,[85,85])); // outside, even though no edges intersect
assert.ok(verify(triangle,[39.99,40]).ok);
assert.ok(verify({...triangle,margin:14.9},suggest(triangle).center).ok);
refused(suggest({...triangle,margin:15}));

// A single grid point survives within a 0.02 × 0.02 mm centre range.
// Moving the slot off-grid must abstain, without rounding through an edge.
const slot = x => ({...stock,width:10,height:10,margin:.5,
  excluded:[[0,0,x-5.51,290],[x+5.51,0,490,290],[0,0,490,30.99],[0,42.01,490,290]]});
assert.deepEqual(suggest(slot(140.1)).center,[140.1,36.5]);
refused(suggest(slot(140.15)));
assert.ok(verify(slot(140.15),[140.15,36.5]).ok);
const barrier = {...stock,excluded:[[125,0,126,290]]};
assert.ok(suggest(barrier).center[0] > 126, "prefer the more spacious side");

// Independent oracle for small fixtures. Clip each boundary segment against
// the padded box and use winding number for an interior point. Enumerate
// every grid centre and compare the largest achievable extra padding.
function fits(g,x,y,extra) {
  const w=g.width/2+g.margin+extra+1e-7, h=g.height/2+g.margin+extra+1e-7;
  for (const [l,t,r,b] of g.excluded)
    if (!(x+w < l || x-w > r || y+h < t || y-h > b)) return false;
  let winding = 0;
  for (let i=0; i<g.allowed.length; ++i) {
    const [u,v] = g.allowed[i], [a,b] = g.allowed[(i+1)%g.allowed.length];
    let lo=0, hi=1;
    for (const [d,p,q] of [[a-u,x-w-u,x+w-u],[b-v,y-h-v,y+h-v]]) {
      if (!d) {
        if (p > 0 || q < 0) hi=-1;
      } else {
        lo=Math.max(lo,(d>0?p:q)/d);
        hi=Math.min(hi,(d>0?q:p)/d);
      }
    }
    if (lo <= hi) return false;
    if (v <= y && b > y && u+(y-v)*(a-u)/(b-v) > x) ++winding;
    if (b <= y && v > y && u+(y-v)*(a-u)/(b-v) > x) --winding;
  }
  return winding !== 0;
}
let seed = 351, successes = 0;
const rand = () => ((seed=Math.imul(seed,1664525)+1013904223>>>0)/2**32);
for (let k=0; k<100; ++k) {
  const n = 3+Math.floor(10*rand());
  const allowed = Array.from({length:n},(_,i)=>{
    const r = .4+1.55*rand(), a = 2*Math.PI*i/n;
    return [2+r*Math.cos(a),2+r*Math.sin(a)];
  });
  if (k%2) allowed.reverse();
  const excluded = Array.from({length:k%4},()=>{
    const x = 3*rand(), y = 3*rand();
    return [x,y,x+rand(),y+rand()];
  });
  const g = {allowed,excluded,width:.05+1.3*rand(),height:.05+1.3*rand(),margin:.24*rand()};
  const before = JSON.stringify(g);
  const candidate = suggest(g);
  assert.deepEqual(suggest(g),candidate);
  assert.equal(JSON.stringify(g),before);
  let best = -1;
  for (let i=1; i<40; ++i) for (let j=1; j<40; ++j)
    while (fits(g,i/10,j/10,(best+1)/10)) ++best;
  assert.equal(candidate.ok,best >= 0,"fixture "+k);
  if (candidate.ok) {
    ++successes;
    assert.deepEqual(verify(g,candidate.center),candidate);
    assert.ok(candidate.center.every(z=>Number.isInteger(z*10)));
    assert.ok(fits(g,...candidate.center,best/10),"extra padding in fixture "+k);
  } else refused(candidate);
}
assert.ok(successes > 0 && successes < 100);

// Exercise both size limits and many overlapping intervals.
const ring = Array.from({length:48},(_,i)=>[245+244*Math.cos(i*Math.PI/24),145+144*Math.sin(i*Math.PI/24)]);
const walls = Array.from({length:48},(_,i)=>[10*i,0,10*i+20,290]);
refused(suggest({...stock,width:1,height:1,margin:0,allowed:ring,excluded:walls}));
console.log("Offcut geometry checks passed. Exhaustive search agreed on 100 fixtures ("+
            successes+" placements, "+(100-successes)+" abstentions).");

// An exact half-step between two equally good centres rounds to the
// larger grid coordinate, even when 5*(277.2+282.9) rounds below 2800.5.
for (const [x,y] of [[2,7.2],[482,277.2]]) {
  const tied = {allowed:rect(x,y,x+5.7,y+5.7),width:1,height:1,margin:0};
  assert.deepEqual(suggest(tied).center,[Math.round(x*10+29)/10,Math.round(y*10+29)/10]);
}

// A second oracle uses exact integer arithmetic on decimal fixtures. Its
// 10^-8 mm ticks resolve either side of the 10^-7 mm numerical guard.
// Check explicit segment intersections against all four sides, then count
// winding at the upper left corner rather than the drawing centre.
const ticks = mm => BigInt(Math.round(1e8*mm));
function turn([x,y],[u,v],[a,b]) {
  const det = (u-x)*(b-y)-(v-y)*(a-x);
  return det > 0n ? 1 : det < 0n ? -1 : 0;
}
const between = (a,b,c) => (a <= c && c <= b) || (b <= c && c <= a);
const on = (p,q,v) => between(p[0],q[0],v[0]) && between(p[1],q[1],v[1]);
function meets(a,b,c,d) {
  const p=turn(a,b,c), q=turn(a,b,d), r=turn(c,d,a), s=turn(c,d,b);
  return (p*q < 0 && r*s < 0) || (!p && on(a,b,c)) || (!q && on(a,b,d)) ||
         (!r && on(c,d,a)) || (!s && on(c,d,b));
}
function exactOracle(g) {
  const poly = g.allowed.map(p=>p.map(ticks)), boxes = g.excluded.map(p=>p.map(ticks));
  assert.equal(ticks(g.width)%2n,0n);
  assert.equal(ticks(g.height)%2n,0n);
  const w = ticks(g.width)/2n + ticks(g.margin)+10n;
  const h = ticks(g.height)/2n + ticks(g.margin)+10n;
  return (x,y,extra=0) => {
    const u=ticks(x), v=ticks(y), e=ticks(extra);
    const left=u-w-e, top=v-h-e, right=u+w+e, bottom=v+h+e;
    for (const [l,t,r,b] of boxes)
      if (left <= r && top <= b && right >= l && bottom >= t) return false;
    const box = rect(left,top,right,bottom);
    let winding = 0;
    for (let i=0; i<poly.length; ++i) {
      const a = poly[i], b = poly[(i+1)%poly.length];
      if (on(box[0],box[2],a)) return false;
      for (let j=0; j<4; ++j) if (meets(a,b,box[j],box[(j+1)%4])) return false;
      if (a[1] <= top && b[1] > top && turn(a,b,box[0]) > 0) ++winding;
      if (a[1] > top && b[1] <= top && turn(a,b,box[0]) < 0) --winding;
    }
    return winding !== 0;
  };
}

let grids = 0, manual = 0, placements = 0;
function adversarial(name,allowed,excluded=[],width=1,height=1,margin=0,probes=[]) {
  // These first two barriers rule out every grid centre outside the final
  // 4 × 4 mm. This permits exhaustive checks even on 490 mm long edges.
  const g = {allowed,excluded:[[0,0,486,290],[0,0,490,286],...excluded],width,height,margin};
  const oracle = exactOracle(g);
  function check(x,y) {
    const actual = verify(g,[x,y]);
    assert.equal(actual.ok,oracle(x,y),name+" manual "+[x,y]);
    if (actual.ok) assert.deepEqual(actual.center,[x,y]);
    ++manual;
  }
  for (const p of probes) check(...p);
  let best=-1;
  for (let i=4861; i<4900; ++i) for (let j=2861; j<2900; ++j) {
    check(i/10,j/10);
    while (oracle(i/10,j/10,(best+1)/10)) ++best;
  }
  const result = suggest(g);
  assert.equal(result.ok,best>=0,name+" suggestion");
  if (result.ok) {
    assert.ok(result.center.every(n=>Number.isInteger(n*10)));
    assert.ok(oracle(...result.center,best/10),name+" padding");
    assert.deepEqual(result,verify(g,result.center));
    ++placements;
  }
  assert.deepEqual(suggest({...g,allowed:[...allowed].reverse(),excluded:g.excluded.slice().reverse()}),
                   result,name+" reversed");
  ++grids;
}

const shifts = [-1e-7,0,1e-8,9e-8,1e-7,1.1e-7,2e-7];
const diagonal = [[0,0],[490,0],[490,286],[486,290],[0,290]];
adversarial("corner",diagonal,[],1,1,0,shifts.map(d=>[487.5-d,287.5-d]));
adversarial("shallow",[[0,0],[490,0],[490,287],[0,289.45]],[],1,1,0,
            shifts.map(d=>[487.5-d,286.51-d]));
adversarial("steep",[[0,0],[489.45,0],[488,290],[0,290]],[],1,1,0,
            shifts.map(d=>[487.51-d,287.5-d]));
adversarial("slit",[[0,0],[486.9998,0],[488,287],[488.0001,287],[489,0],[490,0],[490,290],[0,290]],
            [],.8,.8,.1,shifts.map(d=>[488,287.5+d]));
adversarial("bays",[[0,0],[490,0],[490,290],[489.4,290],[488.9,287.3],[488.4,290],
                    [487.9,290],[487.5,288.6],[487,290],[0,290]],
            [[486.1,286,487.1,287.1],[486.8,286.1,487.9,286.6]],.7,.5,.05);
adversarial("islands",stock.allowed,[[488,286,488.001,289.5],[487.95,287,488.1,289]],
            1,1,0,shifts.map(d=>[487.5-d,286.6]));
for (const d of shifts) {
  const limits = [[0,0,486.97,290],[0,0,490,286.97]];
  adversarial("diagonal tie "+d,diagonal,limits,1-2*d,1-2*d);
  adversarial("exclusion tie "+d,stock.allowed,
              [...limits,[488+d,0,490,290],[0,288+d,490,290]]);
}
console.log("Exact integer checks passed for "+manual+" manual centres and "+grids+
            " adversarial grids ("+placements+" placements, "+(grids-placements)+" abstentions).");
