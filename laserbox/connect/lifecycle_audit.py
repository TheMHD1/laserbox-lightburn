"""Offline correlation of Connect sightings."""
from __future__ import annotations

from collections import Counter

from ..status_ws import STATE_MAP
from . import run_review as review
from .events import MAX_AGE
from .observation import MAX_TIME


_PHASE = {
    **review._PHASE, "P_IDLE": "idle", "P_SLEEP": "sleep", "Wx07 Sleep": "sleep",
    "P_EXIT_SLEEP": "wake", "Wx08 Wake": "wake", "P_NONE": "unknown",
}
_ADVERSE = {"reset", "error", "abnormal_end", "warning"}
_ACTIVITY = {"prep", "work", "resume", "pause"}
_OFFLINE_START = {"P_OFFLINE_BEGIN", "Wx03 Offline start"}


def _signals(report):
    """Consume only validated rows and allowlisted labels, in recorder order."""
    last_frame = None
    for number, row in enumerate(report["events"], 1):
        source, code, t = row["source"], row["code"], row["t"]
        if source == "user":
            continue
        flags = []
        gap = code in review._GAPS[source]
        known = code in STATE_MAP or code in review._EVENTS
        if source == "websocket":
            if (not gap and last_frame is not None and not report["summary"]["heartbeats"]
                    and t - last_frame > MAX_AGE + .001):
                flags.append("stream_silence")
            last_frame = None if gap else t
            if known and row.get("warning") != (code in review._WARNINGS):
                flags.append("warning_conflict")
                if code not in review._WARNINGS:
                    known = False
        if gap:
            phase = "gap"
        elif not known:
            phase, code = "unknown", "unknown"
            if row.get("warning"):
                flags.append("unclassified_warning")
        elif code in review._WARNINGS:
            phase = _PHASE.get(code, "warning")
            if phase == "focus":
                phase = "warning"  # Focus failure
        else:
            phase = _PHASE.get(code, "notice")
        pct = row.get("progress_pct")
        if code not in review._PROGRESS_STATES or not review._bounded(pct, 0, 100):
            pct = None
        gap_s = row.get("gap_s")
        if not gap or not review._bounded(gap_s, 0, MAX_TIME):
            gap_s = None
        yield {"row": number, "t": t, "source": source, "code": code,
               "phase": phase, "progress_pct": pct, "gap_s": gap_s, "flags": flags}


def _window(start, end=None, reason=None):
    """Only the distance between observed rows. Never infer an end at cutoff."""
    return {
        "kind": start["phase"], "start_row": start["row"], "start_s": start["t"],
        "end_row": end["row"] if end else None, "end_s": end["t"] if end else None,
        "until": reason or (end["phase"] if end else "recording_end"),
        "span_s": round(end["t"] - start["t"], 3) if end else None,
    }


def _findings(counts, aggregate):
    notes = ["No job identity, start marker or completion receipt is recorded."]
    if aggregate["seen"]["prep"]:
        notes.append("Preparation does not confirm a prepared state or an operator start.")
    if aggregate["seen"]["finish"]:
        notes.append("Finish labels also occur after reset, preparation failure and measurement.")
    else:
        notes.append("No ordinary finish label was recorded.")
    if counts["finish_without_work"]:
        notes.append("A finish label lacks preceding work observations in the current sequence.")
    if counts["inactive_without_end"]:
        notes.append("An idle or sleep report followed activity without an intervening end label.")
    if counts["activity_after_finish"]:
        notes.append("Activity reappeared after a finish label. Its origin is unknown.")
    if aggregate["progress"]["samples"]:
        notes.append("Progress is a reported percentage. Neither 98% nor 100% verifies completion.")
    if any(counts.get("finish_after_" + phase) for phase in _ADVERSE):
        notes.append("A finish label followed an adverse report. The earlier report remains relevant.")
    if counts["boundary"]:
        notes.append("Observation boundaries prevent continuous attribution across the indicated rows.")
    if counts["work_without_resume"] or counts["resume_without_pause"] or counts["finish_during_pause"]:
        notes.append("Pause and restart reports do not form an uninterrupted pause and resume pair.")
    if counts["open_window"]:
        notes.append("At least one interruption or pause remained unresolved at recording end.")
    if aggregate["truncated"]:
        notes.append("The recording reached a limit. Later transitions may be missing.")
    if aggregate["summary_mismatch"] or aggregate["warning_mismatches"] or aggregate["invalid_readings"]:
        notes.append("The export contains inconsistent counts, warning flags or readings.")
    return notes


