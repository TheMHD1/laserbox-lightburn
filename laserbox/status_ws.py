"""Offline parser for Laserbox's 8081 binary status messages.

The official worker exposes a 10-byte application header. Header offsets 6 and
8 carry the main and child command bytes. The payload is surfaced as text by
the stock application. This module deliberately preserves unknown frames and
never treats them as a safe/idle state.
"""
from __future__ import annotations
from dataclasses import dataclass
from typing import Optional
import json

STATE_MAP = {
    "P_IDLE": "Idle",
    "P_NONE": "Alarm",
    "P_SLEEP": "Sleep",
    "P_FINISH": "Hold",
    "P_EXIT_SLEEP": "Alarm",
    "P_WORKING": "Run",
    "P_OFFLINE_BEGIN": "Run",
    "P_ONLINE_READY_WORK": "Hold",
    "P_AUTOWORKING": "Run",
    "P_HUNG": "Hold",
    "P_FOCUS": "Run",
    "P_ERROR": "Alarm",
    "P_RESET": "Alarm",
}


HEADER_SIZE = 10
HEARTBEAT_MAIN = 10
HEARTBEAT_CHILD = 20

@dataclass(frozen=True)
class StatusFrame:
    main_command: int
    child_command: int
    payload: bytes
    text: str
    heartbeat: bool
    state: Optional[str]

    @property
    def known(self) -> bool:
        return self.heartbeat or self.state is not None


def parse_status_frame(message: bytes) -> StatusFrame:
    if not isinstance(message, (bytes, bytearray, memoryview)):
        raise TypeError("status message must be bytes-like")
    raw = bytes(message)
    if len(raw) < HEADER_SIZE:
        raise ValueError(f"status frame is shorter than {HEADER_SIZE} bytes")
    payload = raw[HEADER_SIZE:]
    main = raw[6]
    child = raw[8]
    text = payload.decode("utf-8", "replace")
    heartbeat = main == HEARTBEAT_MAIN and child == HEARTBEAT_CHILD
    value = text.strip("\x00 \r\n\t")
    if value.startswith("{"):
        try:
            value = json.loads(value).get("STATUS")
        except ValueError:
            value = None
    state = value if not heartbeat and isinstance(value, str) and value in STATE_MAP else None
    return StatusFrame(main, child, payload, text, heartbeat, state)


def lightburn_state(frame: StatusFrame) -> str:
    """A heartbeat cannot establish a machine state by itself."""
    return STATE_MAP.get(frame.state, "Alarm") if not frame.heartbeat else "Alarm"
