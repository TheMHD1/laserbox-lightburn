"""Read-only interpretation of a bounded Connect Observation export.

All times refer to sightings in this log. The review describes reported states,
events and gaps without assuming job identity.
"""
from __future__ import annotations

from collections import Counter

from ..status_ws import STATE_MAP
from .events import EVENT_NAMES, MAX_AGE, PERIPHERALS
from .observation import MAX_ROWS, MAX_TIME


# EventJournal records labels, never raw frames. Only exact matches may leave
# the review, even when a caller supplies an edited report.
_PHASES = {
    "prep": {"P_ONLINE_READY_WORK"},
    "work": {"P_WORKING", "P_OFFLINE_BEGIN", "P_AUTOWORKING", "Wx03 Offline start"},
    "pause": {"P_HUNG", "Wx05 Pause"},
    "resume": {"Wx04 Resume"},
    "finish": {"P_FINISH", "Wx09 0 End, outcome unknown"},
    "reset": {"P_RESET", "Wx06 Reset", "Wx06 reset"},
    "ownership": {"Wx11 ownership change"},
    "focus": {"P_FOCUS", "Wx10 0 Focusing", "Wx10 1 Focus report", "Wx10 2 Focus failed"},
    "error": {"P_ERROR"},
    "abnormal_end": {"Wx09 1 Abnormal end"},
}
_PHASE = {code: name for name, codes in _PHASES.items() for code in codes}
_GAPS = {"status": {"sampling_gap", "offline"}, "websocket": {"heartbeat_gap", "disconnected"}}
_PROGRESS_STATES = {"P_WORKING", "P_AUTOWORKING", "P_HUNG"}
_READINGS = {"water_c", "cpu_c", "progress_pct"}
# Observation.status records a sampling_gap beyond five seconds. Event
# timestamps and the summary duration have different rounding precision.
_STATUS_WINDOW = 5
_ROUNDING = .051
_PERIPHERALS = {item[0] for item in PERIPHERALS.values()} | {"Water leak", "CPU temperature"}
_WARNINGS = {
    "Wx01 Lid open", "Wx10 2 Focus failed", "Wx13 Maintenance", "Wx13",
    *_PHASES["reset"], *_PHASES["ownership"], *_PHASES["error"], *_PHASES["abnormal_end"],
    *(name + " warning" for name in _PERIPHERALS),
}
_EVENTS = _WARNINGS | {f"{key} {name}" for key, name in EVENT_NAMES.items()} | {
    name + " clear" for name, _, good in PERIPHERALS.values() if good
}


def _bounded(value, low, high):
    return type(value) in (int, float) and low <= value <= high


def _validated(report):
    if (type(report) is not dict or type(report.get("schema")) is not int
            or report["schema"] != 1):
        raise ValueError("Expected a version 1 observation export.")
    summary, rows = report.get("summary"), report.get("events")
    if (type(summary) is not dict or type(rows) is not list or len(rows) > MAX_ROWS
            or summary.get("state") not in ("finished", "time_limit", "row_limit")
            or type(summary.get("rows")) is not int or summary["rows"] != len(rows)
            or not _bounded(summary.get("seconds"), 0, MAX_TIME)
            or type(summary.get("heartbeats")) is not int or not 0 <= summary["heartbeats"] < 2**31):
        raise ValueError("Expected a closed, bounded observation log.")
    if ((summary["state"] == "row_limit") != (len(rows) == MAX_ROWS)
            or (summary["state"] == "time_limit" and summary["seconds"] != MAX_TIME)):
        raise ValueError("Observation limit does not match the recording.")
    # Summary is rounded to tenths, event times to milliseconds.
    previous = 0
    last_sample = None
    latest = min(MAX_TIME, summary["seconds"] + _ROUNDING)
    for row in rows:
        if (type(row) is not dict or not _bounded(row.get("t"), previous, latest)
                or row.get("source") not in ("status", "websocket", "user")
                or type(row.get("code")) is not str or type(row.get("warning", False)) is not bool):
            raise ValueError("Invalid or out-of-order observation.")
        source, code = row["source"], row["code"]
        sample = source == "status" and (code in STATE_MAP or code == "unknown")
        event = source == "websocket" and code not in _GAPS["websocket"]
        if ((source == "user") != (code == "marker")
                or (source == "status" and not sample and code not in _GAPS["status"])
                or (event and (code in _GAPS["status"] or code == "unknown"))
                or (not sample and _READINGS.intersection(row))
                or (not event and "warning" in row)
                or ("gap_s" in row and code not in ("heartbeat_gap", "sampling_gap"))):
            raise ValueError("Observation fields do not match the recorded source.")
        if source == "status":
            if code == "sampling_gap":
                last_sample = None
            else:
                if last_sample is not None and row["t"] - last_sample > _STATUS_WINDOW + .001:
                    raise ValueError("Missing status gap in the observation log.")
                last_sample = row["t"]
        previous = row["t"]
    return summary, rows


