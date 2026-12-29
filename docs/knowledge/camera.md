# The bed camera

The meaning of **Tested**, **Simulator** and **Read** is in the [overview](README.md).

## The picture

`GET http://201.234.3.1:8329/snap?stream=0` returns a JPEG of 2592 x 1944 pixels. **Tested.** It shows the bed from above through a wide lens, so straight edges look bent. A few zero bytes can follow the end of the JPEG. **Tested.**

The driver takes no picture during a job. We do not know if the extra load could disturb it.

## The grid

Each machine stores its own camera grid, made in the factory or by the original app's calibration. It holds the pixel position of 50 x 30 points, 10 mm apart, over the 490 x 290 mm bed. **Tested** on ours.

- **The grid belongs to one machine.** With a foreign grid the picture is wrong.
- The grid that ships inside the firmware package has a different type. Do not use it. **Read.**
- `laserbox setup` reads the grid once and keeps it in the private folder. The driver works without it. The camera features do not.
- Treat it as private. It identifies your machine.

## From grid to flat picture

Each cell of the grid becomes a square of 40 x 40 pixels. The result is 1960 x 1160 pixels, 4 pixels per mm, with the origin at the top left after a turn by 180 degrees. Our view shows the same picture as the original app. **Tested** by comparison.

**Height matters.** A thicker sheet is closer to the camera and moves outward in the picture. The original app corrects this with a simple model of the camera height, measured from the 3 mm at which the grid was made. We use the same relation. A wrong thickness moves the picture by up to about 1.4 mm for each mm of height near the bed's edge.

The camera is also weaker at the sides: about 6 pixels per mm in the middle and 2 to 3 near the left and right edges.

## Matching the picture to the beam

A correct flat picture is still not in the right place. On our machine it was 3.5 mm off typically and 6 mm at worst, growing to one side. **Tested.**

The cure is to burn marks and look for them:

1. Burn a set of small crosses over the bed.
2. Take a photo without moving the sheet.
3. Find the centre of each cross. Measure its distance from the place where it was asked for.
4. Fit the simplest smooth correction that predicts left-out marks best.
5. Bend each picture with it before LightBurn gets it.

After that, 26 of 29 marks were within 0.28 mm. Three near the edges were 0.8 to 2.4 mm off. **Tested** with 30 crosses on 3 mm acrylic. Other thicknesses were not measured.

The correction is a file on the computer. The machine's own grid is not changed. How to do it is in [CAMERA.md](../CAMERA.md).

## Measuring the thickness

The camera port can also measure the material: the head moves, a red pointer shines and the camera looks at it. **Read.** The answer is a thickness estimated from a picture, not a gap. It needs a closed lid, takes several seconds at up to three places, and homes at the end. **We never ran it**, so measure with calipers.
