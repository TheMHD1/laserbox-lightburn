"""Conversion of cuts, engraving, limits and test cards. No machine is contacted.

What the controller does with the result is checked in analysis/live/check_jobs.py.
"""
import json
from pathlib import Path
import random
import re
import tempfile
import unittest
import xml.etree.ElementTree as ET

from laserbox.connect.quality import analyze_measurements
from laserbox.live_job import WITH_Y, X_ONLY, JobError, _group_time, _run_up, convert
from laserbox.preview import analyze_preview
from laserbox.motion_lab.straight import compare_straight
from laserbox.tools import make_air_test
from laserbox.tools import make_material_library as library
from laserbox.tools import make_test_grid as cards

HEAD = "G21 G90 G94\nG00 G17 G40 G21 G54\nG90\nM4\nM8\n"
FOOT = "M9\nG1 S0\nM5\nG90\nG0 X0Y0\nM5\nM2\nM2\n"
CUT = "G0 X10Y10\nG1 X30S600F900\nG1 Y30\nG1 X10\nG1 Y10\n"


def fill(rows=8, feed=9000, over=6, x0=50, x1=90, shades=(300, 0, 700), y=50, laser="", pitch=.1):
    """Two-way rows with one gap that LightBurn may cross with G0."""
    out = laser
    step = (x1 - x0) / len(shades)
    for k in range(rows):
        edges = [x0 + step*i for i in range(len(shades) + 1)]
        run = list(shades)
        way = 1
        if k % 2:
            edges, run, way = edges[::-1], run[::-1], -1
        out += f"G0 X{edges[0]-way*over:g}Y{y+k*pitch:.3f}\nG1 X{edges[0]:g}S0F{feed}\n"
        for x, s in zip(edges[1:], run):
            out += f"G1 X{x:.3f}S{s}\n" if s else f"G0 X{x:.3f}\n"
        out += f"G1 X{edges[-1]+way*over:g}S0\n"
    return out


def moves(gcode):
    """Replay the job text the way the controller reads it: (kind, x, y, power, feed, mode)."""
    out, x, y, feed, mode, fast = [], 0., 0., {"G0": 0., "G1": 0.}, 0, 0
    for line in gcode.splitlines():
        words = line.split()
        if not words:
            continue
        if words[0] in ("M3", "M4"):
            mode = int(words[0][1])
        elif words[0] == "M34":
            fast = int(words[1][1:])
        elif words[0] in ("G0", "G1"):
            values = {w[0]: float(w[1:]) for w in words[1:]}
            feed[words[0]] = values.get("F", feed[words[0]])
            if "X" in values or "Y" in values:
                x, y = -values.get("X", -x), -values.get("Y", -y)
                out.append((words[0], x, y, values.get("S", 0) if words[0] == "G1" else 0,
                            feed[words[0]], mode, fast, line))
    return out


def painted(points):
    out, x, y = [], 0., 0.
    for nx, ny, power in points:
        if power and (nx, ny) != (x, y):
            if out and out[-1][2:] == [x, y, power] and out[-1][1] == y == ny:
                out[-1][2] = nx
            else:
                out.append([x, y, nx, ny, power])
        x, y = nx, ny
    return out


def source_strokes(text):
    return painted([(round(s[2], 3), round(s[3], 3), s[4]) for s in analyze_preview(text)["segments"]])


def job_strokes(gcode):
    return painted([(round(x, 3), round(y, 3), s) for _, x, y, s, *_ in moves(gcode)])


