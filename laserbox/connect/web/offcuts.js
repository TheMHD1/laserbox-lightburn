/* Operator-drawn geometry in the 490 × 290 mm stock editor, origin at top left.
 * Preview only. No image analysis or saved state. */
"use strict";

globalThis.LaserboxOffcuts = (() => {
  // Keep an exact guard-width gap excluded even when large coordinates or
  // products round to opposite sides of the tie. Use margin for rounding error.
  const roundoff = 32 * Number.EPSILON * 490;
  const EPS = 1e-7 + roundoff;
  const fail = reason => ({ok:false, reason});
  const point = p => Array.isArray(p) && p.length === 2 &&
    Number.isFinite(p[0]) && p[0] >= 0 && p[0] <= 490 &&
    Number.isFinite(p[1]) && p[1] >= 0 && p[1] <= 290;

  function edge([x,y], [u,v]) {
    return {x,y,u,v, dx:u-x,dy:v-y,
            left:Math.min(x,u), right:Math.max(x,u), top:Math.min(y,v), bottom:Math.max(y,v)};
  }
  const cross = (a,x,y) => a.dx*(y-a.y) - a.dy*(x-a.x);
  function sameSide(a,b) {
    const p = cross(a,b.x,b.y), q = cross(a,b.u,b.v);
    const tolerance = EPS*(Math.abs(a.dx)+Math.abs(a.dy));
    return (p > tolerance && q > tolerance) || (p < -tolerance && q < -tolerance);
  }

  function prepare(options) {
    const {width,height,margin,allowed,excluded=[]} = options || {};
    if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0)
      return fail("Use a drawing with positive width and height.");
    if (!Number.isFinite(margin) || margin < 0)
      return fail("Enter a non-negative margin in mm.");
    if (!Array.isArray(allowed) || allowed.length < 3 || allowed.length > 48)
      return fail("Mark 3 to 48 points around one offcut.");
    for (const p of allowed)
      if (!point(p)) return fail("Keep all outline points within the 490 × 290 mm view.");
    if (!Array.isArray(excluded) || excluded.length > 48)
      return fail("Use up to 48 exclusion rectangles.");
    for (const box of excluded)
      if (!Array.isArray(box) || box.length !== 4 || !point([box[0],box[1]]) ||
          !point([box[2],box[3]]) || box[0] >= box[2] || box[1] >= box[3])
        return fail("Draw each exclusion from top left to bottom right within the view.");

    const n = allowed.length;
    const edges = allowed.map((p,i) => edge(p,allowed[(i+1)%n]));
    for (let i=0; i<n; ++i) {
      const a = edges[i], next = edges[(i+1)%n];
      if (Math.hypot(a.dx,a.dy) <= EPS)
        return fail("Remove duplicate points. The outline closes automatically.");
      if (Math.abs(cross(a,next.u,next.v)) <= EPS*(Math.abs(a.dx)+Math.abs(a.dy)) &&
          a.dx*next.dx + a.dy*next.dy < 0)
        return fail("Redraw the outline without doubling back.");
      for (let j=i+2; j<n; ++j) {
        if (i === 0 && j === n-1) continue;
        const b = edges[j];
        if (a.right+EPS < b.left || b.right+EPS < a.left ||
            a.bottom+EPS < b.top || b.bottom+EPS < a.top) continue;
        if (!sameSide(a,b) && !sameSide(b,a))
          return fail("Redraw the outline without crossing or touching itself.");
      }
    }
    const left = Math.min(...edges.map(a=>a.x)), right = Math.max(...edges.map(a=>a.x));
    const top = Math.min(...edges.map(a=>a.y)), bottom = Math.max(...edges.map(a=>a.y));
    if (width+2*margin >= right-left || height+2*margin >= bottom-top)
      return fail("The drawing and margin need more room inside this outline.");
    return {ok:true,width,height,margin,edges,excluded,left,right,top,bottom};
  }

  // The centre must be inside and no portion of the boundary may meet the
  // closed rectangle. Test separation along x, y and each segment's normal.
  // This also catches notches between corners and contacts at a single point.
  function conflict(g,x,y,w,h) {
    const left=x-w, right=x+w, top=y-h, bottom=y+h;
    for (const [l,t,r,b] of g.excluded)
      if (left <= r && right >= l && top <= b && bottom >= t)
        return "The drawing or margin touches an exclusion.";
    let inside = false;
    for (const a of g.edges) {
      if (left <= a.right && right >= a.left && top <= a.bottom && bottom >= a.top &&
          Math.abs(cross(a,x,y)) <= Math.abs(a.dx)*h + Math.abs(a.dy)*w)
        return "The drawing or margin touches the outline.";
      if ((a.y > y) !== (a.v > y) && (cross(a,x,y) > 0) === (a.dy > 0)) inside = !inside;
    }
    return inside ? null : "The drawing is outside the outline.";
  }

  function result(g,center) {
    if (!point(center)) return fail("Use a centre within the view.");
    const [x,y] = center, {width,height,margin} = g;
    const w = width/2, h = height/2;
    const reason = conflict(g,x,y,w+margin+EPS,h+margin+EPS);
    if (reason) return fail(reason);
    return {ok:true, center:[x,y], bounds:[x-w,y-h,x+w,y+h],
            padded:[x-w-margin,y-h-margin,x+w+margin,y+h+margin], margin};
  }

  function verify(options,center) {
    const g = prepare(options);
    return g.ok ? result(g,center) : g;
  }

  // For this centre row, project every edge within the rectangle's vertical
  // span onto x. Expand by the half-width to obtain forbidden centre intervals.
  function row(g,y,w,h) {
    const top = y-h, bottom = y+h;
    if (top <= g.top || bottom >= g.bottom || 2*w >= g.right-g.left) return null;
    const covered = [];
    for (const a of g.edges) {
      if (a.top > bottom || a.bottom < top) continue;
      if (a.dy === 0) {
        covered.push([a.left-w,a.right+w]);
      } else {
        const at = v => a.x + a.dx*((v-a.y)/a.dy);
        const u = at(Math.max(top,a.top)), v = at(Math.min(bottom,a.bottom));
        covered.push([Math.min(u,v)-w,Math.max(u,v)+w]);
      }
    }
    for (const [l,t,r,b] of g.excluded)
      if (t <= bottom && b >= top) covered.push([l-w,r+w]);

    // Every open gap is wholly inside or wholly outside. Try the middle
    // grid point and independently check the full box before accepting it.
    let left = g.left+w;
    const right = g.right-w;
    covered.push([right,right]);
    covered.sort((a,b)=>a[0]-b[0]);
    for (const [lo,hi] of covered) {
      if (lo > left) {
        const first = Math.floor(10*left)+1, last = Math.ceil(10*lo)-1;
        if (first <= last) {
          const x = Math.round((first+last)/2)/10;
          if (!conflict(g,x,y,w,h)) return [x,y];
        }
      }
      left = Math.max(left,hi);
      if (left >= right) break;
    }
    return null;
  }

  function suggest(options) {
    const g = prepare(options);
    if (!g.ok) return g;
    const mid = Math.round(5*(g.top+g.bottom)+10*roundoff);
    const w = g.width/2+g.margin+EPS, h = g.height/2+g.margin+EPS;
    // Walk rows out from the middle. Each success raises the minimum extra
    // padding for all subsequent attempts by one grid step. At most 2901
    // rows and 1450 successful increases, regardless of the outline.
    let best = null, extra = 0;
    const span = Math.ceil(Math.max(mid-10*g.top,10*g.bottom-mid));
    for (let i=0; i<=2*span; ++i) {
      const y = (mid + (i%2 ? -(i+1)/2 : i/2))/10;
      while (true) {
        const candidate = row(g,y,w+extra/10,h+extra/10);
        if (!candidate) break;
        best = candidate;
        ++extra;
      }
    }
    return best ? result(g,best) :
      fail("No centre found on the 0.1 mm grid with this margin. Check the outline and exclusions.");
  }

  return Object.freeze({suggest,verify});
})();
if (typeof module !== "undefined" && module.exports) module.exports = globalThis.LaserboxOffcuts;
