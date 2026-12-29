import tempfile, unittest
from pathlib import Path
from laserbox.tools.optimize_gcode import optimize
class OptimizeTests(unittest.TestCase):
 def test_collinear_segment_removed(self):
  lines=['G1 X0 Y0 S20 F100\n','G1 X1 Y1 S20 F100\n','G1 X2 Y2 S20 F100\n']
  out,n=optimize(lines,1e-6); self.assertEqual(n,1); self.assertEqual(out,['G1 X0 Y0 S20 F100\n','G1 X2 Y2 S20 F100\n'])
 def test_corner_preserved(self):
  lines=['G1 X0 Y0 S20 F100\n','G1 X1 Y1 S20 F100\n','G1 X2 Y1 S20 F100\n']; out,n=optimize(lines,1e-6); self.assertEqual(n,0); self.assertEqual(out,lines)
 def test_modal_and_comments_preserved(self):
  lines=['M3 S20\n','G1 X0 Y0 S20 F100 ; start\n','G1 X1 Y1 S20 F100\n','G1 X2 Y2 S20 F100\n']; out,n=optimize(lines,1e-6); self.assertEqual(n,0); self.assertEqual(out,lines)
if __name__=='__main__': unittest.main()

class PathRegressionTests(unittest.TestCase):
    def test_corner_after_two_straights_and_reversal(self):
        lines = [f"G1 X{x} Y{y} S20 F100\n" for x,y in [(0,0),(1,0),(2,0),(2,1),(2,2)]]
        self.assertEqual(optimize(lines, 0), ([lines[0], lines[2], lines[4]], 2))
        returning = [lines[0], lines[1], lines[0]]
        self.assertEqual(optimize(returning, 0), (returning, 0))

    def test_relative_and_short_segments_are_preserved(self):
        lines = ["G91", "G1 X0 Y0", "G1 X1 Y1", "G1 X2 Y2"]
        self.assertEqual(optimize(lines, 0), (lines, 0))
        tiny = ["G1 X0 Y0", "G1 X0.001 Y0.0001", "G1 X0.002 Y0"]
        self.assertEqual(optimize(tiny, 1e-6), (tiny, 0))
