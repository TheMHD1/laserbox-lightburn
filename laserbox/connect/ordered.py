"""Numeric-only, ordered path review for the original flat MLP editor.

Unlike SVG reconstruction this keeps all the positioning and blank segments.
"""
from __future__ import annotations

from math import hypot
from ..stock_camera import VIEW_MM

LIMIT = 2000


def project(preview, center):
    """Translate a top-left LightBurn preview to a chosen editor centre.

    A leading rapid starts at the virtual origin. A single final G0 returning
    to (0,0) stays at the virtual origin instead of acquiring an artwork offset.
    All other travel is translated with the drawing and checked, never clipped.
    """
    if (not isinstance(preview, dict) or preview.get("errors") != []
            or preview.get("relative_moves") is not False or preview.get("preview_origin") != "top_left"
            or not preview.get("handoff") or not preview["handoff"].get("fits")
            or preview.get("start_xy") != [0,0]):
        raise ValueError("Use a complete absolute preview with top-left coordinates.")
    segments = preview["segments"]
    rates = preview["rates_mm_min"]
    if len(segments) != preview["segment_count"] or len(segments) != len(rates):
        raise ValueError("The ordered review needs every movement and rate.")
    if not 1 <= len(segments) <= LIMIT:
        raise ValueError("Ordered review supports up to 2,000 total movements.")
    if (not isinstance(center, list) or len(center) != 2 or
            any(type(c) not in (int,float) or not 0 <= c <= max_value for c,max_value in zip(center,VIEW_MM))):
        raise ValueError("Use an editor centre within 490 × 290 mm.")
    left, top, right, bottom = preview["powered_bounds"]
    dx, dy = center[0]-(left+right)/2, center[1]-(top+bottom)/2
    if segments[0][4] and (abs(dx)>1e-9 or abs(dy)>1e-9):
        raise ValueError("The first mark begins at the virtual origin. Add a positioning move for translation.")
    rows = []
    last = (0., 0.)
    prev = (0., 0.)
    finish = False
    rapid = blank = marked = 0
    change = 0
    max_rounding = 0.
    lo_x,lo_y,hi_x,hi_y = 490.,290.,0.,0.
    for index, ((x,y,u,v,s), rate) in enumerate(zip(segments,rates,strict=True)):
        if ((x,y) != prev or (x,y) == (u,v)
                or any(type(z) not in (int,float) or not 0 <= z <= limit
                       for z,limit in zip((x,y,u,v,s),(500,300,500,300,1000)))
                or (rate is None and s)
                or (rate is not None and (type(rate) not in (int,float) or not 0 < rate < float("inf")))):
            raise ValueError("Unexpected discontinuity or invalid motion in the preview.")
        op = int(rate is not None)
        finish = index+1 == len(segments) and (u,v)==(0,0) and not op
        a,b = (0.,0.) if finish else (u+dx,v+dy)
        if not -1e-9 <= a <= 490+1e-9 or not -1e-9 <= b <= 290+1e-9:
            raise ValueError(f"Travel or a mark leaves the 490 × 290 mm editor at move {index+1}.")
        a,b = min(max(a,0.),490.), min(max(b,0.),290.)
        lo_x,lo_y,hi_x,hi_y=min(a,lo_x),min(b,lo_y),max(a,hi_x),max(b,hi_y)
        qa, qb = _millimetres(a), _millimetres(b)
        change += int(last == (qa,qb))
        max_rounding=max(max_rounding,hypot(qa-a,qb-b))
        rows.append((op,qa,qb))
        last,prev=(qa,qb),(u,v)
        rapid += int(not op)
        blank += int(op and not s)
        marked += int(s>0)
    return rows, {
        "movements":len(rows), "rapid":rapid, "blank_feed":blank, "marked":marked,
        "relative_moves":False, "terminal_origin_rapid":finish,
        "commanded_bounds_mm":[lo_x,lo_y,hi_x,hi_y], "shift_mm":[dx,dy],
        "collapsed_after_rounding":change, "max_decimal_rounding_mm":max_rounding,
        "modal_moves":preview["modal_moves"], "single_axis_moves":preview["single_axis_moves"],
        "source_order_preserved":True,
    }


def _millimetres(number):
    # Match JS toFixed(3) on finite nonnegative binary64 values.
    n,d=number.as_integer_ratio()
    return ((n*1000 + d//2)//d)/1000


def compare_previews(first, second):
    """Compare complete motion semantics, retaining differences in settings."""
    if not first or not second or any(p.get("errors") or p["segment_count"] != len(p["segments"])
                                    for p in (first,second)):
        raise ValueError("Choose two previews without errors or truncation.")
    flags = {name:first[key]==second[key] for name,key in (
        ("same_rates","rates_mm_min"), ("same_laser_modes","laser_modes"),
        ("same_modal_program","normalized_sha256"), ("same_powered_bounds","powered_bounds"),
        ("same_relative_mode","relative_moves"))}
    a,b=first["segments"],second["segments"]
    equal_xy = len(a)==len(b) and all(x[:4]==y[:4] for x,y in zip(a,b))
    equal_power = len(a)==len(b) and all(x[4]==y[4] for x,y in zip(a,b))
    different = next((i+1 for i,(x,y) in enumerate(zip(a,b)) if x!=y or
                      first["rates_mm_min"][i]!=second["rates_mm_min"][i] or
                      first["laser_modes"][i]!=second["laser_modes"][i]),None)
    if different is None and len(a)!=len(b):
        different=min(len(a),len(b))+1
    return dict(flags, same_xy=equal_xy,same_power=equal_power,
                same_movements=different is None,first_different_move=different,
                revisions=[first["revision"],second["revision"]],
                lines=[first["lines"],second["lines"]],movements=[len(a),len(b)])
