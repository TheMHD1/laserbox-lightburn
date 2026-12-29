"""Job-specific transfer review. Never emit control words or change settings."""
from __future__ import annotations

from collections import Counter
from math import isfinite, hypot

from .ordered import project
from .playback import RAPID_MM_MIN

_TABLE_LIMIT = 32


def _number(value,maximum):
    return type(value) in (float,int) and 0 <= value <= maximum and isfinite(value)


def _layer_comparison(layers, rates, requests):
    # The paired project can be newer than a preview and may be completely
    # unrelated. A match is only a coincidence of numeric requests.
    result = dict(status="unavailable",source_identity_matches=False)
    if not layers or not layers.get("profile_matches") or not layers.get("selected"):
        return result
    rows=layers.get("layers")
    if type(rows) is not list or not all(isinstance(r,dict) for r in rows):
        return result
    enabled=[r for r in rows if r.get("enabled") is True]
    result.update(enabled_layers=len(enabled),status="ambiguous")
    if len(enabled)!=1 or enabled[0].get("sub_layers") or len(rates)!=1 or len(requests)!=1:
        return result
    row=enabled[0]
    rate,peak=row.get("speed_mm_s"),row.get("peak_pct")
    if not _number(rate,1e6) or not _number(peak,100):
        return result
    # 0.001 mm/s and half a power count cover common printed-unit
    # rounding. Never compare an unknown unit or inherit a default here.
    speed=next(iter(rates))/60
    power=next(iter(requests))/10
    same_speed=abs(speed-rate)<=.001
    same_power=abs(power-peak)<=.05+1e-12
    result.update(status="consistent" if same_speed and same_power else "different",
                  speed_matches=same_speed,peak_matches=same_power,
                  display_mm_s=rate,display_max_pct=peak,
                  slot=row.get("slot") if _number(row.get("slot"),255) else None,
                  passes=row.get("passes") if _number(row.get("passes"),1e6) else None)
    return result


def review_process(preview, center, editor=None):
    """Summarize distinct *requests*, never infer materials or layer membership."""
    if (not isinstance(preview,dict) or not preview.get("program_end") or not preview.get("handoff")
            or preview.get("errors")!=[] or preview.get("relative_moves") is not False
            or preview.get("preview_origin")!="top_left"):
        raise ValueError("Select a complete absolute preview with marked paths.")
    if (not isinstance(center,list) or len(center)!=2 or not _number(center[0],490) or not _number(center[1],290)):
        raise ValueError("Select an editor centre within 490 × 290 mm.")
    segments,feeds,modes=preview["segments"],preview["rates_mm_min"],preview["laser_modes"]
    if not 1<=len(segments)==len(feeds)==len(modes)==preview["segment_count"]<=50000:
        raise ValueError("A transfer review needs every movement.")
    groups={}
    rapid=blank=0.
    rates=set()
    requests=set()
    modal=Counter()
    changes=0
    continuous_changes=0
    previous=previous_mark=None
    totals=[0.,0.]
    for i,((x,y,u,v,s),f,mode) in enumerate(zip(segments,feeds,modes,strict=True),1):
        if (any(not _number(a,b) for a,b in zip((x,y,u,v,s),(500,300,500,300,1000))) or
                mode not in (3,4,5) or (f is not None and (not _number(f,1e35) or not f))
                or (s and (f is None or mode==5))):
            raise ValueError("Unexpected nominal movement.")
        length=hypot(u-x,v-y)
        seconds=length*60/(f or RAPID_MM_MIN)
        if not isfinite(seconds) or seconds>1e100:
            raise ValueError("The requested time is out of range.")
        if not s:
            if f is None:
                rapid+=seconds
            else:
                blank+=seconds
            previous=None
            continue
        key=(f,mode,s)
        row=groups.setdefault(key,dict(request_mm_s=f/60,mode="dynamic" if mode==4 else "constant",
            request_pct=s/10,first_move=i,strokes=0,marked_mm=0.,nominal_s=0.))
        row["strokes"]+=1
        row["marked_mm"]+=length
        row["nominal_s"]+=seconds
        if previous_mark is not None and key!=previous_mark:
            changes+=1
        if previous is not None and key!=previous:
            continuous_changes+=1
        previous_mark=previous=key
        rates.add(f)
        requests.add(s)
        modal[mode]+=1
        totals[0]+=length
        totals[1]+=seconds
    if not groups:
        raise ValueError("The preview has no marked paths.")
    h=preview["handoff"]
    left,top,right,bottom=preview["powered_bounds"]
    sx,sy=(left+right)/2,(top+bottom)/2
    x,y=center
    projected=[x-h["width"]/2,y-h["height"]/2,x+h["width"]/2,y+h["height"]/2]
    within=projected[0]>=-1e-9 and projected[1]>=-1e-9 and projected[2]<=490+1e-9 and projected[3]<=290+1e-9
    try:
        _,mapping=project(preview,center)
    except ValueError as exc:
        mapping=dict(unavailable=str(exc))
    notes=["Laserbox centres imported artwork at nominal (245, 145) mm. Set any other location again in the editor.",
           "The SVG contains geometry only. Confirm dimensions and orientation, then review operation, material, focus, passes, speed and power in Laserbox.",
           "Requests are on the LightBurn 0–1000 scale. A percentage does not specify optical power or an equivalent OEM setting."]
    if 3 in modal:
        notes.append("Constant power was requested. Stationary output is outside the timing model.")
    if len(groups)>1:
        notes.append("One SVG combines different requests. Group counts cannot recover original layer names, sequence or process settings.")
    if continuous_changes:
        notes.append("Settings change inside a continuous marked path. Check the transition before reusing the geometry.")
    if preview.get("scans",{}).get("detected"):
        notes.append("Likely fill or image. Keep the original source artwork. Vector strokes cannot preserve the image process.")
    if preview.get("review",{}).get("possible_repeats"):
        notes.append("Overlapping strokes detected. Review passes, duplicated lines and the stock editor’s reordering.")
    if h["fit_prompt"] or not within:
        notes.append("Fit or placement needs review. Resizing would change dimensions.")
    if "unavailable" in mapping:
        notes.append(mapping["unavailable"])
    if mapping.get("collapsed_after_rounding"):
        notes.append("At least one endpoint collapses at the editor’s decimal precision.")
    if preview.get("stream_outcome") not in (None,"played","captured"):
        notes.append("The stream has no completed playback receipt. Open the saved export for handoff.")
    match=_layer_comparison(editor,rates,requests)
    if match["status"]=="different":
        notes.append("The current layer and this preview have different numeric requests. Check the open drawing and export again if needed.")
    return dict(schema=1,revision=preview["revision"],program_id=preview["normalized_sha256"],
        stream_outcome=preview.get("stream_outcome"),moves=len(segments),
        marked_mm=totals[0],marked_s=totals[1],rapid_s=rapid,zero_request_feed_s=blank,
        nominal_s=totals[1]+rapid+blank,rapid_assumption_mm_min=RAPID_MM_MIN,
        group_count=len(groups),settings_changes=changes,continuous_changes=continuous_changes,
        groups=list(groups.values())[:_TABLE_LIMIT],omitted_groups=max(0,len(groups)-_TABLE_LIMIT),
        source_center_mm=[sx,sy],editor_center_mm=list(center),import_center_mm=[245,145],
        editor_shift_from_default_mm=[x-245,y-145],marked_size_mm=[h["width"],h["height"]],
        editor_marked_bounds_mm=projected,editor_marked_bounds_fit=within,
        ordered_translation=mapping,layer_comparison=match,findings=notes)
