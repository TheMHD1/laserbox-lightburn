"""Local GRBL preview contract and regressions for LightBurn export syntax."""

import json
import unittest
from unittest.mock import patch

from laserbox import preview
from laserbox.preview import analyze_preview


class PreviewTests(unittest.TestCase):
    def check_preview(self, text):
        result = analyze_preview(text)
        self.assertEqual(json.loads(json.dumps(result, allow_nan=False)), result)
        self.assertTrue(all(len(segment) == 5 for segment in result["segments"]))
        return result

    def test_stacked_header_absolute_xy_and_modal_lines(self):
        result = self.check_preview(
            "\ufeff; LightBurn GRBL\r\n"
            "G00 G17 G40 G21 G54\r\n"
            "g90 g94\r\n"
            "N11M04 (pass 1; S999)\r\n"
            "G0X3Y4\r\n"
            "G01 X9 F1200 S500 ; Y600\r\n"
            "Y12\r\n"
            "S250\r\n"
            "X3\r\n"
            "Y4S0\r\n"
            "M5\r\n"
            "M30\r\n"
        )
        self.assertEqual(result["lines"], 12)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["warnings"], [])
        self.assertEqual(result["segments"], [
            [0, 0, 3, 4, 0],
            [3, 4, 9, 4, 500],
            [9, 4, 9, 12, 500],
            [9, 12, 3, 12, 250],
            [3, 12, 3, 4, 0],
        ])
        self.assertEqual(result["bounds"], [0, 0, 9, 12])
        self.assertEqual(result["powered_bounds"], [3, 4, 9, 12])
        self.assertEqual(result["distance_mm"], 33)
        self.assertEqual(result["powered_mm"], 20)
        self.assertEqual(result["peak_power"], 500)
        self.assertEqual(result["peak_feed_mm_min"], 1200)

    def test_rapid_off_and_zero_power_travel(self):
        result = self.check_preview(
            "G21 G90 G0 M4 S550\nG0X1\nF900 G1\nX2\nG0X3\n"
            "G1X4\nM5\nX5\nM4 X6\nX7 S0\nX8\nM2"
        )
        self.assertEqual(result["errors"], [])
        self.assertEqual([s[-1] for s in result["segments"]], [0, 550, 0, 550, 0, 550, 0, 0])
        self.assertEqual(result["powered_mm"], 3)
        self.assertIn("drawn as travel", " ".join(result["warnings"]))

    def test_single_block_commands_and_line_endings(self):
        result = self.check_preview("N5 G21G90G94\rM4 G1 X+.5 Y.5 F 600. S1000\rM5 M02\r; end")
        self.assertEqual(result["lines"], 4)
        self.assertEqual(result["segments"], [[0, 0, .5, .5, 1000]])
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["warnings"], [])

    def test_unsupported_code_stops_preview_before_modes_can_drift(self):
        for bad in (
            "G20", "G91 G90", "G2X10Y10I5J5", "G92 X0", "G53 G0 X2", "G38.2",
            "G1Z-18", "G0 U90", "M6 P1", "M105", "$H", "!", "G4 P1", "G93",
            "G1 G0 X4", "M5 M4", "G1X2X3", "G1 XNaN", "G1 X1e3", "X1*50",
            "X1 (unfinished", "X1 )", "X" + "9" * 999, "G" + "0" * 5000,
        ):
            with self.subTest(bad=bad[:50]):
                result = self.check_preview("G0X1\n" + bad + "\nG1 F500 X999\nM2")
                self.assertTrue(result["errors"])
                self.assertIn("Partial preview", " ".join(result["warnings"]))
                self.assertLess(result["bounds"][2], 999)

    def test_relative_jog_is_simulated_only(self):
        r = self.check_preview("G21 G90 G0 X10 Y8\nG91\nG1 X-2 F50 S0\nY2\nG90 G0 X3\nM2")
        self.assertEqual(r["errors"], [])
        self.assertTrue(r["relative_moves"])
        self.assertEqual(r["segments"][-1], [8, 10, 3, 10, 0])
        self.assertIn("simulated", " ".join(r["warnings"]))
        self.assertIn("outside", analyze_preview("G91 G0 X-1")["errors"][0])

    def test_failed_block_does_not_partly_apply(self):
        result = self.check_preview("G0 X2\nG1 F500 M4 S300 X12 Z-18\nM5")
        self.assertEqual(result["segments"], [[0, 0, 2, 0, 0]])
        self.assertEqual(result["peak_power"], 0)
        self.assertIn("Line 2", result["errors"][0])
        self.assertIn("Z", result["errors"][0])

    def test_end_program_is_terminal_except_for_comments_and_blank_lines(self):
        for end in ("M2", "M30"):
            text = f"G21 G90\nM4 S200\nG1F600X1\n{end}\n\n; done\n(footer)"
            self.assertFalse(self.check_preview(text)["errors"])
            result = self.check_preview(text + "\nG0X99")
            self.assertIn("program end", result["errors"][0])
            self.assertEqual(result["segment_count"], 1)
            self.assertEqual(result["lines"], 8)

    def test_lightburn_22_duplicate_m2_after_custom_footer(self):
        body = "G21G90\nM4\nG1X20Y6F700S200\nM5\n;USER END SCRIPT\nM5\nM2\n"
        program = body + "\n;USER END SCRIPT\nM2\n"
        p=self.check_preview(program)
        self.assertFalse(p["errors"])
        self.assertEqual(p["preview_origin"],"top_left")
        self.assertIn("Duplicate final M2", " ".join(p["warnings"]))
        self.assertEqual(p["segments"],self.check_preview(body)["segments"])
        for tail in ("M2 X8","M2 S20","G0X1","M30","M2\nM2","M2\nG0Y1","M2\nM4","M2M5"):
            with self.subTest(tail=tail):
                r=self.check_preview(body+tail)
                self.assertIn("program end",r["errors"][0])
                self.assertIsNone(r["handoff"])

    def test_workspace_is_inclusive_for_all_moves(self):
        result = self.check_preview("G0X500Y300\nG0 X0 Y0")
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["bounds"], [0, 0, 500, 300])
        for word in ("X500.001", "Y300.1", "X-1", "Y-0.01"):
            for motion in ("G0", "G1 F100 M4 S100"):
                with self.subTest(motion=motion, word=word):
                    result = self.check_preview(f"{motion} {word}\nM5")
                    self.assertIn("outside", result["errors"][0])

    def test_invalid_feed_power_unterminated_program(self):
        for text, expected in (
            ("G1 X1", "feed"),
            ("G1 X1 F-1", "feed"),
            ("M4 S300\nG1 X1 F0\nM5", "feed"),
            ("G0X1 S-2", "power"),
            ("M4 S1001\nG1 X3 F50\nM5", "power"),
            ("M4 S10\nG1 F500 X2", "no m5"),
        ):
            with self.subTest(text=text):
                result = self.check_preview(text)
                self.assertIn(expected, " ".join(result["errors"]).lower())

    def test_constant_power_and_accessory_effects_are_not_silent(self):
        result = self.check_preview("G21G90\nM8\nM3 S250\nG1 F600 X10\nM5\nM9\nM2")
        self.assertEqual(result["errors"], [])
        self.assertIn("stationary", " ".join(result["warnings"]))
        self.assertIn("accessory", " ".join(result["warnings"]))
        self.assertEqual(result["powered_mm"], 10)

    def test_empty_zero_length_and_travel_only(self):
        for text in ("", "; comment\n", "G0 X0 Y0", "M4 S100\nM5"):
            result = self.check_preview(text)
            self.assertTrue(result["errors"])
            self.assertIsNone(result["bounds"])
            self.assertEqual(result["segments"], [])
        result = self.check_preview("G0 X3 Y4\nG1 S0 F300 X5")
        self.assertEqual(result["errors"], [])
        self.assertIsNone(result["powered_bounds"])
        self.assertIn("No powered", " ".join(result["warnings"]))
        self.assertEqual(result["powered_mm"], 0)

    def test_capped_render_does_not_hide_later_bounds_or_errors(self):
        with patch.object(preview, "MAX_SEGMENTS", 2):
            result = self.check_preview("G90 G21\nG0 X1\nG1 F600 M4 S50 X2\nX3\nX501 S90\nM5")
        self.assertEqual(len(result["segments"]), 2)
        self.assertEqual(result["segment_count"], 4)
        self.assertEqual(result["powered_bounds"], [1, 0, 501, 0])
        self.assertEqual(result["powered_mm"], 500)
        self.assertEqual(result["distance_mm"], 501)
        self.assertEqual(result["peak_power"], 90)
        self.assertIn("outside", result["errors"][0])
        self.assertIn("first 2 of 4", " ".join(result["warnings"]))

    def test_non_text_input_reports_a_diagnostic(self):
        result = self.check_preview(None)
        self.assertIn("must be text", result["errors"][0])
        self.assertEqual(result["segments"], [])

    def test_limits_count_utf8_bytes_lines_and_per_line_length(self):
        with patch.object(preview, "MAX_BYTES", 8):
            with self.assertRaisesRegex(ValueError, "bytes"):
                analyze_preview(";éééé")
        with patch.object(preview, "MAX_LINES", 2):
            with self.assertRaisesRegex(ValueError, "lines"):
                analyze_preview(";a\r\n;b\r;c")
        with self.assertRaisesRegex(ValueError, "Line 1"):
            analyze_preview(";" * 20_000)

    def test_diagnostics_are_bounded(self):
        result = self.check_preview("G1 X501\nG1 X502\n" * 1000)
        self.assertLess(len(result["errors"]), 50)
        self.assertLess(len(result["warnings"]), 10)
        self.assertEqual(result["segment_count"], 2000)

    def test_stock_import_and_axis_review(self):
        result=self.check_preview("G90G21\nG0X5Y15\nM4S50\nG1X15F15000\nX35Y15F600S100\nY20F1000\nM5M2")
        rpt=result["handoff"]
        self.assertEqual((rpt["width"],rpt["height"]),(30,5))
        self.assertTrue(rpt["fits"] and rpt["variable_power"])
        self.assertFalse(rpt["fit_prompt"])
        self.assertEqual((rpt["horizontal"],rpt["explicit_y"]),(2,1))
        self.assertEqual(rpt["near_collinear_feed_changes"],1)
        self.assertEqual(rpt["first_feed_change_line"],5)
        self.assertEqual(rpt["sample"],{"line":5,"length":20,"explicit_y":True,"speed":10})

    def test_preview_only_import_limits_and_incomplete_jobs(self):
        for span,fits,prompt in [(489.5, True, False), (489.9, True, True), (490.1, False, True)]:
            report=analyze_preview(f"G1X{span}M4S100F600\nM5")["handoff"]
            self.assertEqual((report["fits"],report["fit_prompt"]), (fits,prompt))
        for path in ["G1 X5 M4 S40 F1000\nG2", "G91 G1 X3 M4 S40 F1000\nM5", "G0 X1"]:
            self.assertIsNone(analyze_preview(path)["handoff"])

    def test_estimated_group_changes_require_nearly_straight_adjacent_moves(self):
        for path in ["G0X11\nG1X12F80", "G1X5F200", "G1Y10F700", "G1X20Y2F700"]:
            sample=analyze_preview(f"G1X10M4S50F600\n{path}\nM5")
            self.assertEqual(sample["handoff"]["near_collinear_feed_changes"],0)
        sample=analyze_preview("G1X10M4S50F600\nF400\nX20Y0.5\nM5")
        self.assertEqual(sample["handoff"]["near_collinear_feed_changes"],1)


if __name__ == "__main__":
    unittest.main()
