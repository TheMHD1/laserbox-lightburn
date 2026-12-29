"""The dashboard with fake bed photos, for checking the Shop pages. Nothing here reaches a machine.

    PYTHONPATH=. python3 -B tests/shop_fixture.py --port 0

A test chooses what lies on the bed with POST /api/shop/fixture/scene {"scene": "marks"}, and moves
the pretend live driver along as described in dashboard_fixture.py. These two routes exist only here.
"""
from __future__ import annotations

import argparse
from io import BytesIO
from pathlib import Path
import tempfile
import threading
from unittest.mock import patch

from PIL import Image

from laserbox import live_api
from laserbox.connect.receiver import PreviewStore
from laserbox.connect.server import Workspace
from laserbox.shop import web, web_align, web_printcut
from laserbox.stock_camera import SIZE
from tests import dashboard_fixture as base
from tests.test_shop_align import paper, turn, view_with
from tests.test_shop_blanks import Scene
from tests.test_shop_printcut import Bed, pose


def seen(p):
    """Where the pretend camera shows a bed position: shifted, slightly turned."""
    return turn(p, angle=.002, dx=.4, dy=-.9)


def sensor(view):
    """A raw camera JPEG whose corrected view is this picture. Uses the flat grid of FixtureDevice."""
    raw = Image.new("RGB", (2592, 1944), "#11242f")
    raw.paste(view.convert("RGB").resize(SIZE).transpose(Image.Transpose.ROTATE_180), (200, 300))
    data = BytesIO()
    raw.save(data, format="JPEG", quality=95)
    return data.getvalue()


class Camera(base.FixtureDevice):
    support = None

    def scene(self, name):
        if name == "marks" or name == "few-marks":
            marks = web_align._plan(self)["marks"]
            view = view_with(marks if name == "marks" else marks[:4], seen, image=paper())
        elif name == "sheet" or name == "covered-sheet":
            stored = web_printcut._sheet(self, web_printcut.status(self, {})["sheets"][0]["id"])
            view = Bed().sheet(stored["layout"], pose(240, 140, 8), skip="" if name == "sheet" else "AC").photo()
        elif name == "blanks":
            view = (Scene().rect(90, 70, 60, 30, 12).rect(220, 80, 60, 30, -20).disc(340, 80, 40)
                    .rect(110, 190, 60, 30).rect(170, 190, 60, 30).photo())
        else:
            view = Scene().photo()
        self.frame = sensor(view)

    device = property(lambda self: self)             # enough of a workspace for the two helpers above
    live = None


class Client:
    """Records what LightBurn would receive."""
    def __init__(self):
        self.device, self.uploads = "Laserbox LIVE", []

    def status(self):
        return {"device_name": self.device, "connected": True}

    def project(self):
        return {"shape_count": len(self.uploads), "workspace": {"machine_size": {"x": 490, "y": 290}}}

    def upload_file(self, data, **options):
        self.uploads.append((data, options))


class Companion(base.FixtureCompanion):
    def __init__(self):
        self.client = Client()

    def _client(self):
        return self.client


class Driver(base.FixtureLive):
    """Its waiting job covers what LightBurn received last, so the job check has something real."""
    lightburn = None

    def outline(self, job_id):
        if not self.lightburn or not self.lightburn.uploads:
            return super().outline(job_id)
        text = self.lightburn.uploads[-1][0].decode()
        points = [tuple(map(float, pair.split())) for part in text.split(' d="')[1:]
                  for pair in part.split('"')[0].replace("M", "").replace("Z", "").split("L")]
        return {"powered": [points], "travel": [], "tolerance_mm": 0}


class Bench:
    """A workspace, camera, LightBurn and live driver that all belong to one temporary folder."""

    def __init__(self, folder, port=0):
        self.support = Path(folder)
        private = self.support / "private"
        private.mkdir(mode=0o700)
        self.camera, self.companion = Camera(), Companion()
        self.camera.support = self.support
        self.driver = Driver(self.camera.frame)
        self.driver.lightburn = self.companion.client
        self.api = live_api.LiveAPI(self.driver, live_api.load_token(private, create=True), 0, notify=lambda *text: None)
        self.app = Workspace(self.camera, self.companion, PreviewStore(), "synthetic", port=port, support=self.support,
                             live=live_api.LiveClient(private, self.api.server_port))

    def __enter__(self):
        for server in (self.api, self.app):
            threading.Thread(target=server.serve_forever, args=(.05,), daemon=True).start()
        return self

    def __exit__(self, *exc):
        for server in (self.app, self.api):
            server.shutdown()
            server.server_close()

    def scene(self, app, params):
        self.camera.scene(params["scene"])
        return {"ok": True}

    def uploads(self, app, params):
        return {"uploads": [{"svg": data.decode(), **options} for data, options in self.companion.client.uploads]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=20104)
    with tempfile.TemporaryDirectory() as folder, Bench(folder, parser.parse_args().port) as bench:
        extra = {"fixture/scene": bench.scene, "fixture/uploads": bench.uploads}
        with patch.dict(web.ROUTES, extra):
            print(bench.app.url, flush=True)
            while not bench.app.stopping.wait(.5):
                bench.app.journal.record(bytes.fromhex("0000000000000a001400"))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
