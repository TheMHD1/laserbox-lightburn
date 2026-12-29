from concurrent.futures import ThreadPoolExecutor
import copy
import json
import unittest

from laserbox.connect.playback import Playback
from laserbox.preview import MAX_SEGMENTS, analyze_preview


def path():
    preview = analyze_preview("G90G21\nG0X100\nM4G1Y20F600S800\n"
                              "X60F1200S0\nY0F300S100\nG0X0\nM5M2")
    preview["revision"] = 17
    return preview


class PlaybackTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.
        self.player = Playback(lambda: self.now)

    def check(self, status, **expected):
        self.assertIs(status["simulated"], True)
        json.dumps(status, allow_nan=False)
        for key, value in expected.items():
            if isinstance(value, float):
                self.assertAlmostEqual(status[key], value, msg=key)
            else:
                self.assertEqual(status[key], value, key)

    def test_modal_feed_travel_and_exact_endpoints(self):
        preview = path()
        self.check(self.player.snapshot(), state="idle", kind=None, revision=None, x=0, y=0)
        result = self.player.start(preview)
        self.check(result, state="running", kind="job", revision=17, x=0, y=0,
                   duration_s=9.2, progress_pct=0, segment=0, feed_mm_min=8000, requested_power=0)
        # Neither a caller's dict nor a preview retained in history owns our path.
        result["state"] = "cancelled"
        preview["segments"][1][3] = 99
        preview["rates_mm_min"].clear()
        for self.now, i, x, y, speed, power in [
            (.375, 0, 50, 0, 8000, 0),
            (.75, 1, 100, 0, 600, 800),
            (1.75, 1, 100, 10, 600, 800),
            (2.75, 2, 100, 20, 1200, 0),
            (3.75, 2, 80, 20, 1200, 0),
            (5.75, 3, 60, 15, 300, 100),
            (8.75, 4, 60, 0, 8000, 0),
        ]:
            self.check(self.player.snapshot(), state="running", segment=i, x=x, y=y,
                       feed_mm_min=speed, requested_power=power, elapsed_s=self.now,
                       progress_pct=100*self.now/9.2)
        self.now = 300
        self.check(self.player.pause(), state="finished", x=0, y=0, segment=4, progress_pct=100,
                   elapsed_s=9.2, feed_mm_min=0, requested_power=0)
        self.assertEqual(self.player.cancel(), self.player.resume())

    def test_hold_resume_cancel_and_reset(self):
        self.player.start(path())
        self.now = 1.75
        held = self.player.pause()
        self.check(held, state="held", x=100, y=10, requested_power=0, feed_mm_min=0)
        self.now += 100
        self.assertEqual(self.player.pause(), held)
        for start in (lambda: self.player.start(path()), lambda: self.player.jog(1, 2, 3)):
            with self.assertRaises(ValueError):
                start()
        self.check(self.player.resume(), state="running", x=100, y=10, requested_power=800)
        self.now += .25
        self.player.override("power", 75)
        stopped = self.player.cancel()
        self.check(stopped, state="cancelled", x=100, y=12.5, elapsed_s=2,
                   requested_power=0, feed_mm_min=0)
        self.now += 500
        for action in (self.player.snapshot, self.player.resume, self.player.cancel):
            self.assertEqual(action(), stopped)
        self.check(self.player.reset(), state="idle", kind=None, x=0, y=0, revision=None,
                   power_override=100, elapsed_s=0, duration_s=0, progress_pct=0)

    def test_override_changes_only_remaining_time(self):
        self.player.start(path())
        self.now = .375
        self.check(self.player.override("rapid", 50), x=50, y=0, feed_mm_min=4000,
                   duration_s=9.2 + .375 + .45, progress_pct=100*.375/9.2)
        self.now = 2.125
        held = self.player.pause()
        self.check(held, x=100, y=10, state="held")
        self.now += 90
        self.player.override("rapid", 25)
        self.player.override("power", 250)
        self.check(self.player.override("feed", 201), feed_override=200, power_override=200,
                   rapid_override=25, state="held", duration_s=7.425, elapsed_s=2.125,
                   progress_pct=held["progress_pct"], x=100, y=10, requested_power=0)
        self.check(self.player.resume(), requested_power=1000, feed_mm_min=1200)
        self.now += .5
        self.check(self.player.snapshot(), x=100., y=20., segment=2, feed_mm_min=2400,
                   requested_power=0, elapsed_s=2.625)
        self.now += 3.9
        self.check(self.player.snapshot(), x=30., y=0., feed_mm_min=2000)
        self.now += 1
        self.check(self.player.snapshot(), state="finished", elapsed_s=7.425, progress_pct=100)

    def test_multiple_holds_do_not_consume_time_and_cancellation_is_final(self):
        self.player.start(path())
        for i in range(10):
            self.now += .125
            held = self.player.pause()
            self.now += 200
            self.assertEqual(self.player.snapshot(), held)
            self.check(self.player.resume(), elapsed_s=(i+1)*.125, state="running")
        self.check(self.player.pause(), state="held", x=100, y=5)
        self.check(self.player.cancel(), state="cancelled", x=100, y=5)
        self.now += 100
        self.check(self.player.resume(), state="cancelled", x=100, y=5, elapsed_s=1.25)
        self.player.start(path())
        self.now += 1
        self.check(self.player.reset(), state="idle", x=0, y=0, revision=None)

    def test_override_validation_and_initial_settings(self):
        self.check(self.player.override("power", -10), power_override=10)
        self.check(self.player.override("feed", 0), feed_override=10)
        initial = self.player.snapshot()
        for key, value in (("xyz", 10), ("feed", True), ("power", float("nan")),
                           ("rapid", 40), ("feed", "100"), ("rapid", None)):
            with self.assertRaises(ValueError):
                self.player.override(key, value)
        self.assertEqual(self.player.snapshot(), initial)
        self.player.start(path())
        self.now = 10.75
        self.check(self.player.snapshot(), x=100, y=10, feed_mm_min=60, requested_power=80)

    def test_frame_uses_only_marked_bounds_and_returns_to_origin(self):
        self.check(self.player.start(path(), frame=True), kind="frame", revision=17, duration_s=1.8)
        for distance, x, y in ((30, 30, 0), (80, 80, 0), (110, 100, 10),
                                (140, 80, 20), (170, 60, 10), (215, 25, 0), (240, 0, 0)):
            self.now = distance * 60 / 8000
            self.check(self.player.snapshot(), x=float(x), y=float(y), requested_power=0)
        self.check(self.player.snapshot(), state="finished")
        line = analyze_preview("M4G1X100F60S200\nM5")
        self.check(self.player.start(line, frame=True), duration_s=1.5, requested_power=0)
        self.now += 3
        self.check(self.player.snapshot(), state="finished", x=0, y=0)

    def test_absolute_jog_and_zero_power_job(self):
        self.check(self.player.jog(30, 40, 600), kind="jog", duration_s=5, revision=None)
        self.now = 2.5
        self.check(self.player.cancel(), x=15, y=20, requested_power=0)
        self.check(self.player.jog(15, 10, 60), duration_s=10, x=15, y=20)
        self.now += 10
        self.check(self.player.snapshot(), state="finished", x=15, y=10)
        travel = analyze_preview("G0X500Y300")
        with self.assertRaises(ValueError):
            self.player.start(travel, frame=True)
        self.check(self.player.start(travel), kind="job", x=0, y=0, requested_power=0)
        self.now += 5
        self.check(self.player.snapshot(), state="finished", x=500, y=300)

    def test_malformed_jogs_leave_player_unchanged(self):
        before = self.player.snapshot()
        for args in ((0, 0, 60), (1, 1, None), (1, 1, 0), (10, 10, -3), (501, 10, 60),
                     (10, 301, 60), (float("nan"), 0, 60), (0, 1, float("inf")),
                     (1, 2, 1e-320), (1, False, 300), (1, 1, 10**500)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.player.jog(*args)
        self.assertEqual(self.player.snapshot(), before)

    def test_reject_invalid_or_partial_previews_even_for_frame(self):
        good = path()
        invalid = [None, {}, analyze_preview("G91G1X1F600"), analyze_preview("G2X1")]
        invalid.append(dict(segment_count=MAX_SEGMENTS + 1, errors=[], relative_moves=False,
                            segments=[[0, 0, 1, 0, 0]] * (MAX_SEGMENTS + 1),
                            rates_mm_min=[60] * (MAX_SEGMENTS + 1), powered_bounds=None))
        for key, value in (("revision", True), ("relative_moves", True), ("errors", ["one"]),
                           ("rates_mm_min", []), ("segment_count", 6), ("segment_count", 4),
                           ("powered_bounds", [0, 0, 4, 5]), ("powered_bounds", None),
                           ("segments", [good["segments"][0]] * (MAX_SEGMENTS + 1))):
            invalid.append({**good, key: value})
        for index, value in ((0, -1), (1, 301), (2, 501), (3, float("inf")), (4, float("nan")),
                             (2, "10"), (3, 0), (0, 20), (4, 1001)):
            data = copy.deepcopy(good)
            data["segments"][1][index] = value
            invalid.append(data)
        for rate in (None, 0, -1, float("nan"), float("inf"), False):
            data = copy.deepcopy(good)
            data["rates_mm_min"][1] = rate
            invalid.append(data)
        for i, data in enumerate(invalid):
            for frame in (True, False):
                with self.subTest(case=i, frame=frame), self.assertRaises(ValueError):
                    self.player.start(data, frame=frame)
        self.check(self.player.snapshot(), state="idle")

    def test_single_winner_and_consistent_snapshots_across_threads(self):
        def begin(_):
            try:
                return self.player.start(path())
            except ValueError:
                return None

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(begin, range(24)))
            self.assertEqual(sum(r is not None for r in results), 1)
            self.now = 1.75
            for result in pool.map(lambda _: self.player.snapshot(), range(50)):
                self.check(result, state="running", x=100, y=10, segment=1, requested_power=800)

    def test_seek_across_full_preview_then_poll(self):
        data = dict(segments=[[0, 0, 1, 0, 0], [1, 0, 0, 0, 0]] * (MAX_SEGMENTS // 2),
                    segment_count=MAX_SEGMENTS, rates_mm_min=[60] * MAX_SEGMENTS,
                    errors=[], powered_bounds=None, relative_moves=False)
        self.player.start(data)
        self.now = MAX_SEGMENTS - .25
        for _ in range(250):
            self.check(self.player.snapshot(), x=.25, segment=MAX_SEGMENTS-1,
                       duration_s=MAX_SEGMENTS, elapsed_s=self.now)


if __name__ == "__main__":
    unittest.main()
