# The bed camera

You can see the bed inside LightBurn and place your design on the picture. Two steps: connect the camera to LightBurn, then match it to the beam.

The camera needs the grid that `laserbox setup` reads from your machine. If the machine did not give one, the driver works, but the camera pictures do not.

On Windows, choose **Camera files** in the desktop launcher for 3 mm templates. For other reference heights use `laserbox.cmd lightburn camera --height 5` with your measured value.

## 1. Connect it to LightBurn

LightBurn's own camera wizard does not fit, because our picture is already flat. A ready-made calibration takes its place.

1. Make the calibration files:

   ```
   laserbox lightburn camera
   ```

   It says where it put them.
2. Set the material thickness, close the lid, and open the dashboard at `http://127.0.0.1:20004`.
3. Choose **Camera**, switch **Stock view** on, enter the material thickness and choose **Copy corrected URL**. This address contains a private key. Do not share it.
4. In LightBurn choose **Laser Tools → Manage Cameras → Add New → Network Camera** and paste the address. Skip the lens and the alignment, and finish.
5. Edit the new camera. Under **Lens Calibration** press **Import** and choose the file with `1-down` in its name. Do the same under **Workspace Alignment**, with the same file.
6. Click **Finish**, then **OK**. **Cancel** throws the import away.
7. Press **Update Overlay**.

The picture must be upright, with the top left of the bed at the top left, at about 4 pixels per mm. If it is upside down, import `2-up` instead. If LightBurn refuses the file, use `3-lens`.

This was tested with LightBurn 2.2.00 on a Mac. In other versions the names of the menus can differ.

## 2. Match it to the beam

Without this, marks landed typically 3.5 mm and up to 6 mm away from the picture on our machine. After it, most were within 0.3 mm.

You need a flat, light coloured sheet that covers most of the bed. White 3 mm acrylic worked best. This burns 20 small crosses. Stay with the machine.

1. In the dashboard open **Shop → Camera matching**.
2. Enter the measured thickness and the size of the sheet. **Show where it goes** tells you where to put it.
3. Lay the sheet down and choose **Send the marks to the laser**. Close the lid and press the button on the Laserbox.
4. When it has finished, **do not touch the sheet or the lid**. Choose **Take the photo and find the marks**.
5. Look at the result. The error to expect should be 0.3 mm or less, and the photo should show green rings on most crosses. Then choose **Save this matching**.
6. In LightBurn press **Update Overlay**. Draw a small square over a free spot of scrap, cut it, and compare.

The correction is stored on your computer. The machine's own calibration does not change.

Do it again when the camera, lid or bed was moved, for another Laserbox, and for material of a very different thickness.

## What to expect

- **Most of the bed:** about 0.3 mm. **Near the edges:** on our machine up to 2.4 mm in three places.
- **Other thicknesses:** not measured. Only 3 mm sheets were.
- **A wrong thickness** moves the picture by up to 1.4 mm for each mm. A bent sheet does the same.
- Good enough to place a design on a sheet with a few mm of room. Not good enough to hit an existing edge exactly.
- **Always check with Frame** when it matters.

## Good to know

- The picture is updated only while the machine is idle. While a job waits, runs or is paused, it stands still.
- With the lid open there may be no new picture.
- The address holds the thickness you entered. For material of another thickness, copy a new address, or the picture is slightly off.
- Clear, black and shiny material is hard to see.

How the picture is made: [knowledge/camera.md](knowledge/camera.md).

## Optional lighting balance

**Back up settings and calibration** on the local dashboard with the machine idle. If the paired camera supplies a valid white reference, **Balance lighting** becomes available under **Camera → Stock view**. This affects the image and its corrected URL. It does not change laser power or machine firmware. Recheck alignment when switching material or height.
