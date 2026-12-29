"""Loopback camera feeds. Every frame starts with the USB reader's idle check."""
from __future__ import annotations

from functools import lru_cache
import re
import threading
import time

from ..camera import CameraError
from ..stock_camera import StockPlane
from .device import Offline


class CameraFeeds:
    """The URL fixes the thickness in tenths of a millimetre.

    Changing the dashboard's display must never change an existing LightBurn
    calibration or the dimensions of a feed it already has open. Only /editor/auto/
    follows the material: it uses the thickness set in the live driver.
    """
    def __init__(self, device, support=None, *, journal=None, thickness=None):
        self.thickness = thickness or (lambda: None)
        self.busy_until = float("-inf")
        self.device = device
        self.support = support
        self._beam = None
        self.journal = journal
        self.lid_changes = 0
        self.interruptions = 0
        self.counts = {}
        self.clock = time.monotonic
        self.lock = threading.Lock()
        self.render_lock = threading.Lock()
        self.plane = lru_cache(maxsize=3)(self._build)
        self.field = lru_cache(maxsize=1)(self._field)

    def _field(self, tenths):
        from .illumination import from_snapshot
        return from_snapshot(self.support, self.plane(tenths))

    def _build(self, tenths):
        if self.device.grid is None:
            raise CameraError(self.device.no_camera())
        return StockPlane(self.device.grid, tenths/10)

    @staticmethod
    def parse(suffix):
        match = re.fullmatch(r"(?:(view|balanced|editor|editor-balanced)/(auto|0|[1-9][0-9]{0,2})/)?(snapshot\.jpg|stream\.mjpg)", suffix)
        if not match:
            raise ValueError("Unknown camera feed")
        if match[2] == "auto":
            if match[1] != "editor":
                raise ValueError("Only the editor view follows the material")
            return "auto", match[3] == "stream.mjpg", False, True
        tenths = int(match[2]) if match[2] is not None else None
        if tenths is not None and tenths > 210:
            raise ValueError("Height outside the desktop model")
        return (tenths, match[3] == "stream.mjpg", match[1] in ("balanced","editor-balanced"),
                match[1] in ("editor","editor-balanced"))

    def height(self, tenths):
        """The height to use for one frame. An unknown thickness is refused, not guessed."""
        if tenths != "auto":
            return tenths
        mm = self.thickness()
        if mm is None:
            raise Offline("Set the material thickness first.")
        return round(10*mm)

    def _capture_generation(self):
        # Compare and invalidate under one lock for concurrent raw and stock
        # requests. A disconnect can be invisible in the latest lid event.
        with self.lock:
            state = self.journal.snapshot()
            generation = state["lid"]["changes"], state.get("interruptions", 0)
            if generation != (self.lid_changes, self.interruptions):
                if hasattr(self.device, "invalidate_frame"):
                    self.device.invalidate_frame()
                self.lid_changes, self.interruptions = generation
            return generation

    def frame(self, tenths, balanced=False, editor=False):
        if not self.journal:
            return self._render(tenths, balanced, editor)
        before = self._capture_generation()
        if self.journal.lid_alert():
            raise Offline("Camera paused after the lid-open event. Waiting for a close event.")
        result = self._render(tenths, balanced, editor)
        after = self._capture_generation()
        if self.journal.lid_alert() or before[0] != after[0]:
            raise Offline("The lid moved during capture. Request a fresh frame.")
        if before[1] != after[1]:
            raise Offline("The event stream was interrupted during capture. Request a fresh frame.")
        return result

    def beam(self):
        """The saved match between camera and laser, read again when the file changes."""
        from ..shop.align import BeamMap
        path = self.support / "shop" / "beam.json" if self.support else None
        try:
            stamp = path.stat().st_mtime_ns if path else None
        except OSError:
            stamp = None
        if self._beam is None or self._beam[0] != stamp:
            grid = self.device.grid.grid_id
            self._beam = stamp, BeamMap.identity(grid) if stamp is None else BeamMap.open(path, grid)
        return self._beam[1]

    def matched(self, tenths, balanced=False, editor=False):
        """frame() for LightBurn and the page: the editor view lies where the laser marks."""
        data = self.frame(tenths, balanced, editor)
        if not editor or tenths is None or self.support is None:
            return data
        from .matched import bend
        return bend(data, self.beam(), tenths / 10)

    def _render(self, tenths, balanced=False, editor=False):
        if tenths is None:
            return self.device.image()
        if type(tenths) is not int or not 0 <= tenths <= 210:
            raise ValueError("Height outside the desktop model")
        if self.clock() < self.busy_until:
            raise Offline("Camera paused while the machine is asleep, busy or faulted.")
        with self.render_lock:
            try:
                correction = self.field(tenths) if balanced else None
                raw = self.device.image()
                return self.plane(tenths).jpeg(raw, correction=correction, editor=editor)
            except Offline:
                # LightBurn asks every second. Leave the USB line alone during a job.
                self.busy_until = self.clock() + 5
                raise
            except CameraError as exc:
                raise Offline(str(exc)) from exc

    def delivered(self, tenths, stream, browser, *, balanced=False, editor=False):
        """Keep aggregate counts and a description of the last delivered frame."""
        source = ("dashboard" if browser else "client") + ("_raw" if tenths is None else "_view")
        key = source + ("_stream" if stream else "_still")
        if tenths is None:
            variant = "raw"
        elif editor:
            variant = "editor-balanced" if balanced else "editor"
        else:
            variant = "balanced" if balanced else "view"
        with self.lock:
            count = self.counts[key][0] if key in self.counts else 0
            self.counts[key] = count + 1, self.clock(), variant, None if tenths is None else tenths / 10

    def snapshot(self):
        with self.lock:
            now = self.clock()
            return {k: {"frames": n, "age": round(now-t, 1), "last_variant": variant, "last_height_mm": height}
                    for k, (n, t, variant, height) in self.counts.items()}
