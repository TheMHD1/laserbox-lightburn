"""Bounded, read-only LightBurn console replies from local Connect snapshots."""
from __future__ import annotations

import re

from ..status_ws import STATE_MAP

CONSOLE_REQUESTS = (b"$LB", b"$LBSTATUS", b"$LBHELP")
_VERSION = re.compile(r"40\.[0-9]{2}\.[0-9]{3}\.[0-9]{2}(?:\.(?:ht[0-9]{1,2}|[0-9]{3}))?")


def _fields(value):
    return value if type(value) is dict else {}


def _label(value, allowed):
    return value if type(value) is str and len(value) <= 32 and value in allowed else "unknown"


def _version(value):
    return value if type(value) is str and _VERSION.fullmatch(value) else "unknown"


def _reading(value, unit, digits, minimum=0, maximum=1_000_000_000):
    if type(value) not in (float, int) or not minimum <= value <= maximum:
        return "unknown"
    return f"{value:.{digits}f} {unit}"


def _event_lines(journal):
    events = _fields(journal)
    fresh = events.get("fresh")
    stream = "fresh" if fresh is True else "stale" if fresh is False else "unknown"
    lid = _fields(events.get("lid"))
    event = _label(lid.get("last_event"), ("open", "closed"))
    if event == "unknown":
        return [f"Event stream {stream}. Last lid event unknown."]
    age = _reading(lid.get("age"), "s", 2)
    continuity = "continuous" if fresh is True and lid.get("continuous") is True else "continuity not confirmed"
    return [f"Event stream {stream}, {continuity}.", f"Last lid event {event}, age {age}."]


def _device_lines(status):
    if status.get("online") is not True:
        return ["USB status unavailable."]
    state = _label(status.get("state"), STATE_MAP)
    head = _label(status.get("head"), ("normal", "homing"))
    water = _reading(status.get("water"), "C", 2, -273.15, 999)
    cpu = _reading(status.get("cpu"), "C", 2, -273.15, 999)
    hours = _fields(status.get("hours"))
    checks = _fields(status.get("checks"))
    flags = [key + " " + _label(checks.get(key), ("enable", "disable"))
             for key in ("drawer", "filter", "purifier")]
    versions = _fields(status.get("versions"))
    lines = [
        f"USB state {state}.",
        f"Water {water}, CPU {cpu}",
        f"Homing label {head}.",
        f"Tube {_reading(hours.get('tube'), 'h', 1)}",
        "Check settings - " + ", ".join(flags),
    ]
    if "run_on_seconds" in status:
        seconds = status["run_on_seconds"]
        run_on = f"{seconds} s" if type(seconds) is int and 5 <= seconds <= 120 else "unknown"
        lines.append("Purifier run-on setting " + run_on)
    lines.extend([
        f"H3 {_version(versions.get('master_h3_img'))}, service {_version(status.get('package'))}",
        f"ST407 {_version(versions.get('motion_st407_app'))}, GD330 {_version(versions.get('rgb_gd330_app'))}, "
        f"ST103 {_version(versions.get('device_st103_app'))}",
    ])
    return lines


def console_reply(value: bytes, status: dict, journal: dict | None) -> bytes | None:
    """Handle an exact, isolated uppercase request. Never echo untrusted text."""
    if type(value) is not bytes or value not in CONSOLE_REQUESTS:
        return None
    lines = ["Laserbox - read-only preview console"]
    if value == b"$LBHELP":
        lines.extend([
            "$LB or $LBSTATUS shows USB readings and the last lid event.",
            "$LBHELP shows this help.",
            "Readings are shown as reported by the controller.",
        ])
    else:
        lines.extend(_device_lines(_fields(status)))
        lines.extend(_event_lines(journal))
    return b"".join(f"[MSG:{line}]\r\n".encode("ascii") for line in lines) + b"ok\r\n"
