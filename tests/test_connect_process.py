"""Stock handoff review. Test only nominal requests and aggregate summaries."""
import json
import unittest

from laserbox.connect.process_review import review_process
from laserbox.connect.receiver import PreviewStore


def parsed(data):
    return PreviewStore().preview(data.encode(),"G-code file")


FIRST = "G21G90\nG0X220Y132\nM4S600\nG1X280F2819.91\nY168\nX220\nY132\nM5\nG0X0Y0\nM2"
EDITOR = dict(profile_matches=True,selected=True,layers=[dict(enabled=True,passes=1,slot=1,
               speed_mm_s=46.9985,peak_pct=60)],name="Private",path="/User/Drawing")


class TransferReviewTests(unittest.TestCase):
    def test_consistent_layer_is_not_identity_or_power_calibration(self):
        p=parsed(FIRST)
        d=review_process(p,[245,145],EDITOR)
        self.assertEqual(d["layer_comparison"]["status"],"consistent")
        self.assertEqual(d["moves"],6)
        self.assertEqual(d["source_center_mm"],[250,150])
        self.assertEqual(d["editor_center_mm"],[245,145])
        self.assertEqual(d["editor_shift_from_default_mm"],[0,0])
        self.assertEqual(d["marked_size_mm"],[60,36])
        self.assertEqual(d["editor_marked_bounds_mm"],[215,127,275,163])
        self.assertEqual(d["ordered_translation"]["shift_mm"],[-5,-5])
        self.assertEqual(d["group_count"],1)
        self.assertEqual(d["groups"][0]["mode"],"dynamic")
        self.assertAlmostEqual(d["marked_s"],192*60/2819.91)
        self.assertAlmostEqual(d["nominal_s"],d["marked_s"]+2*(220**2+132**2)**.5*60/8000)
        self.assertFalse(d["layer_comparison"]["source_identity_matches"])
        data=json.dumps(d,allow_nan=False)
        for value in ("Private","/User","G21","M4","segments","path_data"):
            self.assertNotIn(value,data)

    def test_change_vs_blank_and_reordered_origin(self):
        p=parsed(FIRST.replace("Y168","Y168S200\nY165S0\nM3Y162S400"))
        d=review_process(p,[100,50],EDITOR)
        self.assertEqual(d["group_count"],3)
        self.assertEqual(d["settings_changes"],2)
        self.assertEqual(d["continuous_changes"],1)
        self.assertAlmostEqual(d["zero_request_feed_s"],3*60/2819.91)
        self.assertEqual(d["layer_comparison"]["status"],"ambiguous")
        self.assertEqual(d["editor_shift_from_default_mm"],[-145,-95])
        self.assertEqual(d["groups"][-1]["mode"],"constant")
        self.assertTrue(any("Stationary" in m for m in d["findings"]))

    def test_status_and_fit_are_separate(self):
        p=parsed(FIRST.replace("2819.91","3000"))
        d=review_process(p,[1,2],EDITOR)
        self.assertEqual(d["layer_comparison"]["status"],"different")
        self.assertFalse(d["layer_comparison"]["speed_matches"])
        self.assertTrue(d["layer_comparison"]["peak_matches"])
        self.assertFalse(d["editor_marked_bounds_fit"])
        self.assertIn("unavailable",d["ordered_translation"])
        for app in (None,{},dict(EDITOR,selected=False),dict(EDITOR,profile_matches=False)):
            self.assertEqual(review_process(p,[245,145],app)["layer_comparison"]["status"],"unavailable")
        for row in (dict(enabled=False),dict(enabled=True,sub_layers=True),dict(enabled=True,speed_mm_s=1)):
            self.assertEqual(review_process(p,[245,145],dict(EDITOR,layers=[row]))["layer_comparison"]["status"],"ambiguous")

    def test_many_levels_bounded_and_finite(self):
        p=parsed("G21G90\nG0X1Y1\nM4G1F1200\n"+"\n".join(f"X{i}S{i}" for i in range(2,125))+"\nM5M2")
        d=review_process(p,[245,145])
        self.assertEqual(d["group_count"],123)
        self.assertEqual(len(d["groups"]),32)
        self.assertEqual(d["omitted_groups"],91)

    def test_bad_or_incomplete_program_and_invalid_centre(self):
        p=parsed(FIRST)
        for obj in (None,parsed(FIRST[:-2]),parsed("G91G1X1F30M4S5\nM5M2"),dict(p,laser_modes=[])):
            with self.assertRaises(ValueError):review_process(obj,[245,145])
        for center in (False,[1],[True,1],[float("nan"),1],[245,291],[491,145]):
            with self.assertRaises(ValueError):review_process(p,center)
