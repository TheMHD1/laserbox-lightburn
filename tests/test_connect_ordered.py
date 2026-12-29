import copy
import unittest

from laserbox.connect.ordered import project,compare_previews
from laserbox.connect.receiver import PreviewStore
from laserbox.preview import analyze_preview

# Omit the second G1 and the unchanged axes as in real LightBurn output.
SAMPLE = b"G21G90\nG0 X220Y132\nM4\nG1 X280F2819.91S600\nY168\nX220\nY132\nM5\nG0X0Y0\nM2"

class OrderedCheck(unittest.TestCase):
    def test_all_moves_including_rapid_home_are_checked(self):
        p=analyze_preview(SAMPLE.decode())
        rows,stats=project(p,[245,145])
        self.assertEqual(rows,[(0,215,127),(1,275,127),(1,275,163),(1,215,163),(1,215,127),(0,0,0)])
        self.assertEqual(stats['movements'],6)
        self.assertEqual(stats['rapid'],2)
        self.assertEqual(stats['single_axis_moves'],4)
        self.assertEqual(stats['modal_moves'],3)
        self.assertEqual(stats['shift_mm'],[-5,-5])
        self.assertTrue(stats['terminal_origin_rapid'])
        self.assertEqual(p['rates_mm_min'],[None]+[2819.91]*4+[None])
        self.assertEqual(p['laser_modes'],[5,4,4,4,4,5])

    def test_preserve_zero_request_feed_and_intermediate_rapid(self):
        p=analyze_preview("G0X7Y4\nM4G1X9S50F300\nX9.0003S0\nG0Y5\nG1X12S50\nM5M2")
        rows,stats=project(p,[9.5,4.5])
        self.assertEqual(rows,[(0,7,4),(1,9,4),(1,9,4),(0,9,5),(1,12,5)])
        self.assertEqual(stats["collapsed_after_rounding"],1)
        self.assertEqual(stats["blank_feed"],1)
        self.assertEqual(stats["marked"],2)
        self.assertFalse(stats["terminal_origin_rapid"])

    def test_never_clip_overscan_or_assume_origin_marks(self):
        p=analyze_preview("G90G21\nG0X1Y140\nG0X215Y140\nM4 G1 X255 S75 F2500\nM5M2")
        self.assertTrue(p["handoff"]["fits"])
        with self.assertRaisesRegex(ValueError,"move 1"):
            project(p,[120,145])
        with self.assertRaisesRegex(ValueError,"first mark"):
            project(analyze_preview("M4G1X10Y10F333S30\nM5"),[245,145])
        for changed in (dict(relative_moves=True),dict(errors=["partial"]),dict(start_xy=[25,0]),
                        dict(segment_count=10),dict(rates_mm_min=[])):
            with self.assertRaises(ValueError):project({**p,**changed},[245,145])

    def test_real_file_and_network_are_compared_without_losing_modal_requests(self):
        store=PreviewStore()
        first=store.preview(b"; exported\n"+SAMPLE+b"\n;USER END SCRIPT\nM2","G-code file")
        second=store.preview(SAMPLE.lower().replace(b" ",b""),"GRBL preview")
        comp=second["comparison"]
        self.assertTrue(comp["same_movements"])
        self.assertTrue(comp["same_modal_program"])
        self.assertIsNone(comp["first_different_move"])
        for a,b,field in [(b"S600",b"S601","same_power"),(b"M4",b"M3","same_laser_modes"),
                          (b"F2819.91",b"F2000","same_rates"),(b"Y168",b"Y167","same_xy")]:
            comp=store.preview(SAMPLE.replace(a,b),"GRBL preview")["comparison"]
            self.assertFalse(comp[field])
            self.assertFalse(comp["same_movements"])
            self.assertGreaterEqual(comp["first_different_move"],2)
        with self.assertRaises(ValueError):compare_previews(first,analyze_preview("G20"))
        bad=copy.deepcopy(second)
        bad["segments"].pop()
        with self.assertRaises(ValueError):compare_previews(first,bad)
        extra=store.preview(SAMPLE.replace(b"M4",b"M8\nM4"),"GRBL preview")["comparison"]
        self.assertTrue(extra["same_movements"])
        self.assertFalse(extra["same_modal_program"])
