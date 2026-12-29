/* Offline click assistance for laserbox/tools/make_camera_target.py. Canvas coordinates
 * (pixel centres at n + 0.5). No camera access or saved state. */
"use strict";

globalThis.LaserboxFiducial = (() => {
  const reach = 24;
  const mean = values => values.reduce((sum, v) => sum + v, 0) / values.length;

  // Four paper sectors are enclosed by the printed ring and cross. Flood the
  // paper instead of the ink so adjoining rules and text cannot move a centre.
  function sectors(ink, w, h, threshold) {
    const seen = new Uint8Array(ink.length), queue = new Int32Array(ink.length);
    const regions = [];
    for (let start = 0; start < ink.length; ++start) {
      if (seen[start] || ink[start] > threshold) continue;
      let n = 1, sx = 0, sy = 0, border = false;
      queue[0] = start;
      seen[start] = 1;
      for (let k = 0; k < n; ++k) {
        const p = queue[k], x = p % w, y = (p - x) / w;
        sx += x + 0.5;
        sy += y + 0.5;
        if (!x || !y || x === w-1 || y === h-1) border = true;
        for (const next of [x ? p-1 : p, x+1 < w ? p+1 : p, p-w, p+w]) {
          if (next >= 0 && next < ink.length && !seen[next] && ink[next] <= threshold) {
            seen[next] = 1;
            queue[n++] = next;
          }
        }
      }
      if (!border && n >= 16 && n <= 500) regions.push({x:sx/n, y:sy/n, area:n});
    }
    return regions;
  }

  // The nominal quadrant centroid is (±1.50, ±1.50) mm for the PDF's
  // 3.6 mm radius circle, 2 pt ring and 1.1 pt cross. Estimate a local
  // affine projection from opposite centroids, allowing rotation and shear.
  function geometry(a, b, c, d, clickX, clickY) {
    const x = (a.x+b.x+c.x+d.x)/4, y = (a.y+b.y+c.y+d.y)/4;
    if (Math.hypot(x-clickX, y-clickY) > reach ||
        Math.hypot(a.x+c.x-b.x-d.x, a.y+c.y-b.y-d.y) > 3) return null;
    const ux = (a.x+d.x-b.x-c.x)/6, uy = (a.y+d.y-b.y-c.y)/6;
    const vx = (a.x+b.x-c.x-d.x)/6, vy = (a.y+b.y-c.y-d.y)/6;
    const area = Math.abs(ux*vy - uy*vx);
    const norm = ux*ux + uy*uy + vx*vx + vy*vy;
    if (area < 3.6 || area > 66 || norm > 2.65*area) return null;
    if ([a,b,c,d].some(p => p.area < 4*area || p.area > 9.5*area)) return null;
    return {x,y,ux,uy,vx,vy};
  }

  function analyse(model, sample, square) {
    const {x,y,ux,uy,vx,vy} = model;
    const at = (u,v) => sample(x+ux*u+vx*v, y+uy*u+vy*v);
    // Sample the filled centre between the arms, where an ordinary
    // intersection of two narrow strokes would still show paper.
    const dot = [at(.4,.4),at(.4,-.4),at(-.4,.4),at(-.4,-.4)];
    const horiz = mean([at(2,.4),at(2,-.4),at(-2,.4),at(-2,-.4)]);
    const vert = mean([at(.4,2),at(.4,-2),at(-.4,2),at(-.4,-2)]);
    const crossing = horiz + vert - horiz*vert;
    if (!(at(0,0) > .62 && mean(dot) > Math.max(.59, crossing+.13))) return 0;
    // Use every quadrant and arm. An excellent half-ring cannot compensate
    // for missing strokes in glare. Try small uniform radius corrections
    // for different printer ink spreads and segmentation thresholds.
    let best = 0;
    for (const scale of [1,.97,1.03,.94,1.06,.91,1.09]) {
      const strengths = [];
      for (const [dx,dy] of [[1,0],[0,1],[-1,0],[0,-1]]) {
        const read = (a,b) => at((dx*a-dy*b)*scale,(dy*a+dx*b)*scale);
        const ring = [], gap = [];
        for (let j=0; j<7; ++j) {
          const angle = (21 + 8*j)*Math.PI/180;
          const c = Math.cos(angle), s = Math.sin(angle);
          ring.push(read(3.6*c,3.6*s));
          gap.push(read(2.5*c,2.5*s),read(4.42*c,4.42*s));
        }
        const line = [1.1,1.5,1.9,2.3,2.7].map(a => read(a,0));
        const edge = [-3.9,-2.7,-1.6,1.6,2.7,3.9].map(b => read(5,b));
        const contrast = mean(ring)-mean(gap);
        if (!(contrast > .35 && Math.min(...ring) > .24 && mean(gap) < .24 &&
              mean(line) > .29 && (square ? mean(edge) > .32 : mean(edge) < .26))) break;
        strengths.push((2*contrast + mean(line) + (square ? mean(edge) : 1-mean(edge)))/4);
      }
      if (strengths.length === 4) best = Math.max(best, mean(strengths));
    }
    return best;
  }

  function snap(image, x, y, letter) {
    if (!image || typeof letter !== "string" || !/^[A-G]$/.test(letter)) return null;
    const {width, height, data} = image;
    if (!Number.isInteger(width) || !Number.isInteger(height) || width < 32 || height < 32 ||
        !Number.isFinite(x) || !Number.isFinite(y) || x < 0 || y < 0 || x >= width || y >= height ||
        !(data instanceof Uint8Array || data instanceof Uint8ClampedArray)) return null;
    const channels = data.length/(width*height);
    if (channels !== 3 && channels !== 4) return null;
    const left = Math.max(0, Math.floor(x)-64), top = Math.max(0, Math.floor(y)-64);
    const w = Math.min(width, Math.floor(x)+64)-left, h = Math.min(height, Math.floor(y)+64)-top;
    const ink = new Float32Array(w*h), hist = new Uint32Array(256);
    for (let j=0; j<h; ++j) for (let i=0; i<w; ++i) {
      const p = ((top+j)*width+(left+i))*channels;
      if (channels === 4 && data[p+3] !== 255) return null;
      const value = (77*data[p]+150*data[p+1]+29*data[p+2]) >> 8;
      ink[j*w+i] = value;
      hist[value]++;
    }
    function quantile(fraction) {
      let n = ink.length*fraction;
      for (let i=0; i<256; ++i) if ((n -= hist[i]) <= 0) return i;
    }
    const paper = quantile(.92), range = paper-quantile(.005);
    if (range < 70) return null;
    for (let i=0; i<ink.length; ++i) ink[i] = Math.min(1,Math.max(0,(paper-ink[i])/range));
    function sample(x,y) {
      const i = Math.floor(x-.5), j = Math.floor(y-.5);
      if (i<0 || j<0 || i>=w-1 || j>=h-1) return NaN;
      const dx = x-i-.5, dy = y-j-.5, p = j*w+i;
      return (1-dy)*((1-dx)*ink[p]+dx*ink[p+1]) + dy*((1-dx)*ink[p+w]+dx*ink[p+w+1]);
    }

    let winner = null;
    for (const threshold of [.52,.37,.24,.16]) {
      const regions = sectors(ink,w,h,threshold);
      // Avoid combinatorial searches through busy text or stippled textures.
      if (regions.length > 24) return null;
      for (let a=0; a<regions.length; ++a) for (let b=a+1; b<regions.length; ++b)
        for (let c=b+1; c<regions.length; ++c) for (let d=c+1; d<regions.length; ++d) {
          const q = [regions[a],regions[b],regions[c],regions[d]];
          if (Math.max(...q.map(p => p.area)) > 1.55*Math.min(...q.map(p => p.area))) continue;
          for (const opposite of [1,2,3]) {
            const model = geometry(q[0],q[opposite%3+1],q[opposite],q[(opposite+1)%3+1],x-left,y-top);
            if (!model) continue;
            const score = analyse(model,sample,letter <= "D");
            if (score < .59) continue;
            const pixel = [model.x+left,model.y+top];
            if (winner && Math.hypot(pixel[0]-winner.pixel[0],pixel[1]-winner.pixel[1]) > 1.5)
              return null;
            if (!winner || score > winner.score) winner = {pixel,score};
          }
        }
    }
    return winner;
  }

  return Object.freeze({snap});
})();
