import unittest
from unittest.mock import patch
from tempfile import TemporaryDirectory
from pathlib import Path

from laserbox.connect.companion import Companion, PROFILE, cut_summary


class LayerTests(unittest.TestCase):
    def test_display_units_and_inherited_settings(self):
        for unit, rate in [("mm/s", 17), ("mm/min", 1020), ("in/s", 17/25.4), ("in/min", 1020/25.4)]:
            row = dict(in_use=True, enabled=True, layer_index=1, mode="cut",
                       params=dict(speed=rate, max_power=60, num_passes=1))
            layers = cut_summary({"cuts":[row,dict(in_use=False)]}, {"units":{"speed":unit}})
            self.assertEqual(len(layers),1)
            self.assertEqual(layers[0]["speed_mm_s"],17)
            self.assertEqual(layers[0]["peak_pct"],60)
            row["params"]["default_speed"] = True
            row["params"]["default_power1"] = True
            layer = cut_summary({"cuts":[row]}, {"units":{"speed":unit}})[0]
            self.assertIsNone(layer["speed_mm_s"])
            self.assertIsNone(layer["peak_pct"])

    def test_never_assume_rate_units(self):
        data = {"cuts":[{"in_use":True,"params":{"speed":5,"max_power":float("nan")}}]}
        result = cut_summary(data, {})
        self.assertIsNone(result[0]["speed_mm_s"])
        self.assertIsNone(result[0]["peak_pct"])

    def test_import_never_replaces_the_project(self):
        with TemporaryDirectory() as tmp:
            app=Companion(Path(tmp))
            with patch.object(app, "status", return_value={"online":True,"selected":False}):
                with self.assertRaises(ValueError):
                    app.add_design(b"<svg/>","svg")
            with patch.object(app, "status", return_value={"online":True,"selected":True,"name":PROFILE}):
                with self.assertRaises(ValueError):
                    app.add_design(b"<svg/>","svg")
            with patch.object(app, "status", return_value={"online":True,"selected":True,"name":PROFILE,"profile_matches":True}), \
                 patch.object(app, "_client") as client:
                app.add_design(b"<svg/>","svg")
                client.return_value.upload_file.assert_called_once_with(b"<svg/>",filename="Laserbox-design.svg",replace=False)
                with self.assertRaises(ValueError):
                    app.add_design(b"G1 X100","gcode")
