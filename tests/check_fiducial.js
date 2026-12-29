#!/usr/bin/env node
/* Run with node tests/check_fiducial.js. Generated paper patterns only. */
"use strict";
const assert = require("node:assert/strict");
require("../laserbox/connect/web/fiducial.js");
const {snap} = globalThis.LaserboxFiducial;

const W = 128, H = 128;
const pt = 25.4 / 72;
const marker = {x:61.26,y:65.74,sx:4.7,sy:4.1,angle:.14,shear:.10,square:true};

// Inverse local camera projection, with perspective, shear and radial distortion.
// Dimensions and point weights match laserbox/tools/make_camera_target.py.
function shape(m) {
  const c = Math.cos(m.angle), s = Math.sin(m.angle);
  return (x,y) => {
    const dx = x-m.x, dy = y-m.y;
    const w = 1 + (dx*dx+dy*dy)*.000006 + dx*.0005 - dy*.0003;
    const v = (-s*dx+c*dy)*w/m.sy, u = (c*dx+s*dy)*w/m.sx - v*m.shear;
    const r = Math.hypot(u,v), extent = Math.max(Math.abs(u),Math.abs(v));
    return (m.ring !== false && Math.abs(r-3.6) <= pt) ||
           (m.square && Math.abs(extent-5) <= .75*pt) ||
           (m.cross !== false && extent <= 6 && Math.min(Math.abs(u),Math.abs(v)) <= .55*pt) ||
           (m.dot !== false && r <= .62+.5*pt);
  };
}

function scene(markers, {channels=4,glare=false,low=false,blur=1}={}) {
  const ink = markers.map(shape);
  let luma = new Float32Array(W*H);
  let seed = 4135;
  function noise() {
    seed = (Math.imul(seed,1664525)+1013904223) >>> 0;
    return seed / 2**32 - .5;
  }
  for (let j=0; j<H; ++j) for (let i=0; i<W; ++i) {
    let dark = 0;
    for (let a=0; a<4; ++a) for (let b=0; b<4; ++b) {
      if (ink.some(f => f(i+(a+.5)/4,j+(b+.5)/4))) dark++;
    }
    luma[j*W+i] = 200+25*i/W+10*j/H-dark*(low?15:182)/16;
    if (glare && Math.hypot(i-72,j-56)<8) luma[j*W+i]=255;
  }
  // Gaussian-like separable blur, then deterministic luminance noise.
  for (let k=0; k<blur; ++k) for (const step of [1,W]) {
    const next = luma.slice();
    for (let i=step; i<luma.length-step; ++i) next[i] = (luma[i-step]+2*luma[i]+luma[i+step])/4;
    luma = next;
  }
  const data = new Uint8ClampedArray(W*H*channels);
  for (let i=0; i<W*H; ++i) {
    const value = luma[i]+noise()*10;
    data[i*channels]=value;
    data[i*channels+1]=value+2;
    data[i*channels+2]=value-5;
    if (channels === 4) data[i*channels+3]=255;
  }
  return {width:W,height:H,data};
}

let n = 0, worst = 0;
function verify(result, x, y, name) {
  assert.ok(result, name + " should snap");
  const error = Math.hypot(result.pixel[0]-x,result.pixel[1]-y);
  assert.ok(error < .65, name + " error " + error);
  assert.ok(result.score > 0 && result.score <= 1);
  ++n;
  worst = Math.max(error,worst);
}

for (const [index,letter] of [..."ABCDEFG"].entries()) {
  const m = {...marker,x:62.2+index*.45,y:66.78-index*.66,square:index<4,
             angle:.38*index-.52,sx:3.1+index*.51,sy:4.25+Math.sin(index),shear:.23-.07*index};
  const image = scene([m],{channels:index%2?3:4});
  for (const [dx,dy] of [[0,0],[14,-10],[-18,8],[7,21]]) {
    verify(snap(image,m.x+dx,m.y+dy,letter),m.x,m.y,letter);
  }
  assert.equal(snap(image,m.x,m.y,m.square?"E":"A"),null,"wrong marker class");
  assert.equal(snap(image,m.x+32,m.y,letter),null,"too far from click");
}

