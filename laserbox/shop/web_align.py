"""Dashboard routes for matching the camera to the beam. The method is in align.py.

Every shop tool loads the saved matching the same way:

    from .web_align import beam_note, open_beam
    beam = open_beam(app)                        # a BeamMap, maybe uncalibrated
    beam_note(beam, thickness, points)           # {"calibrated", "text", "warning"} for the page

Nothing here sends a job. The page posts the program to /api/live/jobs after the owner's click,
where it is checked and waits for the button on the Laserbox.
"""
from __future__ import annotations

from dataclasses import asdict
import json
import re
import secrets
import time

from . import align
from .trace import Drafts, private_folder, write_private
from ..live_api import LiveDown
from ..live_job import convert

GOOD_MM = .3                     # align.md: accept at most about this left-out error
_photos = Drafts(limit=3)        # photos and fits waiting for the owner's decision


def shop_folder(app):
    """The private folder of the shop tools. It survives updates of the program."""
    if app.support is None:
        raise ValueError("This needs the installed program, because it saves files.")
    return private_folder(app.support / "shop")


def open_beam(app):
    grid = app.device.grid.grid_id
    if app.support is None:
        return align.BeamMap.identity(grid)
    return align.BeamMap.open(app.support / "shop" / "beam.json", grid)


def beam_note(beam, thickness=None, points=()):
    """What a page shows about camera accuracy. points are bed mm the work will use."""
    warning = None
    if not beam.calibrated:
        warning = ("The camera is not matched to the beam. Marks can land 1 to 2 mm away from the picture. "
                   "Do the camera matching first, or test on scrap.")
    elif thickness is not None:
        x0, y0, x1, y1 = beam.area
        if not beam.covers((x0+x1)/2, (y0+y1)/2, thickness):
            low, high = beam.thickness_range
            warning = (f"The camera was matched on {_span(low, high)} mm material, not on {thickness:g} mm. "
                       "Expect a larger error, or match it again on this thickness.")
        elif not all(beam.covers(x, y, thickness) for x, y in points):
            warning = (f"Part of this lies outside the area that was matched (X {x0:.0f} to {x1:.0f}, "
                       f"Y {y0:.0f} to {y1:.0f} mm). Expect a larger error there.")
    return {"calibrated": beam.calibrated, "text": beam.describe()["text"], "warning": warning}


def _span(low, high):
    return f"{low:g}" if low == high else f"{low:g} to {high:g}"


def number(params, key, name, low, high):
    value = params.get(key)
    if type(value) not in (int, float) or not low <= value <= high:
        raise ValueError(f"Enter {name} from {low:g} to {high:g}.")
    return float(value)


def laser_state(app):
    """The live driver's GET /state, or None when it does not answer."""
    if app.live is None:
        return None
    try:
        status, found = app.live.json("GET", "/state")
    except LiveDown:
        return None
    return found if status == 200 else None


def _job(app, job_id):
    """The driver's record of our own job, or None when it is unknown."""
    state = (laser_state(app) if job_id else None) or {}
    return next((j for j in (state.get("job"), state.get("last_job")) if j and j.get("id") == job_id), None)


# ------------------------------------------------------------------- the marks job

def _plan(app, plan_id=None):
    """The last planned job, or None. With an id, exactly that one or a message."""
    plan = None
    if app.support is not None:
        try:
            plan = json.loads((app.support / "shop" / "align-job.json").read_bytes())
            plan["marks"] = [align.Mark(**m) for m in plan["marks"]]
        except (OSError, ValueError, KeyError, TypeError):
            plan = None
    if plan_id is not None and (plan is None or plan["id"] != plan_id):
        raise ValueError("These marks were replaced by a newer plan. Reload this page.")
    return plan


def _keep(app, plan):
    data = {**plan, "marks": [asdict(m) for m in plan["marks"]]}
    write_private(shop_folder(app) / "align-job.json", json.dumps(data).encode())


def _shown(plan):
    if plan is None:
        return None
    x, y = plan["at"]
    return {**{k: plan[k] for k in ("id", "sheet", "at", "material", "thickness", "seconds", "job", "created")},
            "marks": [{"name": m.name, "bed": [m.x, m.y], "size": m.size} for m in plan["marks"]],
            "power": align.MATERIALS[plan["material"]][0], "speed": align.MATERIALS[plan["material"]][1],
            "tried": plan["material"] == "acrylic",
            "text": f"Lay the sheet flat with its top left corner at X {x:g}, Y {y:g} mm, within 5 mm."}


