import math
import unittest

from laserbox.motion_lab.straight import staircase, compare_straight


class StockReferenceTests(unittest.TestCase):
    def test_matches_319_irq_fixture(self):
        expected = [(0,1,0,7381),(2,2,0,4920),(6,3,0,4217),(12,4,0,3690),(20,5,0,3280),
                    (30,6,0,2952),(44,7,0,2683),(60,8,0,2459),(78,9,0,2270),(98,10,0,2108),
                    (120,10,1,2108),(121,9,1,2270),(150,8,1,2459),(178,7,1,2683),
                    (204,6,1,2952),(228,5,1,3280),(248,4,1,3690),(268,3,1,4217),
                    (284,2,1,4920),(298,1,1,5905),(310,0,1,7381)]
        self.assertEqual([(e,i,int(b),p-1) for e,i,b,p in staircase(160,2.25,.8,4,68,64)],expected)

    def test_short_long_and_jerk_limits(self):
        for distance in (1,10,50,140,500):
            r = compare_straight(distance,4,100,600,6000)
            self.assertAlmostEqual(r["smooth"]["exit"],4)
            self.assertAlmostEqual(r["smooth"]["distance"],distance)
            self.assertLessEqual(r["smooth"]["peak"],100)
            for name in ("stock","smooth"):
                samples=r[name]["samples"]
                self.assertTrue(all(t2>=t1 for (t1,_),(t2,_) in zip(samples,samples[1:])))
                self.assertAlmostEqual(samples[-1][0],r[name]["seconds"])
        r=compare_straight(50,4,100,600,6000)
        self.assertEqual(r["steps"],4444)
        self.assertAlmostEqual(r["smooth"]["seconds"],.7496)
        self.assertAlmostEqual(r["stock"]["seconds"],.6459619047619047)
        self.assertLess(compare_straight(50,4,100,600,40000)["smooth"]["seconds"],.7496)

    def test_invalid(self):
        for bad in (math.nan,math.inf,0,-1,False,900):
            with self.assertRaises(ValueError):
                compare_straight(bad, 10,100,500,10000)
