import copy
import unittest
from laserbox.connect.sheet import assess, MARKS
from laserbox.grid_camera import GridCamera


class CameraSheetTests(unittest.TestCase):
    def setUp(self):
        self.camera=GridCamera.from_dict({"type":"second","points":[[
            {"x":100+c*40,"y":100+r*42} for c in range(50)] for r in range(30)]})
        self.params={"width":180,"height":120,"tolerance":.5,"grid_id":self.camera.grid_id,
                     "points":[list(self.camera.grid_to_pixel(13+18*x,7+12*y)) for x,y in MARKS]}

    def test_correct_fit_and_point_containment(self):
        p=copy.deepcopy(self.params)
        p["inspect"]=list(self.camera.grid_to_pixel(22,13))
        result=assess(self.camera,p)
        self.assertTrue(result["within_tolerance"])
        self.assertAlmostEqual(result["relative_mm"][0],90)
        self.assertAlmostEqual(result["relative_mm"][1],60)
        self.assertEqual(result["check_stats"]["count"],3)
        self.assertEqual(result["anchor_stats"]["count"],4)
        p["inspect"]=list(self.camera.grid_to_pixel(40,0))
        self.assertIsNone(assess(self.camera,p)["relative_mm"])

    def test_failed_check_cannot_produce_a_measurement(self):
        p=copy.deepcopy(self.params)
        p["points"][5][1]+=42
        result=assess(self.camera,p)
        self.assertFalse(result["within_tolerance"])
        self.assertNotIn("record",result)
        self.assertIsNone(result["relative_mm"])
        self.assertAlmostEqual(result["residuals"][1],10)

    def test_grid_binding_and_print_validation(self):
        for variant in ({"grid_id":"other"},{"width":100},{"height":float("nan")},{"width":False},
                        {"points":self.params["points"][:-1]},{"tolerance":0}):
            with self.assertRaises(ValueError):
                assess(self.camera,dict(self.params,**variant))