def status(app, params):
    """What is saved and what is still open, so a reload or a restart loses nothing."""
    beam, plan = open_beam(app), _plan(app)
    return {"beam": beam_note(beam), "thickness_range": beam.thickness_range, "created": beam.created,
            "plan": _shown(plan), "ready": app.support is not None}


def plan(app, params):
    """Choose where the 20 crosses go. Sends nothing."""
    old = _plan(app)
    if old and (_job(app, old["job"]) or {}).get("phase"):
        raise ValueError("The last marks job is still open on the Laserbox. Finish or stop it first.")
    sheet = number(params, "width", "a sheet width", 100, 490), number(params, "height", "a sheet height", 80, 290)
    thickness = number(params, "thickness", "the thickness", 0, 20)
    material = str(params.get("material"))
    marks = align.plan_marks(sheet)
    ready = convert(align.job_gcode(marks, material), thickness)
    new = {"id": secrets.token_hex(8), "sheet": list(sheet), "at": [(b-s)/2 for b, s in zip(align.BED, sheet)],
           "material": material, "thickness": thickness, "marks": marks, "seconds": round(ready.seconds),
           "job": None, "created": time.time()}
    _keep(app, new)
    return {"plan": _shown(new)}


def program(app, params):
    """The G-code of the shown plan. The page hands it to the live driver after the owner's click."""
    found = _plan(app, str(params.get("plan")))
    return {"name": "Camera matching marks.gcode", "thickness": found["thickness"],
            "gcode": align.job_gcode(found["marks"], found["material"])}


def sent(app, params):
    """Remember which job carries the marks, so the photo is not taken too early."""
    found, job = _plan(app, str(params.get("plan"))), params.get("job")
    if not isinstance(job, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", job):
        raise ValueError("The live driver gave no job number.")
    found["job"] = job
    _keep(app, found)
    return {"plan": _shown(found)}


# ------------------------------------------------------------- photo, fit and saving

def photo(app, params):
    """Take one photo, find the crosses and fit. Saves nothing."""
    found = _plan(app, str(params.get("plan")))
    thickness, notes = found["thickness"], []
    job = _job(app, found["job"])
    if job and job.get("phase"):
        raise ValueError("The marks are not finished yet. Wait until the Laserbox has ended the job.")
    if job and job.get("outcome") != "ended":
        notes.append("The marks job did not end normally, so some marks may be missing.")
    raw = app.cameras.frame(None)
    marks = align.find_marks(align.corrected_view(raw, app.device.grid, thickness), found["marks"], thickness)
    earlier = []
    if params.get("keep_earlier") is True:
        earlier = [align.Found(m["name"], tuple(m["bed"]), tuple(m["photo"]), m["thickness"])
                   for m in open_beam(app).marks if abs(m["thickness"]-thickness) > .05]
    beam, reason = None, ""
    try:
        beam = align.fit(marks+earlier, app.device.grid.grid_id)
    except align.AlignError as exc:
        reason = str(exc)
    dropped = {r["name"]: r["reason"] for r in beam.rejected if r["thickness"] == thickness} if beam else {}
    rows = [{"name": m.name, "bed": m.bed, "photo": m.photo, "reason": m.reason or dropped.get(m.name, "")}
            for m in marks]
    good = sum(not row["reason"] for row in rows)
    key = _photos.add("", {"beam": beam, "raw": raw, "thickness": thickness})
    answer = {"photo": key, "ok": beam is not None, "reason": reason, "marks": rows, "found": good,
              "notes": notes, "error": None}
    if beam:
        r = beam.residuals
        answer.update(
            good=r["left_out_rms"] <= GOOD_MM, area=beam.area, height_text=beam.height["text"],
            text=beam.describe()["text"],
            error={"before": r["before_rms"], "typical": r["left_out_rms"], "worst": r["left_out_max"]})
    return answer


def picture(app, params):
    """The exact photo the marks were found in, corrected for the bed."""
    item = _photos.peek(params.get("photo"))
    with app.cameras.render_lock:
        return "image/jpeg", app.cameras.plane(round(10*item["thickness"])).jpeg(item["raw"], editor=True)


def save(app, params):
    """Only from the owner's click on the result they were shown."""
    item = _photos.peek(params.get("photo"))
    if item["beam"] is None:
        raise ValueError("This photo gave no usable matching, so there is nothing to save.")
    item["beam"].save(shop_folder(app) / "beam.json")
    _photos.discard(params["photo"])
    return status(app, {})


ROUTES = {"align/status": status, "align/plan": plan, "align/program": program, "align/sent": sent,
          "align/photo": photo, "align/picture": picture, "align/save": save}