class EngravingTest(unittest.TestCase):
    def test_powered_geometry_is_unchanged(self):
        for text in (HEAD + CUT + fill() + CUT.replace("X10Y10", "X10Y12") + FOOT,
                     HEAD + fill(over=0) + FOOT, HEAD + fill(shades=(100, 200, 300)) + FOOT,
                     HEAD + fill(laser="M3\n") + FOOT):
            for x_only in (True, False):
                gcode = convert(text, 3, x_only_rows=x_only).gcode
                self.assertEqual(job_strokes(gcode), source_strokes(text))

    def test_mixed_job_has_its_own_settings_per_part(self):
        job = convert(HEAD + CUT + fill() + CUT + FOOT, 3)
        self.assertEqual(re.findall(r"M34 S[01]\nG0 F\d+", job.gcode),
                         ["M34 S0\nG0 F8000", "M34 S1\nG0 F15000", "M34 S0\nG0 F8000", "M34 S0\nG0 F10000"])
        for kind, x, y, power, feed, mode, fast, line in moves(job.gcode):
            if power:
                engraved = 49.9 < y < 51
                self.assertEqual((mode, fast, feed), (3, 1, 9000) if engraved else (4, 0, 900), line)
        self.assertTrue(job.raster and job.cuts)
        self.assertIn("engraving and cut", job.summary(3))
        self.assertEqual(job.marked, (10, 10, 90, 50.7))

    def test_slow_engraving_stays_in_quiet_mode(self):
        self.assertNotIn("M34 S1", convert(HEAD + fill(feed=4800) + FOOT, 3).gcode)

    def test_rows_use_one_feed_and_x_only(self):
        rows = [m for m in moves(convert(HEAD + fill() + FOOT, 3).gcode) if m[0] == "G1"]
        self.assertEqual({m[4] for m in rows}, {9000})
        self.assertFalse(any("Y" in m[7] for m in rows))
        rows = [m for m in moves(convert(HEAD + fill() + FOOT, 3, x_only_rows=False).gcode) if m[0] == "G1"]
        self.assertTrue(all("Y" in m[7] for m in rows))

    def test_every_row_starts_from_a_full_position(self):
        # Rows joined by laser-off G1 steps, by G0, and right after a cut.
        stepped = "G0 X44Y50\n" + "".join(
            f"G1 X{a}S0F9000\nG1 X{b}S300\nG1 X{c}S0\nG1 Y{50+(k+1)/10:.1f}\n"
            for k in range(8) for a, b, c in [(50, 90, 96) if k % 2 == 0 else (90, 50, 44)])
        for body in (fill(), stepped, CUT + "G1 X40Y50S0\n" + stepped[10:]):
            lines = [m[7] for m in moves(convert(HEAD + body + FOOT, 3).gcode)]
            for before, line in zip(lines, lines[1:]):
                if re.fullmatch(r"G1 X\S+ S\d+", line) and not re.fullmatch(r"G1 X\S+ S\d+", before):
                    self.assertRegex(before, r"^G0 X\S+ Y\S+$")

    def test_faster_white_gaps_are_brought_to_the_row_speed(self):
        text = HEAD + "".join(f"G0 X40Y{50+k/10:.1f}\nG1 X50S0F15000\nG1 X60S400F6000\nG1 X80S0F15000\n"
                              "G1 X90S400F6000\nG1 X100S0F15000\n" for k in range(6)) + FOOT
        rows = [m for m in moves(convert(text, 3).gcode) if m[0] == "G1"]
        self.assertEqual({m[4] for m in rows}, {6000})

    def test_g0_run_up_counts_as_run_up(self):
        text = HEAD + "".join(f"G0 X40Y{50+k/10:.1f}\nG0 X50\nG1 X90S400F9000\nG0 X100\n"
                              for k in range(6)) + FOOT
        job = convert(text, 3)
        self.assertEqual(job.warnings, ())
        self.assertIn("G1 X-50.000 S0\nG1 X-90.000 S400\nG1 X-100.000 S0\n", job.gcode)

    def test_short_overscan_is_lengthened(self):
        for over in (0, 1, 3.9):
            text = HEAD + fill(over=over) + FOOT
            job = convert(text, 3)
            self.assertEqual(job.warnings, ())
            self.assertEqual({m[5] for m in moves(job.gcode) if m[3]}, {3})
            self.assertEqual(job_strokes(job.gcode), source_strokes(text))
            xs = [m[1] for m in moves(job.gcode) if m[2] >= 50]
            self.assertAlmostEqual(min(xs), 50 - (150**2 - 25) / 5600 - 1, delta=.002)
            self.assertAlmostEqual(max(xs), 90 + (150**2 - 25) / 5600 + 1, delta=.002)
            self.assertEqual(job.bounds[2], max(xs))
            self.assertIn("5.0 mm of laser-off run-up", job.summary(3))
        self.assertEqual(convert(HEAD + fill(over=4.1) + FOOT, 3).run_up, 0)

    def test_no_room_beside_the_art(self):
        text = HEAD + fill(x0=2, x1=42, over=1) + FOOT
        job = convert(text, 3)
        self.assertEqual({m[5] for m in moves(job.gcode) if m[3]}, {4})
        self.assertRegex(job.warnings[0], r"needs 4\.0 mm of free bed beside the art, there is 2\.0 mm")
        self.assertEqual(job_strokes(job.gcode), source_strokes(text))
        with self.assertRaisesRegex(JobError, "300 mm/s needs 16.1 mm of free bed"):
            convert(HEAD + fill(feed=18000, x0=440, x1=480) + FOOT, 3)

    def test_vertical_engraving_keeps_both_axes(self):
        swap = lambda t: t.translate(str.maketrans("XY", "YX"))
        text = HEAD + swap(re.sub(r"(X\S+?)(Y[\d.]+)", r"\1 \2", fill(over=14))).replace(" ", "") + FOOT
        text = re.sub(r"Y([\d.]+)X([\d.]+)", r"X\2Y\1", text)
        job = convert(text, 3)
        self.assertEqual(job_strokes(job.gcode), source_strokes(text))
        self.assertTrue(any("along Y" in w for w in job.warnings))
        self.assertFalse(re.search(r"^G1 [XY]\S+ S\d+$", job.gcode, re.M))

    def test_ruler_ticks_are_cuts(self):
        text = HEAD + "".join(f"G0 X{20+k}Y20\nG1 Y25S500F1800\n" for k in range(20)) + FOOT
        job = convert(text, 3)
        self.assertFalse(job.raster)
        self.assertEqual(job.warnings, ())