def _temperature(readings):
    values = [value for _, _, value in readings]
    delta = None
    if readings:
        first_segment, first_time, first = readings[0]
        last_segment, last_time, last = readings[-1]
        if first_segment is not None and first_segment == last_segment and first_time < last_time:
            delta = round(last - first, 3)
    trend = "unknown"
    if delta is not None:
        trend = "rising" if delta > 0 else "falling" if delta < 0 else "flat"
    return {"samples": len(values), "first": values[0] if values else None,
            "last": values[-1] if values else None, "min": min(values, default=None),
            "max": max(values, default=None), "delta": delta, "trend": trend}


def _findings(result):
    seen = result["seen"]
    states = {span["state"] for span in result["state_intervals"]}
    notes = []
    if result["truncated"]:
        limit = "row" if result["recording_end"] == "row_limit" else "time"
        notes.append(f"Recording stopped at the {limit} limit. Later events may be missing.")
    if result["summary_mismatch"]:
        notes.append("Summary counts are missing or disagree with the rows. Counts below use the rows.")
    if result["warning_mismatches"]:
        notes.append("Some event warning flags are missing or conflict with their labels.")
    if result["invalid_readings"]:
        notes.append("Some readings were invalid or inconsistent with the reported state and were omitted.")
    if not states:
        notes.append("No recognized machine state was recorded.")
    elif states == {"P_IDLE"}:
        notes.append("P_IDLE was the only recognized machine state.")
    if seen["prep"]:
        notes.append("Online preparation was reported.")
    if seen["work"]:
        notes.append("Work labels can also appear during initialization, resume or measurement.")
    if seen["pause"]:
        notes.append("A pause was reported.")
    if seen["resume"]:
        notes.append("A resume event was recorded.")
    if seen["focus"]:
        notes.append("Focus activity was reported.")
    if seen["finish"]:
        notes.append("A finish label can follow a reset, preparation error or measurement.")
    if result["possible_interruption"]:
        notes.append("Possible interruption. The log cannot tie events to a specific job.")
    if result["activity_coverage_lost"]:
        notes.append("Observation of activity was interrupted. Later labels may refer to a different job.")
    if result["activity_unresolved"]:
        notes.append("The log ends without a matching end label for the latest activity.")
    if result["warnings"]:
        notes.append("Recorded warnings include " + ", ".join(result["warning_counts"]) + ".")
    if result["discontinuities"]:
        notes.append("Observation gaps may hide state changes.")
    if result["stream_silences"]:
        notes.append("WebSocket frames were over four seconds apart with no recorded heartbeats.")
    if result["unclassified"]:
        notes.append("Some states or events could not be classified.")
    if result["lid_pairs"]:
        seconds = result["lid_pairs"][-1]["duration_s"]
        notes.append(f"The last paired lid open and close reports were {seconds:.3f} s apart.")
    if result["unmatched_opens"] or result["unmatched_closes"]:
        notes.append("Some lid events have no matching event in the same observation segment.")
    progress = result["progress"]
    if progress["samples"]:
        notes.append(f"Reported progress peaked at {progress['max_pct']:g}%. "
                     "A high value or a drop cannot confirm completion.")
    for key, label in (("water_c", "Water"), ("cpu_c", "CPU")):
        readings = result["temperature"][key]
        if readings["delta"] is not None:
            notes.append(f"{label} temperature went from {readings['first']:g} to "
                         f"{readings['last']:g} °C between samples.")
        elif readings["samples"] >= 2:
            notes.append(f"{label} temperature readings lack a continuous time span for comparison.")
    if result["confidence"] == "limited":
        notes.append("State coverage is limited. Transitions may be missing.")
    notes.append("Reported labels are not tied to a specific job.")
    return notes


