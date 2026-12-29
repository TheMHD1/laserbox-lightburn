"""Small, deliberately strict parser for the Laserbox LightBurn subset.

The Laserbox HTTP endpoint accepts a G-code *string*, but is not a general
purpose GRBL interpreter.  Keeping parsing here strict rejects unsupported
lines before they can reach the rest of the preview pipeline.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import re
from typing import Dict, Optional, Union


class GCodeParseError(ValueError):
    """Raised when an input line is outside the supported G-code subset."""


@dataclass(frozen=True)
class GCodeCommand:
    code: str
    words: Dict[str, float]
    raw: str
    line_number: Optional[int] = None

    def as_laserbox(self) -> str:
        """Return a canonical line suitable for ``/cnc/cmd``."""
        out = [self.code]
        # This ordering is accepted by the stock application and makes logs
        # deterministic.  U is retained for the motion commands used by the
        # official app.
        order = ("X", "Y", "Z", "U", "P", "S", "F")
        for key in order:
            if key in self.words:
                out.append(f"{key}{_format_number(self.words[key])}")
        return " ".join(out)


@dataclass(frozen=True)
class JobControl:
    action: str
    raw: str
    line_number: Optional[int] = None


@dataclass(frozen=True)
class RealtimeControl:
    action: str
    raw: str


@dataclass(frozen=True)
class SystemQuery:
    query: str
    raw: str


@dataclass(frozen=True)
class ModalControl:
    code: str
    raw: str


ParsedLine = Optional[Union[GCodeCommand, JobControl, RealtimeControl, SystemQuery, ModalControl]]

_NUMBER = r"[+-]?(?:(?:\d+(?:\.\d*)?)|(?:\.\d+))(?:[eE][+-]?\d+)?"
_WORD = re.compile(rf"([A-Za-z])({_NUMBER})")
_COMMAND = re.compile(r"^(G|M)(\d+)", re.IGNORECASE)
_CONTROLS = {
    "START": "start",
    "JOB START": "start",
    "@START": "start",
    "%START": "start",
    "PAUSE": "pause",
    "JOB PAUSE": "pause",
    "@PAUSE": "pause",
    "%PAUSE": "pause",
    "STOP": "stop",
    "JOB STOP": "stop",
    "@STOP": "stop",
    "%STOP": "stop",
    "CANCEL": "stop",
    "JOB CANCEL": "stop",
    "@CANCEL": "stop",
    "%CANCEL": "stop",
}


def _format_number(value: float) -> str:
    if not math.isfinite(value):
        raise GCodeParseError("non-finite numeric value")
    if value == 0:
        return "0"
    # 12 significant places avoids adding float noise while retaining useful
    # precision for coordinates.  Exponents are expanded because a few old
    # Laserbox firmware versions reject scientific notation.
    text = format(value, ".12f").rstrip("0").rstrip(".")
    return text if text not in ("-0", "") else "0"


def _strip_comments(line: str) -> str:
    # Strip semicolon comments first, then balanced parenthetical comments.
    line = line.split(";", 1)[0]
    result = []
    depth = 0
    for char in line:
        if char == "(":
            depth += 1
        elif char == ")":
            if depth == 0:
                raise GCodeParseError("unmatched ')' comment")
            depth -= 1
        elif depth == 0:
            result.append(char)
    if depth:
        raise GCodeParseError("unterminated parenthetical comment")
    return "".join(result).strip()


def parse_line(line: str, line_number: Optional[int] = None) -> ParsedLine:
    """Parse one supported G-code or bridge job-control line.

    Supported machine words are ``G0``, ``G1``, ``G4``, ``M3``, ``M4``, ``M5``,
    ``M6``, ``M7``, ``M8``, ``M9``, ``M17``, ``M18``, ``M19``, ``M34`` and ``M105``. ``G90``, ``G21``, ``G94``, ``M2`` and
    ``M30`` are handled as modal or job controls. Motion permits X/Y/Z/U/S/F,
    dwell permits P, and the stock auxiliary commands use their documented P or
    S field. Leading line numbers and numeric checksums are ignored after syntax
    validation. Any
    other command, word, duplicate word, or trailing junk raises
    :class:`GCodeParseError`.
    """
    if not isinstance(line, str):
        raise TypeError("G-code line must be text")
    original = line.rstrip("\r\n")
    clean = _strip_comments(original).strip()
    if not clean:
        return None
    clean = re.sub(r"^N\d+\s+", "", clean, flags=re.IGNORECASE)
    if "*" in clean:
        candidate, checksum = clean.rsplit("*", 1)
        if checksum.strip().isdigit():
            clean = candidate.strip()
    realtime = {"?": "status", "!": "pause", "~": "resume", "\x18": "reset"}
    if clean in realtime:
        return RealtimeControl(realtime[clean], original)
    if clean in {"$I", "$$", "$G"}:
        return SystemQuery(clean, original)
    if clean in {"G90", "G21", "G94"}:
        return ModalControl(clean, original)
    if clean in {"M2", "M30"}:
        return ModalControl(clean, original)
    control = _CONTROLS.get(re.sub(r"\s+", " ", clean.upper()))
    if control:
        return JobControl(control, original, line_number)

    match = _COMMAND.match(clean)
    if not match:
        raise GCodeParseError(f"unsupported command: {clean!r}")
    command = f"{match.group(1).upper()}{int(match.group(2))}"
    if command not in {"G0", "G1", "G4", "M3", "M4", "M5", "M6", "M7", "M8", "M9", "M17", "M18", "M19", "M34", "M105"}:
        raise GCodeParseError(f"unsupported command: {command}")
    tail = clean[match.end():]
    words: Dict[str, float] = {}
    pos = 0
    for token in _WORD.finditer(tail):
        if tail[pos:token.start()].strip():
            raise GCodeParseError(f"invalid token in line: {clean!r}")
        key = token.group(1).upper()
        if key in words:
            raise GCodeParseError(f"duplicate word {key}")
        try:
            value = float(token.group(2))
        except ValueError as exc:  # pragma: no cover - regex prevents this
            raise GCodeParseError("invalid numeric value") from exc
        if not math.isfinite(value):
            raise GCodeParseError("non-finite numeric value")
        if key in {"P", "S", "F"} and value < 0:
            raise GCodeParseError(f"{key} cannot be negative")
        words[key] = value
        pos = token.end()
    if tail[pos:].strip():
        raise GCodeParseError(f"invalid token in line: {clean!r}")

    if command in {"G0", "G1"}:
        allowed = {"X", "Y", "Z", "U", "S", "F"}
    elif command == "G4":
        allowed = {"P"}
    elif command in {"M6", "M17"}:
        allowed = {"P"}
    elif command in {"M7", "M8", "M9"}:
        allowed = set()
    elif command == "M105":
        allowed = set()
    else:
        allowed = {"S"}
    unknown = set(words) - allowed
    if unknown:
        raise GCodeParseError(f"unsupported word(s): {', '.join(sorted(unknown))}")
    if command in {"G0", "G1"} and not words:
        raise GCodeParseError(f"{command} requires an axis or feed/power word")
    if command == "G4" and set(words) != {"P"}:
        raise GCodeParseError("G4 requires exactly one P dwell value")
    if command in {"M6", "M17", "M18", "M34"} and len(words) != 1:
        raise GCodeParseError(f"{command} requires exactly one supported parameter")
    if command in {"M5", "M7", "M8", "M9"} and words:
        raise GCodeParseError(f"{command} does not accept parameters")
    if command in {"M3", "M4"} and "S" not in words:
        raise GCodeParseError(f"{command} requires an explicit S power value")
    if command == "M6" and words.get("P") != 1:
        raise GCodeParseError("only M6 P1 is supported")
    return GCodeCommand(command, words, original, line_number)


def parse_gcode_line(line: str, line_number: Optional[int] = None) -> Optional[GCodeCommand]:
    """Compatibility helper that rejects bridge controls and returns G-code."""
    parsed = parse_line(line, line_number)
    if parsed is None:
        return None
    if isinstance(parsed, JobControl):
        raise GCodeParseError("job controls are not G-code commands")
    return parsed