class SafetyTest(unittest.TestCase):
    def test_joined_lines_never_change_feed_or_axes(self):
        text = (HEAD + "G0 X10Y10\nG1 X30S0F9000\nG1 X40S300F600\nG1 X50S300F1200\n"
                "G1 Y60F3000S0\n" + fill() + "G1 X100Y60S300F600\n" + FOOT)
        run = None
        for kind, *_, feed, mode, fast, line in moves(convert(text, 3).gcode):
            if kind == "G0":
                run = None
            else:
                shape = feed, "Y" in line
                run = run or shape
                self.assertEqual(run, shape, line)

    def test_beam_is_off_before_every_pause(self):
        # The controller keeps the beam on through G4 and M34 after a powered G1.
        for text in (HEAD + CUT + "M5\nM2\n", HEAD + CUT + fill() + CUT + "M5\nM2\n",
                     HEAD + fill(over=0) + CUT + "M5\nM2\n"):
            last = "G0"
            for line in convert(text, 3).gcode.splitlines():
                if re.match(r"G[01] [XYZ]", line):
                    last = line
                elif re.match(r"G4|M34|M6", line):
                    self.assertTrue(last == "G0" or last.startswith("G0") or last.endswith("S0"), last)
            self.assertRegex(convert(text, 3).gcode, r"G0 X\S+\nM4 S0\nG0\nM4 S0\nG4 P0\.1")

    def test_overscan_is_trimmed_only_with_the_laser_off(self):
        text = HEAD + fill(x0=2, x1=42) + FOOT
        job = convert(text, 3)
        self.assertEqual(job.bounds[0], 0)
        self.assertEqual(job_strokes(job.gcode), source_strokes(text.replace("X-4", "X0")))
        self.assertIn("4.0 mm of laser-off overscan trimmed", job.summary(3))
        self.assertTrue(any("free bed" in w for w in job.warnings))
        for bad in (fill(x0=-1, x1=42), fill(x0=460, x1=491), "G0 X-60Y5\nG1 X5S0F600\nG1 X9S500\n",
                    "G0 X-3Y5\nG1 X5S500F600\n", "G0 X5Y5\nG1 X5Y295S0F600\nG1 X9Y200S500\n"):
            with self.subTest(bad=bad[:30]), self.assertRaisesRegex(JobError, "off the 490 x 290"):
                convert(HEAD + bad + FOOT, 3)

    def test_outline_off_the_bed_is_refused(self):
        with self.assertRaisesRegex(JobError, "Line 7: the outline goes off"):
            convert(HEAD + "G0 X470Y10\nG1 X495S0F6000\nG1 Y20\n" + FOOT, 3)

    def test_moves_below_one_motor_step_are_dropped(self):
        text = HEAD + "G0 X10Y10\nG1 X10S500F600\nG1 X10.003\nG1 X12\nG1 X12\n" + FOOT
        self.assertEqual([m[1] for m in moves(convert(text, 3).gcode) if m[0] == "G1"], [12])

    def test_tiny_moves_join_the_next_and_powers_stay(self):
        text = HEAD + "G0 X10Y10\nG1 X10.015S500F600\nG1 X10.03\nG1 X10.045S200\nG1 X12S500\n" + FOOT
        self.assertEqual([(m[1], m[3]) for m in moves(convert(text, 3).gcode) if m[0] == "G1"],
                         [(10.03, 500), (10.045, 200), (12, 500)])
        far = HEAD + "G0 X10Y10\n" + "".join(f"G1 X{10+k/100:.2f}Y{10+k/200:.3f}S500F600\n"
                                              for k in range(1, 400)) + FOOT
        points = [m[1:3] for m in moves(convert(far, 3).gcode) if m[0] == "G1"]
        self.assertEqual(points[-1], (13.99, 11.995))
        self.assertTrue(all(b[0] - a[0] < .05 for a, b in zip(points, points[1:])))

    def test_small_arcs_do_not_turn_sharply(self):
        gcode = convert(HEAD + "G0 X20Y20\nG2 X20Y20I2J0S500F600\n" + FOOT, 3).gcode
        points = [(20, 20)] + [m[1:3] for m in moves(gcode) if m[0] == "G1"]
        self.assertTrue(72 <= len(points) - 1 <= 90)
        for x, y in points:
            self.assertAlmostEqual(((x-22)**2 + (y-20)**2)**.5, 2, delta=.002)

    def test_power_below_one_step_is_off(self):
        self.assertFalse(convert(HEAD + "G0 X1Y1\nG1 X9S0.6F600\n" + FOOT, 3).fires)

    def test_limits_refuse_cuts_and_slow_travel(self):
        text = HEAD + "G0 X10Y10\nG1 X20S0F6000\nG1 X30S300F900\nG0 X50Y50\n" + FOOT
        free = convert(text, 3)
        self.assertIn("G0 F8000", free.gcode)
        with self.assertRaisesRegex(JobError, r"Line 8: power 30% is above the 25% limit"):
            convert(text, 3, max_power=250)
        with self.assertRaisesRegex(JobError, r"Line 8: cutting speed 15 mm/s is above the 12 mm/s limit"):
            convert(text, 3, max_speed=12)
        job = convert(text, 3, max_power=300, max_speed=15)
        feeds = [float(f) for f in re.findall(r"F([\d.]+)", job.gcode)]
        self.assertLessEqual(max(feeds), 900)
        self.assertEqual({m[4] for m in moves(job.gcode)}, {900})
        self.assertEqual(job_strokes(job.gcode), job_strokes(free.gcode))
        self.assertGreater(job.seconds, free.seconds)
        # A limit above the machine's own changes nothing.
        self.assertEqual(convert(text, 3, max_power=5000, max_speed=900).gcode, free.gcode)
        for bad in (dict(max_power=-1), dict(max_speed=0), dict(max_speed=float("nan")),
                    dict(max_power="300"), dict(max_speed=True)):
            with self.subTest(bad=bad), self.assertRaisesRegex(JobError, "limit is not usable"):
                convert(text, 3, **bad)

    def test_limited_engraving_and_frame(self):
        with self.assertRaisesRegex(JobError, "power 70%"):
            convert(HEAD + fill() + FOOT, 3, max_power=500)
        with self.assertRaisesRegex(JobError, "cutting speed 150 mm/s"):
            convert(HEAD + fill() + FOOT, 3, max_speed=100)
        job = convert(HEAD + "G0 X10Y10\nG1 X90S0F6000\nG1 Y50\nM5\nM2\n", 3, max_power=0, max_speed=20)
        self.assertLessEqual(max(float(f) for f in re.findall(r"F([\d.]+)", job.gcode)), 1200)

    def test_warnings(self):
        def notes(body, head=HEAD):
            return " ".join(convert(head + body + FOOT, 3).warnings)
        self.assertEqual(notes(CUT), "")
        self.assertIn("Power 10% may leave no mark", notes(CUT.replace("S600", "S100")))
        self.assertIn("slower than any stock preset", notes(CUT.replace("F900", "F120")))
        self.assertIn("at most, not 250", notes(CUT.replace("F900", "F15000")))
        self.assertIn("Constant power", notes("M3\n" + CUT))
        self.assertIn("Air assist stays on", notes(CUT + "M9\nG0 X50Y50\nG1 X60S600\n"))
        self.assertEqual(notes(CUT, HEAD.replace("M8\n", "")), "")
        dense = "".join(f"G0 X40Y{50+k/10:.1f}\nG1 X50S0F12000\n" +
                        "".join(f"G1 X{50+i*.03:.2f}S{300+i%2*50}\n" for i in range(1, 2001)) + "G1 X120S0\n"
                        for k in range(6))
        self.assertIn("lines a second", notes(dense))


