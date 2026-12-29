"""What this program can say, for `laserbox doctor`.

public() turns any text into one that may be posted in public. It is an allow list, not a
search for secrets. The sentences of this program are read from its own source files. A text
is shown only as far as it is one of them. Everything a sentence was filled in with, such as
an address, a name or a path, is replaced, unless it is a short number or a known word.

KNOWN turns lines of the driver's log into plain words with one next step.
"""
from __future__ import annotations

import ast
import builtins
from functools import lru_cache
import ipaddress
import os
from pathlib import Path
import re

PACKAGE = Path(__file__).parent

# What the log can say -> what it means, what to do. The first match counts.
KNOWN = (
    (r"No route to host|Errno 65\b", "The system did not let the driver reach the Laserbox.",
     "On a Mac, allow Local Network for this program in System Settings, Privacy & Security."),
    (r"STOP NOT CONFIRMED|Stop did not reach it|cancel(ling)? was not confirmed", "A Stop was not confirmed by the Laserbox.",
     "Look at the machine. Open the lid or switch it off if anything still moves."),
    (r"PAUSE NOT CONFIRMED", "A Pause was not confirmed by the Laserbox.",
     "Look at the machine. The lid always pauses it."),
    (r"copy job of its own and does not stop", "The Laserbox copied lines from the bed and did not stop.",
     "Open the lid. Never press the button when no job is waiting."),
    (r"button was pressed with no job waiting", "The button was pressed with no job waiting. The driver stopped the copy.",
     "Press the button only when a job is waiting."),
    (r"Lost contact with the Laserbox during a job", "The connection was lost during a job. The job goes on without it.",
     "Check the cable or the Wi-Fi. USB is the safest choice."),
    (r"Another program (has taken|took) over", "Another program took over the Laserbox.",
     "Quit the original Laserbox app and any second driver."),
    (r"Upload failed", "A job could not be uploaded.", "Check the connection and send the job again."),
    (r"[Aa]ddress already in use|Errno (48|98)\b|WinError 10048", "A port of this program was already in use.",
     "Quit the other program or the second driver. Then start again."),
    (r"No space left|Errno 28\b", "The disk is full.", "Free some space."),
    (r"Permission denied|Errno 13\b|WinError 5\b", "A file or folder could not be opened.",
     "Check that the program's folder belongs to you."),
    (r"reports a fault|\((P_ERROR|P_RESET)\)", "The Laserbox reported a fault.",
     "Look at the machine. Most faults end only when it is switched off and on."),
    (r"Lost the Laserbox event connection", "The driver could not watch the lid for a while.",
     "Check the cable. Open and close the lid once."),
    (r"(Laserbox is|does) not answer", "The Laserbox did not answer for a while.", "Check its power and its cable."),
    (r"dashboard connection is not available", "The dashboard cannot talk to the driver.", "Run: laserbox run"),
    (r"incomplete job discarded|program before this one never ended", "LightBurn sent only a part of a job.",
     "Send the job again."),
    (r"Traceback \(most recent call last\)|internal error", "The program had an error of its own.",
     "Make a report with laserbox doctor --report and open an issue."),
)

# Short answers that are too short to be told from a name by their length alone.
WORDS = frozenset("on off open closed normal homing fault ok enable disable yes no unknown not set "
                  "not_connected airflow_low opened job stop pause usb network tested untested refused "
                  "USB Python Driver Dashboard LightBurn Lid".split()) | {"not set"}
NUMBER = re.compile(r"-?\d{1,3}(\.\d{1,3})?")        # longer ones could be a PIN or a part of an address
CODE = re.compile(r"P_[A-Z]{2,12}(_[A-Z]{2,12}){0,3}|[QW]x\d\d( \d)?")
FIRMWARE = re.compile(r"\d{1,2}(\.\d{1,3}){2,4}(\.ht\d{1,2})?")
VARIANT = re.compile(r"V(\d|_(low|high)(_[A-Z]{2}\d{3})?)")
PORTS = frozenset("20003 20004 20005 20006 20080 8080 8081 8329".split())
SYSTEM = re.compile(r"\[((?:Errno|WinError) \d{1,5})\] (.*)")
END = r"(?<=[.!?]) (?=\S)"      # the space between two sentences
MAX_TEXT = 1000


