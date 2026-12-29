"""Serve the real Connect dashboard against synthetic, in-memory test data."""
from __future__ import annotations

import argparse
from io import BytesIO
import json
from pathlib import Path
import tempfile
import threading
import time
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont

from laserbox import live_api
from laserbox.connect import server as connect
from laserbox.connect.companion import PROFILE
from laserbox.connect.receiver import PreviewStore
from laserbox.connect.server import Workspace
from laserbox.grid_camera import GridCamera
from laserbox.stock_camera import SIZE


def synthetic_frame():
    """An asymmetric sample board visible in both raw and editor orientation."""
    raw = Image.new("RGB", (2592, 1944), "#11242f")
    sensor = ImageDraw.Draw(raw)
    title = ImageFont.load_default(size=60)
    sensor.text((200, 150), "SYNTHETIC CAMERA     /     RAW", font=title, fill="#a6e4d8")
    plate = Image.new("RGB", SIZE, "#233e49")
    draw = ImageDraw.Draw(plate)
    for x in range(0, SIZE[0], 40):
        draw.line((x, 0, x, SIZE[1]), "#42606a", width=2)
    for y in range(0, SIZE[1], 40):
        draw.line((0, y, SIZE[0], y), "#42606a", width=2)
    draw.rounded_rectangle((160, 120, 1800, 1040), radius=52, fill="#e4c18c", outline="#fff1c9", width=8)
    draw.text((260, 210), "SYNTHETIC CAMERA", font=title, fill="#473421")
    draw.polygon([(280, 500), (435, 345), (590, 500), (495, 500),
                  (495, 770), (375, 770), (375, 500)], fill="#1a625b")
    draw.rectangle((1440, 390, 1650, 890), fill="#be5637")
    for i, color in enumerate(("#233e49", "#fff", "#eeb948")):
        draw.ellipse((740 + 220*i, 765, 895 + 220*i, 920), fill=color)
    raw.paste(plate.transpose(Image.Transpose.ROTATE_180), (200, 300))
    output = BytesIO()
    raw.save(output, format="JPEG", quality=92)
    return output.getvalue()


class FixtureDevice:
    def __init__(self):
        # The same affine sensor mesh used by test_stock_camera.py.
        self.grid = GridCamera.from_dict({
            "type": "second", "focus": 3,
            "points": [[{"x": 200 + 40*i, "y": 300 + 40*j} for i in range(50)] for j in range(30)],
        })
        self.frame = synthetic_frame()

    def image(self):
        return self.frame

    def status(self, force=False):
        return {
            "online": True, "state": "P_IDLE", "grbl": "Idle", "sampled_unix": time.time(),
            "interface": "synthetic", "variant": "Fixture ST407", "package": "Demo",
            "grid": self.grid.grid_id, "progress": None,
            "head": "normal", "cpu": 30, "water": 20, "hours": {"tube": 2, "uptime": 5},
            "checks": {"drawer": "disable", "purifier": "enable", "filter": "disable"},
            "versions": {"master_h3_img": "Demo H3", "motion_st407_app": "Demo ST407",
                         "rgb_gd330_app": "Demo GD330", "device_st103_app": "Demo ST103"},
        }


class FixtureCompanion:
    def status(self, force=False):
        return {
            "paired": True, "online": True, "selected": True, "link": True, "name": PROFILE,
            "profile_matches": True, "shapes": 6, "modified": True, "overlay": {"loaded": False},
            "layers": [{"slot": 0, "mode": "Line", "enabled": True, "speed_mm_s": 17,
                        "peak_pct": 60, "passes": 1, "hidden": False, "sub_layers": False}],
        }

    def details(self):
        return {
            "virtual_position_mm": [0, 0], "stream_state": "idle",
            "xy_step_mm": 5, "xy_rate_mm_s": 10, "speed_pct": 100, "power_pct": 100,
            "layer_slots": 32, "saved_positions": 0, "material_entries": 0,
        }

    def pair(self):
        raise ValueError("Pairing is unavailable in the offline dashboard fixture.")

    def add_design(self, data, extension):
        raise ValueError("The fixture cannot import designs into LightBurn.")


