"""In-memory camera and event continuity checks. No network or hardware."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import unittest
from unittest.mock import Mock

from laserbox.connect.cameras import CameraFeeds
from laserbox.connect.device import Offline
from laserbox.connect.events import EventJournal, MAX_AGE


HEARTBEAT = bytes.fromhex("0000000000000a001400")
OPEN, CLOSE = bytes(10) + b"Wx01", bytes(10) + b"Wx02"


class CachedCamera:
    def __init__(self):
        self.cached = None
        self.invalidations = self.reads = 0
        self.during_capture = None

    def image(self):
        if self.cached is None:
            self.reads += 1
            self.cached = f"frame {self.reads}".encode()
        result = self.cached
        if self.during_capture:
            callback, self.during_capture = self.during_capture, None
            callback()
        return result

    def invalidate_frame(self):
        self.invalidations += 1
        self.cached = None


class CameraContinuityTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.journal = EventJournal(lambda: self.now)
        self.device = CachedCamera()
        self.feeds = CameraFeeds(self.device, journal=self.journal)

    def gap(self):
        self.now += MAX_AGE + .1
        self.journal.record(HEARTBEAT)

    def test_generation_counts_each_lost_link_once_even_without_lid_events(self):
        self.journal.disconnect("Waiting for the first message")
        self.assertEqual(self.journal.snapshot()["interruptions"], 0)
        self.journal.record(HEARTBEAT)
        self.now += MAX_AGE
        self.journal.record(HEARTBEAT)
        self.assertEqual(self.journal.snapshot()["interruptions"], 0)
        self.gap()
        status = self.journal.snapshot()
        self.assertTrue(status["fresh"])
        self.assertEqual(status["interruptions"], 1)
        self.assertEqual(status["lid"]["changes"], 0)
        self.journal.disconnect("Lost")
        self.journal.disconnect("Still disconnected")
        self.journal.record(HEARTBEAT)
        self.assertEqual(self.journal.snapshot()["interruptions"], 2)
        self.gap()
        self.assertEqual(self.journal.snapshot()["interruptions"], 3)

    def test_auto_height_follows_the_material_and_never_guesses(self):
        parse = self.feeds.parse
        self.assertEqual(parse("editor/auto/snapshot.jpg"), ("auto", False, False, True))
        self.assertEqual(parse("editor/auto/stream.mjpg"), ("auto", True, False, True))
        for name in ("view/auto/snapshot.jpg", "editor-balanced/auto/snapshot.jpg", "auto/snapshot.jpg"):
            with self.assertRaises(ValueError):
                parse(name)
        self.assertEqual((self.feeds.height(30), self.feeds.height(None)), (30, None))
        with self.assertRaisesRegex(Offline, "thickness"):
            self.feeds.height("auto")
        self.feeds.thickness = lambda: 3.2
        self.assertEqual(self.feeds.height("auto"), 32)

    def test_a_refused_picture_is_not_asked_for_again_at_once(self):
        feeds = CameraFeeds(Mock(), journal=None)
        feeds.device.image.side_effect = Offline("busy")
        feeds.clock = lambda: self.now
        for _ in range(3):
            with self.assertRaises(Offline):
                feeds.frame(30, False, True)
        self.assertEqual(feeds.device.image.call_count, 1)
        self.now += 5
        with self.assertRaises(Offline):
            feeds.frame(30, False, True)
        self.assertEqual(feeds.device.image.call_count, 2)

    def test_reconnection_between_requests_discards_cached_frame(self):
        self.journal.record(CLOSE)
        self.assertEqual(self.feeds.frame(None), b"frame 1")
        self.journal.record(HEARTBEAT)
        self.assertEqual(self.feeds.frame(None), b"frame 1")
        self.journal.disconnect("Interrupted")
        self.journal.record(HEARTBEAT)
        self.assertEqual(self.feeds.frame(None), b"frame 2")
        self.assertEqual(self.feeds.frame(None), b"frame 2")
        self.assertEqual(self.device.invalidations, 2)  # Initial close and one stream interruption
        self.assertFalse(self.journal.snapshot()["lid"]["continuous"])
        self.assertEqual(self.journal.snapshot()["lid"]["changes"], 1)

    def test_gap_during_raw_capture_rejects_result_and_clears_cache(self):
        self.journal.record(HEARTBEAT)
        self.device.during_capture = self.gap
        with self.assertRaisesRegex(Offline, "interrupted"):
            self.feeds.frame(None)
        self.assertIsNone(self.device.cached)
        self.assertEqual(self.feeds.frame(None), b"frame 2")
        self.assertEqual(self.device.invalidations, 1)

    def test_disconnect_during_editor_render_rejects_result_after_reconnect(self):
        self.journal.record(HEARTBEAT)
        plane = Mock()
        self.feeds.plane = lambda height: plane
        def render(raw, *, correction, editor):
            self.assertTrue(editor)
            self.journal.disconnect("Lost")
            self.journal.record(HEARTBEAT)
            return b"interrupted render"
        plane.jpeg.side_effect = render
        with self.assertRaisesRegex(Offline, "interrupted"):
            self.feeds.frame(30, editor=True)
        self.assertEqual(self.feeds.frame(None), b"frame 2")
        self.assertEqual(self.journal.snapshot()["lid"]["changes"], 0)

    def test_concurrent_capture_cannot_return_old_frame_after_another_client_refreshes(self):
        started, release = Event(), Event()
        def wait_for_another_client():
            started.set()
            self.assertTrue(release.wait(3))
        self.journal.record(HEARTBEAT)
        self.device.during_capture = wait_for_another_client
        with ThreadPoolExecutor(max_workers=1) as executor:
            old = executor.submit(self.feeds.frame, None)
            try:
                self.assertTrue(started.wait(3))
                self.gap()
                self.assertEqual(self.feeds.frame(None), b"frame 2")
            finally:
                release.set()
            with self.assertRaisesRegex(Offline, "interrupted"):
                old.result(timeout=3)
        self.assertEqual(self.feeds.frame(None), b"frame 2")
        self.assertEqual(self.device.invalidations, 1)

    def test_unresolved_open_survives_gap_until_an_explicit_close(self):
        self.journal.record(OPEN)
        self.gap()
        with self.assertRaisesRegex(Offline, "lid-open"):
            self.feeds.frame(None)
        self.assertEqual(self.device.reads, 0)
        self.assertEqual(self.journal.lid_alert(), "Alarm")
        self.journal.record(CLOSE)
        self.assertEqual(self.feeds.frame(None), b"frame 1")
        self.device.during_capture = lambda: (self.journal.record(OPEN), self.journal.record(CLOSE))
        with self.assertRaisesRegex(Offline, "lid moved"):
            self.feeds.frame(None)
        self.assertEqual(self.feeds.frame(None), b"frame 2")

    def test_journal_without_counter_and_device_without_cache_hook(self):
        journal = Mock()
        journal.lid_alert.return_value = None
        journal.snapshot.return_value = {"lid": {"changes": 1}}
        device = Mock(spec=["image"])
        device.image.return_value = b"no cache"
        feeds = CameraFeeds(device, journal=journal)
        self.assertEqual(feeds.frame(None), b"no cache")
        journal.snapshot.side_effect = [{"lid": {"changes": 1}}, {"lid": {"changes": 2}}]
        with self.assertRaisesRegex(Offline, "lid moved"):
            feeds.frame(None)

    def test_delivery_stats_keep_existing_groups_and_identify_only_the_last_variant(self):
        self.feeds.clock = lambda: self.now
        self.feeds.delivered(None, False, True)
        self.feeds.delivered(30, True, False)
        for balanced, editor, variant in ((False, False, "view"), (True, False, "balanced"),
                                          (False, True, "editor"), (True, True, "editor-balanced")):
            self.now += 1
            self.feeds.delivered(123, True, False, balanced=balanced, editor=editor)
            self.assertEqual(self.feeds.snapshot()["client_view_stream"]["last_variant"], variant)
        self.assertEqual(self.feeds.snapshot(), {
            "dashboard_raw_still": dict(frames=1, age=4, last_variant="raw", last_height_mm=None),
            "client_view_stream": dict(frames=5, age=0, last_variant="editor-balanced", last_height_mm=12.3),
        })
