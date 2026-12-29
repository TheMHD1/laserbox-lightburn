"""Synthetic Connect previews only. No job files, sockets or devices."""
from copy import deepcopy
import json
import math
import unittest
from unittest.mock import patch

from laserbox.connect.raster_proof import MAX_SEGMENTS, rasterize
from laserbox.connect.receiver import PreviewStore

try:
    from PIL import Image
except ImportError:
    Image = None


def preview(positions=(10, 11), *, runs=None, vertical=False, one_way=False,
            extra="", source="G-code file"):
    """Specify each interval by its right edge and request, starting at 9 mm."""
    runs = runs or [(10, 0), (11, 250), (12, 0), (13, 500), (14, 1000), (15, 0)]
    along, across = "YX" if vertical else "XY"
    lines = ["G90 G21", "M4 S0 F600"]
    for i, pos in enumerate(positions):
        spans = [(a, b, s) for a, (b, s) in zip([9] + [b for b, _ in runs], runs)]
        if i % 2 and not one_way:
            spans = [(b, a, s) for a, b, s in reversed(spans)]
        lines.append(f"G0 {along}{spans[0][0]} {across}{pos}")
        lines.extend(f"G1 {along}{b} S{s}" for _, b, s in spans)
    lines += [extra, "M5 M2"]
    return PreviewStore().preview("\n".join(lines).encode(), source)


@unittest.skipUnless(Image, "Pillow is optional outside the Mac release")
class RasterProofTests(unittest.TestCase):
    def test_serpentine_levels_blanks_and_metadata(self):
        p = preview(extra="G0 X0 Y0", source="GRBL preview")
        original = deepcopy(p)
        image, meta = rasterize(p)
        self.assertEqual(p, original)
        self.assertEqual(image.mode, "L")
        self.assertEqual(image.size, (6, 2))
        self.assertEqual(image.tobytes(), bytes([255, 191, 255, 128, 0, 255] * 2))
        self.assertEqual(meta["kind"], "raster")
        self.assertEqual(meta["axis"], "X")
        self.assertEqual(meta["direction"], "serpentine")
        self.assertEqual(meta["power_levels"], 3)
        self.assertEqual(meta["rows"], 2)
        self.assertEqual(meta["bounds"], [9, 9.5, 15, 11.5])
        self.assertEqual(meta["marked_bounds"], [10, 10, 14, 11])
        self.assertEqual(meta["pixel_mm"], [1, 1])
        self.assertIn("requested levels", meta["interpretation"])
        text = json.dumps(meta, allow_nan=False)
        self.assertLess(len(text), 1200)
        self.assertNotIn(p["sha256"], text)
        image.putpixel((0, 0), 0)
        self.assertEqual(rasterize(p)[0].getpixel((0, 0)), 255)

    def test_vertical_descending_coordinates_and_asymmetric_rows(self):
        p = preview([11, 10], vertical=True)
        for edge in p["segments"]:
            if edge[0] == 11 and edge[4] == 250:
                edge[4] = 1
        image, meta = rasterize(p)
        self.assertEqual(image.size, (2, 6))
        self.assertEqual(image.tobytes(), bytes([255, 255, 191, 254, 255, 255,
                                                 128, 128, 0, 0, 255, 255]))
        self.assertEqual(meta["axis"], "Y")
        self.assertEqual(meta["bounds"], [9.5, 9, 11.5, 15])
        self.assertEqual(meta["marked_bounds"], [10, 10, 11, 14])
        self.assertEqual(meta["power_levels"], 4)

    def test_fill_one_way_rounded_pitch_and_constant_scale(self):
        p = preview([20, 19.915, 19.831, 19.746], one_way=True, runs=[(10, 250)])
        image, meta = rasterize(p)
        self.assertEqual(meta["kind"], "fill")
        self.assertEqual(meta["direction"], "one-way")
        self.assertAlmostEqual(meta["pitch_mm"], .254 / 3)
        self.assertEqual(image.size, (12, 4))
        self.assertEqual(image.getextrema(), (191, 191))
        left, top, right, bottom = meta["bounds"]
        dx, dy = meta["pixel_mm"]
        self.assertAlmostEqual(dx * meta["width"], right - left)
        self.assertAlmostEqual(dy * meta["height"], bottom - top)

    def test_thin_white_margins_survive_both_sweep_directions(self):
        runs = [(9.125, 0), (10, 200), (10.875, 600), (11, 0)]
        image, meta = rasterize(preview(runs=runs))
        self.assertEqual(meta["pixel_mm"], [.125, 1])
        self.assertEqual(image.tobytes(), bytes(([255] + [204] * 7 + [102] * 7 + [255]) * 2))

    def test_fine_blank_and_power_run_at_half_pixel_boundaries(self):
        # Tiny same-level subdivision must not force excess resolution.
        runs = [(9.00001, 200), (9.375, 200), (9.625, 0), (9.875, 600), (11, 800)]
        for vertical in (True, False):
            image, meta = rasterize(preview(runs=runs, vertical=vertical))
            if vertical:
                image = image.transpose(Image.Transpose.TRANSPOSE)
            self.assertEqual(image.size, (8, 2))
            self.assertEqual(image.tobytes(), bytes([204, 204, 255, 102, 51, 51, 51, 51] * 2))
            self.assertEqual(meta["pixel_mm"], [1, .25] if vertical else [.25, 1])