class FixtureLive:
    """A pretend live driver. A test moves it along with POST /jobs names like "to:running"."""

    def __init__(self, frame):
        self.frame, self.began = frame, time.time()
        self.lock = threading.RLock()
        self.log, self.calls = [], []
        self.job = self.last = None
        self.history = [self.build("OLD1", "Name plate", phase=None, outcome="ended", duration_s=95,
                                   message="The Laserbox reports the job has ended.")]
        self.mm, self.source = None, None
        self.gate = {"available": False, "armed": False, "expires_in_s": None, "countdown_s": None,
                     "blocked_reason": None}
        self.lid = "closed"
        self.head = {"x": None, "y": None, "moving": False, "allowed": False}
        self.attended = 0
        self.say("info", None, "Pretend live driver started.")

    def build(self, name, title, **extra):
        return {"id": name, "name": title, "source": "dashboard", "phase": "waiting", "stopping": False,
                "progress_pct": None, "elapsed_s": None, "bounds": [40, 30, 100, 70], "kind": "cut",
                "thickness_mm": 5, "peak_power_pct": 60, "peak_speed_mm_s": 17, "sent_unix": self.began,
                "started_unix": None, "duration_s": None, "outcome": None, "message": None,
                "before_unix": self.began, "after_unix": None, "can_resend": True, **extra}

    def say(self, level, code, text):
        self.log.append({"id": len(self.log) + 1, "unix": time.time(), "level": level, "code": code, "text": text})

    def attending(self):
        self.attended += 1

    def state(self):
        with self.lock:
            job = dict(self.job) if self.job else None
            return {"machine": {"online": True, "state": "P_IDLE", "message": None, "age_s": .4},
                    "lightburn_connected": False, "job": job, "last_job": self.last,
                    "thickness": {"mm": self.mm, "source": self.source, "age_s": 1},
                    "sensors": {"lid": {"value": self.lid, "age_s": .5}, "water_c": {"value": 21.4, "age_s": .4},
                                "drawer": {"value": None, "age_s": None}},
                    "faults": [], "attended_start": dict(self.gate), "head": dict(self.head), "can": ["thickness", "measure", "home", "jog"]}

    def events(self, since):
        return {"events": self.log[since:], "missed": False}

    def end(self, outcome, message, code):
        self.last = {**self.job, "phase": None, "stopping": False, "outcome": outcome, "message": message}
        self.history.insert(0, self.last)
        self.job = None
        self.say("info", code, message)

    def action(self, name, params):
        with self.lock:
            self.calls.append([name, params])
            if name == "stop":
                if self.head["moving"]:
                    self.head.update(moving=False, allowed=False)
                    return "Stop sent."
                if not self.job:
                    raise live_api.Refused("There is no job to stop.")
                self.end("stopped", "Stopped. The Laserbox reports idle.", "job_stopped")
                return "Stop sent."
            if name == "pause":
                self.job["phase"] = "paused"
                return "Pause sent."
            if name == "thickness":
                self.mm, self.source = params["mm"], params["source"]
                return f"Material thickness {self.mm:g} mm."
            if name in ("allow_move", "end_move"):
                self.head.update(allowed=name == "allow_move", moving=False)
            if name == "home":
                self.head["moving"] = True
            if name == "arm_start":
                self.gate.update(armed=True, expires_in_s=600)
            if name == "disarm_start":
                self.gate.update(armed=False, expires_in_s=None, countdown_s=None)
            if name == "start":
                self.gate.update(countdown_s=5)
            return "Done."

    def jobs(self):
        return ([self.job] if self.job else []) + self.history

    def outline(self, job_id):
        return {"powered": [[[40, 30], [100, 30], [100, 70], [40, 70], [40, 30]]], "travel": [], "tolerance_mm": 0}

    def photo(self, job_id, which):
        return self.frame if which == "before" else None

    def submit(self, name, text):
        with self.lock:
            word, _, value = name.removesuffix(".nc").partition(":")
            if word == "to":             # test control, never a real driver feature
                self.job.update(phase=value, progress_pct=42, elapsed_s=12)
            elif word == "gate":
                self.gate["available"] = True
            elif self.mm is None:
                raise ValueError("Set the material thickness first.")
            else:
                self.job = self.build("JOB2", name, thickness_mm=self.mm)
                self.say("info", "job_ready", "Ready. Press the button on the Laserbox.")
            return "JOB2"

    def resend(self, job_id):
        return self.submit("Name plate", "")


PRESETS = {"version": 1, "note": "Fixture, not real settings.", "presets": [
    {"id": "sample-cut", "material": "Sample board", "thickness_mm": 5, "operation": "cut",
     "power_percent": 61, "speed_mm_s": 9, "passes": 2, "source": "fixture"}]}


def serve(port=20103, live=False):
    if not live:
        return serve_dashboard(port, None)
    with tempfile.TemporaryDirectory() as folder:
        private = Path(folder)
        presets = private / "materials.json"
        presets.write_text(json.dumps(PRESETS))
        driver = live_api.LiveAPI(FixtureLive(synthetic_frame()), live_api.load_token(private, create=True), 0,
                                  notify=lambda *text: None)
        threading.Thread(target=driver.serve_forever, args=(.05,), daemon=True).start()
        driver.watcher.water.extend((time.time() - 60*(90-i), 20 + i/30) for i in range(90))
        with patch.object(connect, "MATERIALS", presets):
            serve_dashboard(port, live_api.LiveClient(private, driver.server_port))
        driver.shutdown()
        driver.server_close()


def serve_dashboard(port, live):
    # Keep the actual request handler, preview parser and camera rendering.
    # Disable the separate Mac-only geometry worker even on a developer Mac.
    with Workspace(FixtureDevice(), FixtureCompanion(), PreviewStore(), "synthetic", port=port, live=live) as app:
        app.timeout = .2
        print(app.url, flush=True)
        next_sample = 0.
        while not app.stopping.is_set():
            if time.monotonic() >= next_sample:
                app.journal.record(bytes.fromhex("0000000000000a001400"))
                next_sample = time.monotonic() + 1
            app.handle_request()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=20103, help="HTTP port on 127.0.0.1, or 0 for a free port")
    parser.add_argument("--live", action="store_true", help="also run a pretend live driver on a free port")
    args = parser.parse_args()
    try:
        serve(args.port, args.live)
    except KeyboardInterrupt:
        pass