def audit_lifecycle(report: dict) -> dict:
    """Audit a closed Observation export without retaining input or operating a device.

    Segments delimit comparisons, never jobs. Rows are one-based in the export.
    A window endpoint describes the next relevant sighting.
    """
    aggregate = review.review_log(report)  # Shared schema, limits and source checks.
    transitions, windows = [], []
    counts = Counter()
    segment = 1
    previous = previous_code = pause = interruption = progress = None
    adverse = set()
    active = worked = ended = False

    for edge in _signals(report):
        phase, flags = edge["phase"], edge["flags"]
        # A frame after inferred silence can itself contain a new observation.
        silence = "stream_silence" in flags
        boundary = phase in {"gap", "ownership", "unknown", "focus", "wake"}
        restart = ((phase == "prep" and previous != "prep")
                   or (edge["code"] in _OFFLINE_START and previous_code not in _OFFLINE_START))
        replacement = restart and (active or ended or bool(adverse))
        if ended and phase in _ACTIVITY and not silence:
            flags.append("activity_after_finish")
        if silence or boundary or replacement:
            flags.append("boundary")
            if active:
                flags.append("activity_interrupted")
            until = "stream_silence" if silence else "replacement" if replacement else phase
            for start in (pause, interruption):
                if start:
                    windows.append(_window(start, edge, until))
            pause = interruption = progress = previous = previous_code = None
            active = worked = ended = False
            adverse.clear()
            segment += 1

        edge.update(previous=previous, segment=segment)
        if phase in _ADVERSE:
            adverse.add(phase)
            if not interruption:
                interruption = edge
        if pause and phase not in {"pause", "notice", "warning"}:
            windows.append(_window(pause, edge))
            if phase == "work":
                flags.append("work_without_resume")
            if phase == "finish":
                flags.append("finish_during_pause")
            pause = None
        elif phase == "resume" and not pause:
            flags.append("resume_without_pause")

        if phase == "pause" and not pause:
            pause = edge
            if not worked:
                flags.append("pause_without_work")
        if phase in _ACTIVITY:
            if phase in {"resume", "work"} and adverse:
                flags.append("activity_after_interruption")
            active = True
            worked |= phase == "work"
            ended = False
        if phase == "finish":
            if ended:
                flags.append("repeated_finish")
            elif not worked:
                flags.append("finish_without_work")
            flags.extend("finish_after_" + reason for reason in sorted(adverse))
            ended = True
            active = worked = False
        if phase in {"idle", "sleep", "reset", "error", "abnormal_end"}:
            if active and phase in {"idle", "sleep"}:
                flags.append("inactive_without_end")
            active = worked = False
        if interruption and phase in {"finish", "resume", "work", "idle", "sleep"}:
            windows.append(_window(interruption, edge))
            interruption = None

        if phase not in {"work", "pause", "resume", "notice"}:
            progress = None
        if edge["source"] == "status":
            pct = edge["progress_pct"]
            if pct is not None and progress and edge["t"] > progress["t"] and pct < progress["progress_pct"]:
                flags.append("progress_drop")
            progress = edge if pct is not None else None

        if phase != "notice":
            previous = None if boundary else phase
            previous_code = None if boundary else edge["code"]
        transitions.append(edge)
        counts.update(flags)

    for start in (pause, interruption):
        if start:
            windows.append(_window(start))
            counts["open_window"] += 1
    # Warning and missing-flag boundaries are stricter here than the aggregate
    # reviewer. Report only the drops visible on these exact transition rows.
    progress_summary = {**aggregate["progress"], "drops": counts["progress_drop"]}
    return {
        "schema": 1, "outcome": "review",
        "recording_end": aggregate["recording_end"], "truncated": aggregate["truncated"],
        "transitions": transitions, "windows": windows, "flag_counts": dict(counts),
        "findings": _findings(counts, aggregate), "progress": progress_summary,
    }