class SpeedTest(unittest.TestCase):
    """Time savers. That no lit step changes is replayed in check_jobs.py speed."""

    @staticmethod
    def uneven(feed, two_way, seed=1):
        rng, text = random.Random(seed), HEAD
        for k in range(12):
            a, b = 100 + rng.uniform(0, 30), 160 + rng.uniform(0, 30)
            a, b, way = (b, a, -1) if two_way and k % 2 else (a, b, 1)
            text += (f"G0 X{a-way*13:.3f}Y{100+k/10:.1f}\nG1 X{a:.3f}F{feed}S0\nG1 X{b:.3f}S400\n"
                     f"G1 X{b+way*13:.3f}S0\n")
        return text + FOOT

    @staticmethod
    def rows(gcode):
        """(start, lit from, lit to, end) of every engraving row."""
        out, start, x, lit = [], 0., 0., False            # lit: this group already has a stroke
        for kind, nx, _, power, *_ in moves(gcode):
            if kind == "G1" and power:
                out.append([start, x, nx, nx])
                lit = True
            elif kind == "G1" and lit:
                out[-1][3] = nx
            elif kind == "G0":
                start, lit = nx, False
            x = nx
        return out

    def test_joined_rows_only_get_longer_run_ups(self):
        for feed in (3000, 9000, 15000):
            for two_way in (True, False):
                text = self.uneven(feed, two_way)
                job = convert(text, 3)
                self.assertEqual(job_strokes(job.gcode), source_strokes(text))
                rows = self.rows(job.gcode)
                self.assertEqual(len(rows), 12)
                for start, a, b, end in rows:
                    way = 1 if b > a else -1
                    self.assertGreaterEqual(way * (a - start), 12.999)
                    self.assertGreaterEqual(way * (end - b), 12.999)
        rows = self.rows(convert(self.uneven(15000, True), 3).gcode)
        self.assertTrue(any(p[3] == q[0] for p, q in zip(rows, rows[1:])))

    def test_options_keep_the_marks_and_save_time(self):
        gap = HEAD + fill(feed=3000, x0=50, x1=200, over=10) + FOOT
        far = HEAD + CUT + CUT.replace("X10Y10", "X300Y12") + FOOT
        for text, option in ((gap, "fast_gaps"), (gap, "trim_overscan"), (far, "fast_travel")):
            with self.subTest(option):
                plain, quick = convert(text, 3), convert(text, 3, **{option: True})
                self.assertEqual(job_strokes(quick.gcode), source_strokes(text))
                self.assertLess(quick.seconds, plain.seconds)
        # The stroke after a gap gets the same run-up as the start of a row.
        need = _run_up(3000, X_ONLY) + 1
        for start, a, b, end in self.rows(convert(gap, 3, fast_gaps=True).gcode):
            self.assertGreaterEqual(min(abs(a - start), abs(end - b)), need - .002)
        # At 250 mm/s a stop costs more than it saves.
        text = HEAD + fill(feed=15000, x0=50, x1=140, over=13) + FOOT
        self.assertEqual(convert(text, 3).gcode, convert(text, 3, fast_gaps=True).gcode)

    def test_equal_neighbours_share_their_settings(self):
        text = HEAD + fill(y=50) + fill(y=80) + FOOT
        self.assertEqual(convert(text, 3).gcode.count("G4 P0.1"), 2)     # the start and the footer

    def test_diagonal_hatch_keeps_its_run_out(self):
        # Without it the head would brake while the beam is still on.
        text = HEAD + "G0 X10Y10\nG1 X12Y12S0F6000\nG1 X20Y20S500\nG1 X22Y22S0\n" + fill() + FOOT
        self.assertIn("G1 X-20.000 Y-20.000 S500\nG1 X-22.000 Y-22.000 S0\n", convert(text, 3).gcode)

    def test_estimate_includes_the_focus_move(self):
        thin, thick = (convert(HEAD + CUT + FOOT, t).seconds for t in (3, 11))
        self.assertAlmostEqual(thin - thick, 8 / 4)


