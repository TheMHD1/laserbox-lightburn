import copy
import json
import math
import unittest

from laserbox.connect.virtual_frame import outline
from laserbox.preview import MAX_SEGMENTS, analyze_preview


def sample():
    # Two marked strokes with a repeated point and a concavity. The intervening
    # blank feed and rapid reach the far corner of the virtual workspace.
    preview = analyze_preview(
        "G90G21\nG0X3Y4\nM4G1X9F600S100\nX15\nX6Y5\nX500Y300S0\n"
        "G0X3Y12\nG1Y4S200\nY12\nM5M2"
    )
    preview["revision"] = 29
    return preview


class VirtualFrameTests(unittest.TestCase):
    def test_only_marked_endpoints_count_and_input_is_unchanged(self):
        p = sample()
        before = copy.deepcopy(p)
        hull = outline(p)
        box = outline(p, "rectangle")
        self.assertEqual(hull["xy"], [[3, 4], [15, 4], [3, 12], [3, 4]])
        self.assertEqual(box["xy"], [[3, 4], [15, 4], [15, 12], [3, 12], [3, 4]])
        self.assertEqual(hull["area_mm2"], 48)
        self.assertEqual(box["area_mm2"], 96)
        self.assertAlmostEqual(hull["perimeter_mm"], 20 + math.hypot(12, 8))
        self.assertEqual(box["perimeter_mm"], 40)
        for frame in (hull, box):
            self.assertEqual(frame["vertices"], len(frame["xy"]) - 1)
            self.assertEqual(frame["revision"], 29)
            self.assertEqual(frame["bounds_mm"], [3, 4, 15, 12])
            self.assertEqual(frame["slack_mm"], [3, 4, 485, 288])
            self.assertEqual(frame["approach_mm"], 5)
            self.assertEqual(frame["total_mm"], frame["perimeter_mm"] + 10)
            self.assertEqual(frame["requested_power"], 0)
            self.assertIs(frame["simulated"], True)
            self.assertTrue(frame["clockwise"])
            self.assertEqual(frame, json.loads(json.dumps(frame, allow_nan=False)))
            frame["xy"][0][0] = 500
            self.assertEqual(frame["xy"][-1][0], 3)
        self.assertEqual(p, before)

    def test_shortest_vertex_approach_and_reverse_winding(self):
        p = analyze_preview("G0X1Y50\nM4G1X3Y4S1F60\nX80Y0\nM5")
        self.assertEqual(outline(p)["xy"], [[3, 4], [80, 0], [1, 50], [3, 4]])
        for kind in ("hull", "rectangle"):
            forward = outline(p, kind)
            reverse = outline(p, kind, clockwise=False)
            self.assertEqual(reverse, dict(forward, clockwise=False, xy=forward["xy"][::-1]))
        tie = analyze_preview("G0X4Y3\nM4G1X3Y4S1F60\nX5Y5\nM5")
        self.assertEqual(outline(tie)["xy"][0], [3, 4])

    def test_lines_go_out_and_back_without_fabricating_width(self):
        for start, end in (((0, 0), (500, 0)), ((16, 10), (16, 300)), ((7, 5), (9, 5))):
            p = analyze_preview(f"G0X{end[0]}Y{end[1]}\nM4G1X{start[0]}Y{start[1]}S10F60\nM5")
            for kind in ("rectangle", "hull"):
                for clockwise in (False, True):
                    frame = outline(p, kind, clockwise=clockwise)
                    self.assertEqual(frame["xy"], [list(start), list(end), list(start)])
                    self.assertEqual(frame["vertices"], 2)
                    self.assertEqual(frame["area_mm2"], 0)
                    self.assertEqual(frame["perimeter_mm"], 2 * math.dist(start, end))

    def test_exact_decimal_collinearity_and_small_bend(self):
        p = analyze_preview("G0X.1Y.3\nM4G1X.2Y.5S1F60\nX.3Y.7\nM5")
        self.assertEqual(outline(p)["xy"], [[.1, .3], [.3, .7], [.1, .3]])
        self.assertEqual(outline(p, "rectangle")["vertices"], 4)
        p = analyze_preview("G0X.1Y.3\nM4G1X.2Y.5000000000000001S1F60\nX.3Y.7\nM5")
        self.assertEqual(outline(p)["area_mm2"], 1e-17)

    def test_arc_chords_include_extrema(self):
        p = analyze_preview("G0X20Y10\nM4G3I-10J0S1F600\nM5")
        hull = outline(p)
        self.assertEqual(hull["bounds_mm"], [0, 0, 20, 20])
        self.assertTrue(313 < hull["area_mm2"] < math.pi * 100)
        self.assertTrue(62 < hull["perimeter_mm"] < math.tau * 10)
        self.assertEqual(hull["vertices"], p["arc_chords"])

    def test_validation(self):
        p = sample()
        for kind in ("frame", "rubber", None, 1, []):
            with self.assertRaises(ValueError):
                outline(p, kind)
        with self.assertRaises(ValueError):
            outline(p, clockwise=1)
        invalid = [None, {}, analyze_preview("G0X1"), analyze_preview("G91M4G1X1S1F1\nM5"),
                   analyze_preview("G0X1\nM4G1Y2S1F1\nZ1"), dict(p, preview_origin="center"),
                   dict(p, start_xy=[1, 0]), dict(p, segment_count=1), dict(p, revision=True),
                   dict(p, rates_mm_min=[]), dict(p, powered_bounds=[0, 0, 500, 300])]
        for field, value in ((0, 4), (2, 501), (2, float("inf")), (4, float("nan")), (4, True)):
            row = copy.deepcopy(p)
            row["segments"][1][field] = value
            invalid.append(row)
        for i, row in enumerate(invalid):
            with self.subTest(i=i), self.assertRaises(ValueError):
                outline(row)

    def test_segment_limit_and_repeated_marks(self):
        p = analyze_preview("M4G1X1S1F60\nX0\nM5")
        p.update(segments=p["segments"] * (MAX_SEGMENTS // 2), rates_mm_min=[60] * MAX_SEGMENTS,
                 segment_count=MAX_SEGMENTS)
        self.assertEqual(outline(p)["xy"], [[0, 0], [1, 0], [0, 0]])
        p["segment_count"] += 1
        p["segments"].append(p["segments"][0])
        p["rates_mm_min"].append(60)
        with self.assertRaises(ValueError):
            outline(p)


if __name__ == "__main__":
    unittest.main()
