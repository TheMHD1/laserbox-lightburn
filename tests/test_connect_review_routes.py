"""Dashboard review requests against an ephemeral, synthetic loopback workspace."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from http.client import HTTPConnection
from io import BytesIO
import json
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from laserbox.connect import raster_proof, stock_review, virtual_frame
from laserbox.connect.playback import Playback, RAPID_MM_MIN
from laserbox.connect.receiver import PreviewStore
from laserbox.connect.server import Handler, Workspace
from laserbox.connect.sheet import MARKS
from laserbox.grid_camera import GridCamera
from laserbox.motion_lab import job_sweep

try:
    from PIL import Image
except ImportError:
    Image = None


TRIANGLE = b"G21G90\nG0X3Y4\nM4S250G1X9F600\nX3Y12\nY4\nM5M2"
RASTER = (b"G21G90\nM4F600\nG0X9Y10\nG1X10S0\nX11S250\nX12S0\nX13S500\nX14S1000\nX15S0\n"
          b"G0Y11\nG1X14S0\nX13S1000\nX12S500\nX11S0\nX10S250\nX9S0\nM5M2")
OBSERVED = dict(width_mm=6, height_mm=8, center_x_mm=240, center_y_mm=140, operation="cut",
                speed_mm_s=10, power_percent=25, passes=1)
REVIEWS = {
    "frame": (virtual_frame, "outline", {"kind": "hull"}),
    "sweep": (job_sweep, "sweep", {"acceleration": 800, "jerk": 10000}),
    "stock-review": (stock_review, "review_stock", {"observed": OBSERVED, "center": [240, 140]}),
    "raster-proof": (raster_proof, "rasterize", {}),
}


class ReviewRoutes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.grid = GridCamera.from_dict({"type": "second", "points": [
            [{"x": 100 + x * 40, "y": 100 + y * 50} for x in range(50)] for y in range(30)
        ]})

    def setUp(self):
        self.now = 0.
        self.store = PreviewStore()
        self.store.player = Playback(lambda: self.now)
        editor = SimpleNamespace(status=lambda: {"profile_matches": True, "link": False})
        self.app = Workspace(SimpleNamespace(grid=self.grid), editor, self.store, "fixture", port=0)
        self.app.journal.clock = lambda: self.now
        worker = threading.Thread(target=self.app.serve_forever, args=(.01,), daemon=True)
        worker.start()
        self.addCleanup(self.app.server_close)
        self.addCleanup(worker.join, 3)
        self.addCleanup(self.app.shutdown)

    def request(self, route, body=None, *, code=200, session=True):
        link = HTTPConnection(*self.app.server_address, timeout=5)
        try:
            if body is not None and not isinstance(body, bytes):
                body = json.dumps(body, allow_nan=False).encode()
            headers = {"X-Laserbox-Session": self.app.session} if session else {}
            link.request("GET" if body is None else "POST", "/api/" + route, body, headers)
            response = link.getresponse()
            data = response.read()
            self.assertEqual(response.status, code, (route, data[:150]))
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            self.assertEqual(int(response.getheader("Content-Length")), len(data))
            if code == 200 and route == "raster-proof":
                self.assertEqual(response.getheader("Content-Type"), "image/png")
                return data, json.loads(response.getheader("X-Proof"))
            self.assertIsNone(response.getheader("X-Proof"))
            self.assertEqual(response.getheader("Content-Type"), "application/json")
            result = json.loads(data)
            if code != 200:
                self.assertTrue(result["error"])
            return result
        finally:
            link.close()

    def preview(self, program=TRIANGLE):
        item = self.request("preview", program)
        self.assertEqual(item["errors"], [])
        return item["revision"]

    def test_session_reports_exclude_private_metadata_and_reject_unknown_operations(self):
        self.request("observation", "begin", session=False, code=403)
        self.request("observation", {"action": "begin"}, code=400)
        self.request("observation", "begin")
        self.app.observation.status({"online": True, "state": "P_IDLE", "file": "private-job",
                                    "water": 22.5, "serial": "device-id"})
        self.request("observation", "mark")
        self.request("observation", "finish")
        result = self.request("observation", "export")
        self.assertEqual(result["audit"]["outcome"], "review")
        self.assertEqual(result["log"]["summary"]["status_samples"], 1)
        self.assertNotIn("private-job", json.dumps(result))
        self.assertNotIn("device-id", json.dumps(result))
        self.assertEqual(self.request("observation", "clear")["state"], "empty")

    def test_completed_reviews_release_analysis_lock_before_http_output(self):
        original = Handler.headers_for
        seen = []

        def record(handler, *args, **kwargs):
            seen.append((handler.path, handler.server.analysis_lock.locked()))
            return original(handler, *args, **kwargs)

        for route, (_, _, fields) in {**REVIEWS, "exposure": (None, None, {})}.items():
            if route == "raster-proof" and Image is None:
                continue
            with self.subTest(route):
                revision = self.preview(RASTER if route == "raster-proof" else TRIANGLE)
                with patch.object(Handler, "headers_for", record):
                    self.request(route, dict(fields, revision=revision))
                self.assertEqual(seen.pop(), ("/api/" + route, False))

    def test_hull_playback_follows_the_diagonal_at_zero_and_returns_to_origin(self):
        revision = self.preview()
        hull = self.request("frame", dict(revision=revision, kind="hull"))
        box = self.request("frame", dict(revision=revision, kind="rectangle"))
        self.assertEqual(hull["xy"], [[3, 4], [9, 4], [3, 12], [3, 4]])
        self.assertEqual((hull["total_mm"], box["total_mm"]), (34, 38))
        self.assertEqual(hull["revision"], revision)
        self.assertEqual(self.request("playback")["state"], "idle")
        action = dict(action="hull", revision=revision)
        start = self.request("playback", action)
        self.assertEqual((start["kind"], start["revision"]), ("hull", revision))
        self.assertAlmostEqual(start["duration_s"], 34 * 60 / RAPID_MM_MIN)
        self.request("playback", action, code=400)
        for distance, x, y in ((0, 0, 0), (5, 3, 4), (11, 9, 4), (16, 6, 8),
                               (21, 3, 12), (29, 3, 4), (35, 0, 0)):
            self.now = distance * 60 / RAPID_MM_MIN
            cursor = self.request("playback")
            self.assertAlmostEqual(cursor["x"], x)
            self.assertAlmostEqual(cursor["y"], y)
            self.assertEqual(cursor["requested_power"], 0)
            self.assertIs(cursor["simulated"], True)
        self.assertEqual(cursor["state"], "finished")

    def test_hull_from_origin_and_rejections_leave_timeline_intact(self):
        line = self.preview(b"G21G90\nM4G1Y100S50F600\nM5M2")
        action = dict(action="hull", revision=line)
        for bad in (dict(action, revision=True), dict(action, kind="rectangle"), dict(action, xy=[])):
            self.request("playback", bad, code=400)
        self.app.journal.record(bytes(10) + b"Wx01")
        self.request("playback", action, code=400)
        self.app.journal.record(bytes(10) + b"Wx02")
        self.store.capture_bytes = 1
        self.request("playback", action, code=400)
        self.store.capture_bytes = 0
        self.assertEqual(self.request("playback")["state"], "idle")
        self.assertEqual(self.request("playback", action)["duration_s"], 1.5)
        self.now = .75
        held = self.request("playback", {"action": "pause"})
        self.assertEqual((held["state"], held["x"], held["y"]), ("held", 0, 100))
        self.assertEqual(self.request("playback", {"action": "cancel"})["state"], "cancelled")
        self.request("clear", b"")
        self.request("playback", action, code=400)
        self.assertEqual(self.request("playback")["state"], "idle")

    def test_speed_and_operator_comparison_use_the_selected_revision(self):
        selected = self.preview()
        other = self.preview(TRIANGLE.replace(b"X9F600", b"X6F600\nX9F1200"))
        sweep = self.request("sweep", dict(REVIEWS["sweep"][2], revision=other))
        self.assertEqual(sweep["revision"], other)
        self.assertEqual(sweep["feed_change_joins"], 1)
        self.assertEqual([row["feed_pct"] for row in sweep["rows"]], [75, 100, 125, 150])
        self.assertEqual(sweep["rows"][1]["delta_s"], 0)
        body = dict(REVIEWS["stock-review"][2], revision=selected)
        stock = self.request("stock-review", body)
        self.assertEqual(stock["revision"], selected)
        self.assertEqual(stock["target_center_mm"], [240, 140])
        self.assertTrue(stock["speed_match"] and stock["size_match"] and stock["placement_match"])
        mixed = self.request("stock-review", dict(body, revision=other))
        self.assertIsNone(mixed["speed_match"])
        self.assertIn("multiple marking speeds", " ".join(mixed["issues"]))
        self.assertEqual(self.request("playback")["state"], "idle")

    @unittest.skipUnless(Image, "Pillow is optional outside the Mac release")
    def test_raster_proof_png_and_metadata_reject_mixed_geometry(self):
        revision = self.preview(RASTER)
        mixed = self.preview(RASTER.replace(b"M5M2", b"G1X13Y15S150\nM5M2"))
        self.request("raster-proof", dict(revision=mixed), code=400)
        body, meta = self.request("raster-proof", dict(revision=revision))
        self.assertEqual(meta["revision"], revision)
        self.assertEqual(meta["direction"], "serpentine")
        self.assertEqual(meta["marked_bounds"], [10, 10, 14, 11])
        with Image.open(BytesIO(body)) as image:
            self.assertEqual((image.format, image.mode, image.size), ("PNG", "L", (6, 2)))
            self.assertEqual(image.tobytes(), bytes([255, 191, 255, 128, 0, 255] * 2))

    def test_request_shape_limits_analysis_lock_and_expired_revisions(self):
        revision = self.preview(RASTER)
        for route, (_, _, fields) in REVIEWS.items():
            with self.subTest(route=route):
                valid = dict(fields, revision=revision)
                self.request(route, valid, session=False, code=403)
                for bad in (fields, [], b"{", b" " * 1025, dict(valid, revision=True),
                            dict(valid, revision=str(revision)), dict(valid, execute=True)):
                    self.request(route, bad, code=400)
                with self.app.analysis_lock:
                    self.request(route, valid, code=409)
        self.request("frame", dict(revision=revision, kind="other"), code=400)
        self.request("sweep", dict(revision=revision, acceleration=True, jerk=1000), code=400)
        stock = dict(REVIEWS["stock-review"][2], revision=revision)
        self.request("stock-review", dict(stock, center=[0, 301]), code=400)
        self.request("stock-review", dict(stock, observed=dict(OBSERVED, execute=True)), code=400)
        self.request("clear", b"")
        self.assertNotEqual(self.preview(), revision)
        for route, (_, _, fields) in REVIEWS.items():
            self.request(route, dict(fields, revision=revision), code=400)
        self.assertEqual(self.request("playback")["state"], "idle")

    def test_clear_while_review_runs_suppresses_stale_json_and_png(self):
        for route, (module, name, fields) in REVIEWS.items():
            if route == "raster-proof" and Image is None:
                continue
            with self.subTest(route=route):
                revision = self.preview(RASTER if route == "raster-proof" else TRIANGLE)
                calculated, release = threading.Event(), threading.Event()
                analyze = getattr(module, name)

                def delayed(*args, **kwargs):
                    report = analyze(*args, **kwargs)
                    calculated.set()
                    if not release.wait(4):
                        raise AssertionError("Analysis was never released")
                    return report

                with patch.object(module, name, delayed), ThreadPoolExecutor(max_workers=1) as pool:
                    future = pool.submit(self.request, route, dict(fields, revision=revision), code=400)
                    try:
                        self.assertTrue(calculated.wait(3))
                        self.request("clear", b"")
                    finally:
                        release.set()
                    future.result(timeout=3)
                self.assertFalse(self.app.analysis_lock.locked())

    def test_sheet_export_round_trip_rejects_mixed_grids_and_heights(self):
        clicks = [self.grid.grid_to_pixel(1 + x * 18, 1 + y * 12) for x, y in MARKS]
        params = dict(grid_id=self.grid.grid_id, points=clicks, width=180, height=120, tolerance=.1)
        first = self.request("sheet", params)
        clicks[4] = [clicks[4][0] + 2, clicks[4][1]]
        second = self.request("sheet", params)
        self.assertIs(first["within_tolerance"], True)
        self.assertIs(second["within_tolerance"], False)
        self.assertNotIn("record", second)
        a = dict(height_mm=3, record=first["record"])
        b = dict(height_mm=3, record=second["failed_observation"])
        batch = dict(sheets=[a, a, b])
        result = self.request("sheet-review", batch)
        self.assertEqual((result["sheet_count"], result["duplicate_count"], result["check_count"]), (2, 1, 6))
        self.assertAlmostEqual(result["max_mm"], .5)
        self.assertEqual(result["exceeded_count"], 1)
        self.request("sheet-review", batch, session=False, code=403)
        wrong = dict(b, record=dict(b["record"], grid_id="other"))
        for bad in (b" " * 131073, dict(batch, revision=1), dict(sheets=[a, wrong]),
                    dict(sheets=[a, dict(a, height_mm=4)])):
            self.request("sheet-review", bad, code=400)

if __name__ == "__main__":
    unittest.main()