class AirTest(unittest.TestCase):
    OFF = HEAD.replace("M8", "M9")
    FILL = fill(y=100)

    def test_whole_job(self):
        header = "M19 S1\nM18 S0\nG0 F10000\nG4 P1.5\n" + "M34 S0\n" * 700 + "M15 S0\n"
        for text, options, air in ((HEAD + CUT, {}, "on"), (self.OFF + CUT, {}, "off"),
                                   (HEAD + CUT, dict(air="off"), "off"), (self.OFF + CUT, dict(air="on"), "on"),
                                   (HEAD + CUT + "M9\n" + self.FILL, dict(air="off"), "off"),
                                   # An Air switch that LightBurn never mentions counts as on.
                                   (HEAD.replace("M8\n", "") + CUT, {}, "on")):
            with self.subTest(options=options, air=air):
                job = convert(text + FOOT, 3, **options)
                self.assertEqual(job.air, air)
                self.assertIn(f"air assist {air}", job.summary(3))
                self.assertEqual(job.gcode.count("M15"), air == "off")
                self.assertEqual(header in job.gcode, air == "off")
                self.assertEqual(any("Flames" in w for w in job.warnings), air == "off")
                self.assertEqual(job_strokes(job.gcode), job_strokes(convert(text + FOOT, 3).gcode))
        self.assertEqual(convert(self.OFF + self.FILL + FOOT, 3).warnings, ())      # engraving
        self.assertEqual(convert(HEAD + CUT + FOOT, 3).warnings, ())
        with self.assertRaisesRegex(JobError, "auto, on or off"):
            convert(HEAD + CUT + FOOT, 3, air=True)

    def test_mixed_job_keeps_air_on_by_default(self):
        job = convert(HEAD + CUT + "M9\n" + self.FILL + FOOT, 3)
        self.assertEqual((job.air, job.gcode.count("M15")), ("on", 0))
        self.assertIn("Air assist stays on", " ".join(job.warnings))

    def test_per_layer_waits_for_the_layer_before(self):
        text = HEAD + CUT + "M9\n" + self.FILL + "M8\n" + CUT + "M9\n" + CUT + FOOT
        job, plain = convert(text, 3, air_per_layer=True), convert(text, 3)
        self.assertEqual(job.air, "mixed")
        self.assertEqual(re.findall(r"M15 S\d", job.gcode), ["M15 S0", "M15 S1", "M15 S0"])
        for found in re.finditer(r"M15 S(\d)\n(.*)", job.gcode):
            before = job.gcode[:found.start()].splitlines()
            self.assertEqual(before[-700:], ["M34 S0"] * 700)
            self.assertRegex(before[-701], r"^G0 X\S+ Y\S+$")
            self.assertEqual(found[2] == "G4 P1", found[1] == "1")
        self.assertEqual(job_strokes(job.gcode), job_strokes(plain.gcode))
        self.assertIn("Flames", " ".join(job.warnings))

    def test_other_switches_are_never_used(self):
        for text in (self.OFF + CUT + FOOT, HEAD + CUT + "M9\n" + self.FILL + FOOT):
            for options in ({}, dict(air="off"), dict(air_per_layer=True)):
                self.assertNotRegex(convert(text, 3, **options).gcode, r"M19 S0|M7\b|M8\b|M9\b|M16")

    def test_laser_off_order_job(self):
        job = make_air_test.make(3)
        self.assertEqual((job.fires, job.air), (False, "mixed"))
        self.assertFalse(any(m[3] for m in moves(job.gcode)))
        self.assertEqual(re.findall(r"M15 S\d", job.gcode), ["M15 S0", "M15 S1"])
        with tempfile.TemporaryDirectory() as folder:
            name = Path(folder) / "air.gcode"
            make_air_test.main(["--thickness", "3", "--output", str(name)])
            self.assertEqual(name.read_text(), job.gcode)


