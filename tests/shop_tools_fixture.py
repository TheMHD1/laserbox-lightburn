"""The real dashboard with a temporary support folder and a made-up bed, for check_shop_tools.js.

The bed photo shows white paper with a pen drawing and a light sheet with a round hole. LightBurn and
the live driver are pretend ones. Imports are written to imports.json in the folder printed second.
"""
from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
import tempfile
import threading
import time

from PIL import Image, ImageDraw, ImageFilter

from laserbox import live_api
from laserbox.connect.receiver import PreviewStore
from laserbox.connect.server import Workspace
from laserbox.shop.web_printcut import LIVE_DEVICE
from laserbox.stock_camera import SIZE
from tests.dashboard_fixture import FixtureCompanion, FixtureDevice, FixtureLive

PAPER, SHEET = (30, 30, 200, 160), (250, 40, 450, 200)            # mm from the top left


def bed():
    plate = Image.new("RGB", SIZE, (14, 12, 16))
    draw = ImageDraw.Draw(plate)
    mm = lambda *values: [4*v for v in values]
    draw.rectangle(mm(*PAPER), fill=(214, 214, 208))
    draw.line(mm(60, 60, 160, 60, 160, 120, 60, 120, 60, 58), fill=(30, 30, 34), width=5)
    draw.ellipse(mm(90, 75, 120, 105), outline=(30, 30, 34), width=5)
    draw.rectangle(mm(*SHEET), fill=(196, 193, 188))
    draw.ellipse(mm(380, 100, 430, 150), fill=(14, 12, 16))
    raw = Image.new("RGB", (2592, 1944), (14, 12, 16))
    raw.paste(plate.filter(ImageFilter.GaussianBlur(1)).transpose(Image.Transpose.ROTATE_180), (200, 300))
    data = BytesIO()
    raw.save(data, "JPEG", quality=92)
    return data.getvalue()


class Device(FixtureDevice):
    def __init__(self):
        super().__init__()
        self.frame = bed()


class Companion(FixtureCompanion):
    """LightBurn with the live device chosen. Records what is imported."""

    def __init__(self, folder):
        self.log = folder / "imports.json"

    def _client(self):
        return self

    def status(self, force=False):
        return {**super().status(force), "device_name": LIVE_DEVICE}

    def project(self):
        return {"workspace": {"machine_size": {"x": 490, "y": 290}}, "shape_count": 2}

    def upload_file(self, data, **where):
        old = json.loads(self.log.read_text()) if self.log.exists() else []
        self.log.write_text(json.dumps([*old, {"svg": data.decode(), **where}]))


class Live(FixtureLive):
    """Also reports job hours. A file named water:31.nc changes the water temperature."""

    water, hours = 21.4, 100.0

    def state(self):
        found = super().state()
        found["sensors"]["water_c"] = {"value": self.water, "age_s": .4, "stale": False}
        found["sensors"]["laser_hours"] = {"value": self.hours, "age_s": .4, "stale": False}
        return found

    def submit(self, name, text):
        word, _, value = name.removesuffix(".nc").partition(":")
        if word not in ("water", "hours"):
            return super().submit(name, text)
        setattr(self, word, float(value))
        return "JOB2"


def serve():
    with tempfile.TemporaryDirectory() as folder:
        support = Path(folder) / "support"
        private = support / "private"
        private.mkdir(parents=True, mode=0o700)
        device = Device()
        driver = live_api.LiveAPI(Live(device.frame), live_api.load_token(private, create=True), 0,
                                  notify=lambda *text: None)
        threading.Thread(target=driver.serve_forever, args=(.05,), daemon=True).start()
        with Workspace(device, Companion(support), PreviewStore(), "synthetic", port=0, support=support,
                       live=live_api.LiveClient(private, driver.server_port)) as app:
            app.timeout = .2
            print(app.url, support, flush=True)
            next_sample = 0.
            while not app.stopping.is_set():
                if time.monotonic() >= next_sample:
                    app.journal.record(bytes.fromhex("0000000000000a001400"))
                    next_sample = time.monotonic() + 1
                app.handle_request()
        driver.shutdown()
        driver.server_close()


if __name__ == "__main__":
    try:
        serve()
    except KeyboardInterrupt:
        pass