def _parts(node):
    """A sentence in the source as fixed texts, and None where something is filled in."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.JoinedStr):
        return [part for value in node.values for part in (_parts(value) if isinstance(value, ast.Constant) else [None])]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _parts(node.left) + _parts(node.right)
    return [None]


def _joined(parts):
    """Neighbouring fixed texts, and neighbouring gaps, become one."""
    found = []
    for part in parts:
        if part is None:
            if not found or found[-1] is not None:
                found.append(None)
        elif part:
            if found and found[-1] is not None:
                found[-1] += part
            else:
                found.append(part)
    return tuple(found)


def _single(parts):
    """The same, cut after each full stop."""
    found = [[]]
    for part in parts:
        for i, piece in enumerate(re.split(END, part) if part else [part]):
            if i:
                found.append([])
            found[-1].append(piece)
    return [_joined(one) for one in found]


def _sentence(parts):
    """Enough fixed words to be a sentence of ours, not a key or a file name."""
    fixed = " ".join(p for p in parts if p)
    lead = len(parts) == 2 and parts[1] is None and re.fullmatch(r"[A-Za-z ]{4,20}: ", parts[0] or "")
    return bool(lead) or sum(c.isalpha() for c in fixed) >= 7 and " " in fixed.strip()


@lru_cache(maxsize=1)
def sentences():
    """Every sentence of this program, those with the most fixed text first."""
    found, words = set(), {"Lid opened.", "Lid closed."}
    for path in sorted((*PACKAGE.glob("*.py"), *PACKAGE.glob("connect/*.py"))):
        try:
            tree = ast.parse(path.read_text("utf-8"))
        except (OSError, ValueError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.Constant, ast.JoinedStr, ast.BinOp)):
                parts = _joined(_parts(node))
                found.update(filter(_sentence, (parts, *_single(parts))))
                if len(parts) == 1 and parts[0] and re.fullmatch(r"[A-Z][a-z]{2,15}\.", parts[0]):
                    words.add(parts[0])      # "Paused." and the like
    return (tuple(sorted(found, key=lambda parts: -sum(len(p) for p in parts if p))), frozenset(words))


def _gaps(parts, text):
    """What was filled in, or None when the text is not this sentence."""
    gaps, at = [], 0
    for i, part in enumerate(parts):
        if part is None:
            continue
        last = i == len(parts) - 1
        start = len(text) - len(part) if last else text.find(part, at) if i else 0
        if start < at or not text.startswith(part, start) or i == 0 and start:
            return None
        if i:
            gaps.append(text[at:start])
        at = start + len(part)
    if parts[-1] is None:
        gaps.append(text[at:])
    elif at != len(text):
        return None
    return gaps


def _gap(text, depth):
    """One filled in value, as far as it may be shown."""
    bare = text.strip()
    if (not bare or bare in WORDS or bare in PORTS or NUMBER.fullmatch(bare) or CODE.fullmatch(bare)
            or bare in sentences()[1] or VARIANT.fullmatch(bare)):
        return text
    if firmware(bare):
        return text
    error = getattr(builtins, bare, None)
    if isinstance(error, type) and issubclass(error, BaseException):
        return text                          # the name of an error, such as TimeoutError
    if found := SYSTEM.fullmatch(bare):
        known = found[2] in {os.strerror(n) for n in range(1, 140)}
        return bare if known else f"[{found[1]}] [{len(found[2])} characters]"
    try:
        ipaddress.ip_address(bare.rstrip("."))
        return "[address]"
    except ValueError:
        pass
    return public(text, depth + 1)


def firmware(text):
    """A version number of the machine, or None. One that could be an address is not accepted."""
    if not isinstance(text, str) or not FIRMWARE.fullmatch(text):
        return None
    try:
        ipaddress.ip_address(text)
        return None
    except ValueError:
        return text


def _whole(text, depth):
    for parts in sentences()[0]:
        if max((p for p in parts if p), key=len) not in text:
            continue
        gaps = _gaps(parts, text)
        if gaps is not None:
            gaps = iter(gaps)
            return "".join(part if part is not None else _gap(next(gaps), depth) for part in parts)
    return None


def public(text, depth=0):
    """The text as far as this program could have written it. The rest becomes its length."""
    text = str(text)
    hidden = f"[{len(text)} characters]"
    if len(text) > MAX_TEXT or depth > 4 or not text.isprintable():
        return hidden
    found = _whole(text, depth)
    if found is not None:
        return found
    pieces = re.split(END, text)
    if len(pieces) == 1:
        return text if text in sentences()[1] else hidden
    shown = [_whole(piece, depth) or (piece if piece in sentences()[1] else None) for piece in pieces]
    if not any(shown):
        return hidden
    return " ".join(f"[{len(piece)} characters]" if show is None else show for piece, show in zip(pieces, shown))


def explain(text):
    """(meaning, next step) of a log line that tells of a problem, or None."""
    return next(((meaning, step) for shape, meaning, step in KNOWN if re.search(shape, text)), None)