class ReadingTest(unittest.TestCase):
    def test_powered_first_move_is_refused(self):
        # It would burn all the way from the home corner.
        for bad in ("G1 X200Y200S700F600\n", "G1 X0.001Y0.001S700F600\nG1 X9\n"):
            with self.subTest(bad), self.assertRaisesRegex(JobError, "Line 6: the first move has the laser on"):
                convert(HEAD + bad + FOOT, 3)
        convert(HEAD + "G1 X200Y200S0F600\nG1 X210S700\n" + FOOT, 3)

    def test_fast_and_careful_readers_agree(self):
        text = HEAD + CUT + fill() + FOOT
        slow = re.sub(r"^(G[01] X.*)$", r"\1 (x)", text, flags=re.M).replace("G1 X", "g1x")
        self.assertEqual(convert(text, 3).gcode, convert(slow, 3).gcode)
        self.assertEqual(convert(text.replace("\n", "\r\n"), 3).gcode, convert(text, 3).gcode)

    def test_bad_lines_are_refused_with_their_number(self):
        for bad in ("G1 X1Y2X3", "G1 X1e2", "G1 X--1", "G1 X5 Y", "G38 X1", "G4 P1", "G1 X5S-1", "G1 X5F0"):
            with self.subTest(bad=bad), self.assertRaisesRegex(JobError, "^Line 7: "):
                convert(HEAD + "G0 X1Y1\n" + bad + "\n" + FOOT, 3)

    def test_large_photo(self):
        shades = tuple(100 + 97*i % 800 for i in range(400))
        text = HEAD + fill(rows=250, shades=shades, x0=60, x1=100) + FOOT
        job = convert(text, 3)
        self.assertGreater(job.moves, 100_000)
        self.assertLess(len(job.gcode), 1.4 * len(text))
        self.assertLess(max(map(len, job.gcode.splitlines())), 64)      # controller limit 127
        shown = job.outline()
        count = sum(len(line) - 1 for kind in ("powered", "travel") for line in shown[kind])
        self.assertTrue(50 < count <= 5000)


