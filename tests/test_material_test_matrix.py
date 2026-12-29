import unittest

from laserbox.tools.material_test_matrix import MaterialTestError, MaterialTestMatrix


class MaterialTestMatrixTests(unittest.TestCase):
    def test_matrix_is_deterministic_and_laser_off(self):
        matrix = MaterialTestMatrix((100, 200), (100, 300), (1, 2))
        first = matrix.plan()
        second = matrix.plan()
        self.assertEqual(first["gcode_sha256"], second["gcode_sha256"])
        self.assertEqual(first["rows"], 4)
        self.assertEqual(len(first["cells"]), 8)
        self.assertEqual(first["gcode"].splitlines()[0], "M5")

    def test_rejects_power_and_bed_overflow(self):
        with self.assertRaises(MaterialTestError):
            MaterialTestMatrix((100,), (1001,))
        with self.assertRaises(MaterialTestError):
            MaterialTestMatrix((100,), (100,), cell_width=600).plan()

    def test_rejects_nonfinite_values(self):
        with self.assertRaises(MaterialTestError):
            MaterialTestMatrix((float("nan"),), (100,))


if __name__ == "__main__":
    unittest.main()

    def test_each_pass_has_four_edges(self):
        result = MaterialTestMatrix((100,), (200,), (1, 3)).plan()
        self.assertEqual(result["gcode"].count("G1 "), 16)
        self.assertEqual(result["gcode"].count("G0 "), 2)