class RasterProofValidationTests(unittest.TestCase):
    def test_unfinished_relative_and_inconsistent_previews(self):
        p = preview()
        for field, bad in [("errors", ["invalid"]), ("preview_origin", "other"),
                           ("relative_moves", True), ("program_end", False), ("handoff", None),
                           ("segment_count", True), ("segment_count", MAX_SEGMENTS + 1),
                           ("segments", p["segments"][:-1]), ("rates_mm_min", []),
                           ("laser_modes", []), ("start_xy", [1, 0]), ("end_xy", [0, 0]),
                           ("powered_bounds", None), ("arcs", 1), ("source", "GRBL preview"),
                           ("stream_outcome", "cancelled"), ("stream_outcome", "playing")]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                rasterize({**p, field: bad})
        for field, index, bad in [("segments", 0, [0, 0, 8, 10, 0]),
                                  ("segments", 0, [0, 0, math.inf, 10, 0]),
                                  ("segments", 0, [0, 0, 9, 10, True]),
                                  ("rates_mm_min", 2, None), ("rates_mm_min", 2, math.nan),
                                  ("laser_modes", 2, 5)]:
            changed = deepcopy(p)
            changed[field][index] = bad
            with self.subTest(field=field, bad=bad), self.assertRaises(ValueError):
                rasterize(changed)

    def test_mixed_marks_multiple_groups_and_uncertain_pitch(self):
        for p in [preview([10]), preview([10, 11, 11, 12]), preview([10, 11, 15, 16]),
                  preview([10, 10.1, 10.2, 10.3, 10.4, 10.6]),
                  preview(extra="G1 X12 Y15 S150"), preview(extra="G1 Y15 S150")]:
            p["scans"] = preview()["scans"]  # stale summary must not conceal other marks
            with self.subTest(bounds=p["bounds"]), self.assertRaises(ValueError):
                rasterize(p)

    def test_dimension_and_area_limits_before_allocation(self):
        tiny = preview([0, 1])
        for edge in tiny["segments"]:
            for i in (1, 3):
                edge[i] *= 1e-320
        tiny["powered_bounds"][3] = tiny["end_xy"][1] = 1e-320
        for p in [tiny, preview([10, 10.0001]), preview(runs=[(9.000001, 100), (11, 500)])]:
            with self.assertRaisesRegex(ValueError, "pixels"):
                rasterize(p)
        with patch("laserbox.connect.raster_proof.MAX_PIXELS", 11):
            with self.assertRaisesRegex(ValueError, "pixels"):
                rasterize(preview())
        with patch("laserbox.connect.raster_proof.MAX_SIDE", 3):
            with self.assertRaisesRegex(ValueError, "side"):
                rasterize(preview([10, 11, 12, 13], runs=[(10, 200), (11, 500)]))


if __name__ == "__main__":
    unittest.main()