class DisplayTest(unittest.TestCase):
    def test_outline(self):
        shown = convert(HEAD + CUT + FOOT, 3).outline()
        self.assertEqual(shown["powered"], [[[10, 10], [30, 10], [30, 30], [10, 30], [10, 10]]])
        self.assertEqual(shown["travel"], [[[10, 10], [0, 0]]])
        json.dumps(shown)
        job = convert(HEAD + fill(rows=300) + FOOT, 3)
        for limit in (1, 10, 500):
            shown = job.outline(limit)
            points = [p for kind in ("powered", "travel") for line in shown[kind] for p in line]
            self.assertLessEqual(sum(len(line) - 1 for kind in ("powered", "travel")
                                     for line in shown[kind]), limit)
            self.assertTrue(points and all(40 <= x <= 100 and 0 <= y <= 80 or (x, y) == (0, 0)
                                           for x, y in points))
        with self.assertRaises(ValueError):
            job.outline(0)

    def test_time_matches_the_motion_model(self):
        for length in (5, 50, 300):
            for speed in (50, 150, 200):
                for limits in (X_ONLY, WITH_Y):
                    model = compare_straight(length, 5, speed, limits[1], 20000)["stock"]["seconds"]
                    self.assertAlmostEqual(_group_time(length, speed*60, limits), model,
                                           delta=.01 + .06*model)
        self.assertLess(_run_up(15000, X_ONLY), 11.2)
        x_only = convert(HEAD + fill(feed=12000, over=30) + FOOT, 3)
        both = convert(HEAD + fill(feed=12000, over=30) + FOOT, 3, x_only_rows=False)
        self.assertLess(x_only.seconds, both.seconds)


class CardTest(unittest.TestCase):
    def test_grid_never_exceeds_the_stock_preset(self):
        for record in library.presets():
            text, job, legend = cards.grid(record["material"], record["thickness_mm"], record["operation"])
            self.assertEqual(len(legend), 12)
            self.assertLessEqual(job.peak_power, record["power_percent"] * 10)
            lit = [m for m in moves(job.gcode) if m[3]]
            self.assertGreaterEqual(min(m[4] for m in lit), record["speed_mm_s"] * 60)
            self.assertEqual(job.raster, record["operation"] == "engrave")
            self.assertFalse(any("free bed" in w for w in job.warnings), job.warnings)
        self.assertTrue(cards.grid("Acrylic", 3, "cut", speeds=[5])[2][-1].startswith("WARNING"))
        for bad in (dict(speeds=[3]), dict(powers=[101]), dict(speeds=list(range(5, 45)))):
            with self.assertRaises(cards.CardError):
                cards.grid("Acrylic", 3, "cut", **bad)
        with self.assertRaisesRegex(cards.CardError, "no cut preset"):
            cards.grid("Slate", 3, "cut")

    def test_focus_is_one_job_per_height(self):
        made = cards.focus(3, 30, 15)
        self.assertEqual([c[0] for c in made], [5, 4.5, 4, 3.5, 3])
        self.assertEqual([c[2].gcode.splitlines()[0] for c in made],
                         ["G0 Z-16.00", "G0 Z-16.50", "G0 Z-17.00", "G0 Z-17.50", "G0 Z-18.00"])
        self.assertEqual(len({c[2].marked for c in made}), 5)
        with self.assertRaisesRegex(cards.CardError, "gap under the lens"):
            cards.focus(3, 30, 15, offsets=(-.5, 0))
        self.assertEqual(cards.focus(3, 30, 15, offsets=(-.5, 0), closer=True)[-1][0], 2.5)

    def test_scan_card_marks_both_directions_alike(self):
        text, job, legend = cards.scan(3, 30, [80, 250])
        self.assertEqual({m[5] for m in moves(job.gcode) if m[3]}, {3})
        strokes = job_strokes(job.gcode)
        right = {(a, u) for a, b, u, v, s in strokes if u > a}
        left = {(u, a) for a, b, u, v, s in strokes if u < a}
        self.assertEqual(right, left)
        self.assertEqual(len(right), 3)
        report = analyze_measurements({"mode": "scanning_offset", "measurements": [
            {"speed_mm_s": v, "separation_mm": d} for v in (80, 250) for d in (.1, .12, .11)]})
        self.assertEqual(len(report["summary"]["by_speed"]), 2)

    def test_command_writes_files(self):
        with tempfile.TemporaryDirectory() as folder:
            name = Path(folder) / "card.gcode"
            cards.main(["scan", "--thickness", "3", "--power", "30", "--speeds", "80", "--output", str(name)])
            convert(name.read_text(), 3)