def review_log(report: dict) -> dict:
    """Summarize Observation.change('export') without mutating or retaining it."""
    summary, rows = _validated(report)
    seen = dict.fromkeys(_PHASES, False)
    warnings, gaps = Counter(), Counter()
    intervals, pairs, progress = [], [], []
    temperatures = {"water_c": [], "cpu_c": []}
    samples = unknown = opens = closes = 0
    segment = drops = invalid_readings = warning_mismatches = stream_silences = 0
    opened = current = prior_progress = last_frame = None
    pending = interrupted = coverage_lost = False
    for row in rows:
        source, code, t = row["source"], row["code"], row["t"]
        if source == "user":
            continue
        gap = code in _GAPS[source]
        silence = False
        if source == "websocket":
            # With zero heartbeats the recorded frames expose periods of
            # silence even when no heartbeat_gap was emitted.
            silence = (not gap and not summary["heartbeats"] and last_frame is not None
                       and t - last_frame > MAX_AGE + .001)
            stream_silences += silence
            last_frame = None if gap else t

        # A known warning remains adverse if its boolean was stripped.
        # A contradictory "clear" must never resolve an open.
        recognized = code in STATE_MAP or code in _EVENTS
        if source == "websocket" and recognized and row.get("warning") != (code in _WARNINGS):
            warning_mismatches += 1
            if row.get("warning"):
                recognized = False
        if gap or silence or not recognized:
            segment += 1
            current = opened = prior_progress = None
            interrupted |= pending
            coverage_lost |= pending
        if gap:
            gaps[code] += 1
            if code == "offline":
                samples += 1
            continue
        if source == "status":
            samples += 1
            for key, values in temperatures.items():
                value = row.get(key)
                if type(value) in (float, int) and -1e6 < value < 1e6:
                    values.append((segment if recognized else None, t, value))
                elif value is not None:
                    invalid_readings += 1
            value = row.get("progress_pct")
            if code in _PROGRESS_STATES and _bounded(value, 0, 100):
                if prior_progress and prior_progress[0] < t and value < prior_progress[1]:
                    drops += 1
                progress.append(value)
                prior_progress = t, value
            else:
                invalid_readings += value is not None
                prior_progress = None

        if not recognized:
            unknown += 1
            if row.get("warning"):
                warnings["other"] += 1
            continue
        if code in STATE_MAP:
            if current is None or current["state"] != code:
                current = {"state": code, "start_s": t, "end_s": t, "samples": 0}
                intervals.append(current)
            current["end_s"] = t
            current["samples"] += 1

        if code == "Wx01 Lid open":
            opens += 1
            opened = t
        elif code == "Wx02 Lid closed":
            closes += 1
            if opened is not None:
                pairs.append({"open_s": opened, "close_s": t, "duration_s": round(t - opened, 3)})
                opened = None

        phase = _PHASE.get(code)
        if ((code in STATE_MAP and code not in _PROGRESS_STATES)
                or phase in ("finish", "abnormal_end", "reset", "ownership", "error", "focus")
                or code in ("Wx03 Offline start", "Wx07 Sleep", "Wx08 Wake")):
            prior_progress = None
        # A transition can fall entirely between HTTP samples. Do not span
        # e.g. a reported pause with a single P_WORKING interval.
        if code not in STATE_MAP and (phase or code in ("Wx07 Sleep", "Wx08 Wake")):
            current = None
        if phase:
            seen[phase] = True
        if code in _WARNINGS or row.get("warning"):
            warnings[code] += 1
            interrupted |= pending
        if phase in ("reset", "ownership", "error", "abnormal_end"):
            interrupted = True
        if phase == "ownership":
            coverage_lost |= pending
        if phase in ("prep", "work", "pause", "resume"):
            pending = True
        elif phase in ("finish", "abnormal_end", "reset"):
            pending = False
        elif code in ("P_IDLE", "P_SLEEP", "Wx07 Sleep") and pending:
            interrupted = True
            pending = False

    totals = {"warnings": warnings.total(), "interruptions": gaps.total(), "status_samples": samples}
    summary_mismatch = any(type(summary.get(key)) is not int or summary[key] != value
                           for key, value in totals.items())
    truncated = summary["state"] != "finished"
    confidence = "observed"
    if not intervals:
        confidence = "insufficient"
    elif (gaps or unknown or truncated or not summary["heartbeats"] or not samples
          or summary_mismatch or warning_mismatches or invalid_readings
          or intervals[0]["start_s"] > _STATUS_WINDOW
          or summary["seconds"] - intervals[-1]["end_s"] > _STATUS_WINDOW + _ROUNDING
          or intervals[0]["start_s"] == intervals[-1]["end_s"]):
        confidence = "limited"

    result = {
        "schema": 1, "seconds": summary["seconds"], "heartbeats": summary["heartbeats"],
        "recording_end": summary["state"], "truncated": truncated, "summary_mismatch": summary_mismatch,
        "warning_mismatches": warning_mismatches, "invalid_readings": invalid_readings,
        "status_samples": samples, "state_intervals": intervals, "seen": seen,
        "warnings": warnings.total(), "warning_counts": dict(warnings),
        "discontinuities": gaps.total(), "gap_counts": dict(gaps), "unclassified": unknown,
        "stream_silences": stream_silences,
        "temperature": {key: _temperature(values) for key, values in temperatures.items()},
        "progress": {"samples": len(progress), "first_pct": progress[0] if progress else None,
                     "last_pct": progress[-1] if progress else None, "max_pct": max(progress, default=None),
                     "drops": drops},
        "lid_pairs": pairs, "unmatched_opens": opens - len(pairs), "unmatched_closes": closes - len(pairs),
        "possible_interruption": interrupted, "activity_unresolved": pending,
        "activity_coverage_lost": coverage_lost, "confidence": confidence,
    }
    result["findings"] = _findings(result)
    return result