const patch = scene([marker]);
const full = {width:2592,height:1944,data:new Uint8ClampedArray(2592*1944*4)};
for (let j=0; j<H; ++j)
  full.data.set(patch.data.subarray(j*W*4,(j+1)*W*4),((900+j)*2592+1100)*4);
verify(snap(full,1164,964,"A"),1100+marker.x,900+marker.y,"full RGBA frame");

const small = {...marker,angle:0,shear:0,square:false,sx:2.95,sy:2.95};
const cases = [
  ["blank paper", scene([])],
  ["low contrast", scene([marker],{low:true})],
  ["saturated reflection", scene([marker],{glare:true})],
  ["missing cross", scene([{...marker,cross:false}])],
  ["missing circle", scene([{...marker,ring:false}])],
  ["missing dot", scene([{...marker,dot:false}])],
  ["two plausible marks", scene([{...small,x:45},{...small,x:83}]), "F"],
];
for (const [name,image,letter] of cases)
  assert.equal(snap(image,64,64,letter||"A"),null,name);
assert.equal(snap(scene([{...marker,x:9}]),10,64,"A"),null,"clipped marker");
assert.ok(snap(scene([{...small,x:45}]),64,64,"F"));
assert.ok(snap(scene([{...small,x:83}]),64,64,"F"));
for (const [x,y,name] of [[NaN,64,"A"],[64,Infinity,"A"],[-1,20,"A"],[64,64,"H"],[64,64,null]])
  assert.equal(snap(patch,x,y,name),null);
assert.equal(snap({...patch,data:patch.data.subarray(10)},64,64,"A"),null);
assert.equal(snap(null,64,64,"A"),null);
patch.data[3]=0;
assert.equal(snap(patch,64,64,"A"),null);
console.log(n+" synthetic clicks, worst centre error "+worst.toFixed(3)+" px. Negative fixtures passed.");

// Optional independent fixture from the actual sheet, including labels and rules.
// The default suite above needs only Node. --pdf additionally uses Poppler.
if (process.argv.includes("--pdf")) {
  const {execFileSync} = require("node:child_process");
  const pdf = require("node:path").resolve(__dirname,"../laserbox/connect/web/target.pdf");
  const locations = [
    ["A",49.7,53], ["B",229.7,53], ["C",229.7,173], ["D",49.7,173],
    ["E",85.7,89], ["F",184.7,95], ["G",130.7,149],
  ];
  n = worst = 0;
  for (const dpi of [72,96,120,150,180]) for (const [letter,x,y] of locations) {
    const cx=x*dpi/25.4, cy=y*dpi/25.4;
    const left = Math.round(cx)-64, top = Math.round(cy)-64;
    const ppm = execFileSync("pdftoppm",["-r",String(dpi),"-x",String(left),"-y",String(top),
      "-W","128","-H","128","-singlefile",pdf]);
    const data = ppm.subarray(-W*H*3);
    verify(snap({width:W,height:H,data},52,70,letter),cx-left,cy-top,letter+" at "+dpi+" dpi");
  }
  console.log(n+" PDF crops, worst centre error "+worst.toFixed(3)+" px.");
}

// Require successful localisation at moderate blur. At greater blur, permit
// abstention but check the position of every returned point.
if (process.argv.includes("--stress")) {
  for (const blur of [0,1,2,3,5,7]) {
    n = worst = 0;
    for (let i=0; i<32; ++i) {
      const m = {...marker,angle:.5*i,shear:.15*Math.cos(i*4),square:i%2===0,
                 sx:2.6+Math.abs(Math.sin(.1*i))*3.7,sy:3.1+Math.abs(Math.sin(.21*i))*2.8};
      const letter = m.square?"A":"E";
      const v = snap(scene([m],{blur}),64,64,letter);
      if (v || blur <= 2) verify(v,m.x,m.y,"blur "+blur+", case "+i);
      assert.equal(snap(scene([{...m,dot:false}],{blur}),64,64,letter),null,"cross without centre dot");
    }
    console.log("Blur passes "+blur+", "+n+"/32 snaps, worst centre error "+worst.toFixed(3)+" px.");
  }
}