class LibraryTest(unittest.TestCase):
    def test_generated_files_are_current(self):
        records = library.presets()
        self.assertEqual((library.ROOT / "data/Laserbox-materials.clb").read_text(encoding="utf-8"),
                         library.clb_text(records))
        self.assertEqual((library.ROOT / "data/Laserbox-materials.json").read_text(encoding="utf-8"),
                         library.json_text(records))

    def test_both_files_hold_the_same_presets(self):
        records = json.loads(library.json_text(library.presets()))["presets"]
        self.assertEqual(len(records), 42)
        self.assertEqual(len({r["id"] for r in records}), 42)
        entries = []
        for material in ET.fromstring(library.clb_text(library.presets())):
            for entry in material:
                setting = entry[0]
                value = {e.tag: e.get("Value") for e in setting}
                self.assertIn("starting point", entry.get("Desc"))
                entries.append((material.get("name"), max(0, float(entry.get("Thickness"))),
                                {"Cut": "cut", "Scan": "engrave"}[setting.get("type")],
                                float(value["maxPower"]), float(value["speed"]), int(value["numPasses"])))
        self.assertEqual(sorted(entries), sorted(
            (r["material"], r["thickness_mm"], r["operation"], r["power_percent"], r["speed_mm_s"],
             r["passes"]) for r in records))



class RelativeTest(unittest.TestCase):
    """LightBurn 2.2.00 writes engraving rows in G91 (seen 29 December 2026)."""
    HEAD = "G21 G90 G94\nG00 G17 G40 G21 G54\nG90\nM4\nM9\n"
    TAIL = "M9\nG1 S0\nM5\nG90\nM2\n"

    def pair(self, rows=60):
        """The same two-way engraving, relative as LightBurn sends it and absolute."""
        rel, full = [self.HEAD + "G0 X175.879Y116.947\nG91\n"], [self.HEAD + "G0 X175.879Y116.947\n"]
        x, y = 175879, 116947
        steps = ((-3750, 0), (-13355, 160), (-8399, 0), (-2368, 160), (-3750, 0))
        for row in range(rows):
            for k, (dx, s) in enumerate(steps if row % 2 == 0 else [(-d, p) for d, p in reversed(steps)]):
                x += dx
                speed = "F9000" if not row and not k else ""
                rel.append(f"G1 X{dx/1000:g}{speed}S{s}\n")
                full.append(f"G1 X{x/1000:.3f}{speed}S{s}\n")
            y -= 85
            rel.append("G1 Y-0.085S0\n")
            full.append(f"G1 Y{y/1000:.3f}S0\n")
        rel.append("G90\nG0 X10Y10\nG91\nG1 X5S160\nG1 Y.5\nG90\nG1 X20Y20\n")
        full.append("G0 X10Y10\nG1 X15S160\nG1 Y10.5\nG1 X20Y20\n")
        return "".join(rel) + self.TAIL, "".join(full) + self.TAIL

    def test_relative_equals_absolute(self):
        rel, full = (convert(text, 3) for text in self.pair())
        self.assertEqual(rel.gcode, full.gcode)
        self.assertEqual((rel.bounds, rel.peak_power, rel.raster), (full.bounds, 160, True))
        self.assertIn("M34 S1", rel.gcode)

    def test_no_drift_over_many_small_steps(self):
        steps = "G1 X0.001S160F6000\n" + "G1 X0.001\n" * 99_999
        job = convert(self.HEAD + "G0 X100Y100\nG91\n" + steps + self.TAIL, 3)
        self.assertAlmostEqual(job.bounds[2], 200, places=3)

    def test_still_refused(self):
        for body, why in (("G91\nG1 X5Y5S160F600\n", "Absolute Coords"),
                          ("G0 X480Y10\nG91\nG1 X20S160F600\n", "off the"),
                          ("G0 X5Y10\nG91\nG1 X-6S160F600\n", "off the")):
            with self.subTest(body), self.assertRaisesRegex(JobError, why):
                convert(self.HEAD + body + self.TAIL, 3)


if __name__ == "__main__":
    unittest.main()
