# Use the built-in Laserbox camera in LightBurn

The driver turns the overhead camera into a corrected LightBurn network camera. It uses the Laserbox calibration grid, material height and an optional alignment measured on your machine. Camera correction is stored on the computer.

[LightBurn controls](USE.md) · [Camera results](WORKSHOP.md#why-the-camera-needed-a-second-look) · [How projection works](knowledge/camera.md)

## Before pairing the camera

Pair the Laserbox through the Windows launcher or `laserbox setup`. If the grid is missing, the driver can still handle jobs. Pair again while the machine is idle to retrieve the camera grid.

Generate the calibration templates for the actual reference height.

- **Windows desktop** — Choose **Camera files** in the launcher for 3 mm templates. For a different height use the bundled command, for example `laserbox.cmd lightburn camera --height 5` for 5 mm.
- **Source installation** — Run `laserbox lightburn camera --height 3`, replacing 3 with the measured height. The command prints the destination folder.

## Connect it to LightBurn

1. Set the material thickness and close the lid. Open **Camera** in the [local dashboard](http://127.0.0.1:20004/).
2. Enable **Stock view**, enter the surface height and choose **Copy corrected URL**. The URL includes a private key. Keep it out of screenshots and public posts.
3. In LightBurn, open **Laser Tools → Manage Cameras → Add New → Network Camera**. Paste the URL. Finish adding the camera without running the lens and alignment wizards. The driver already corrects the image.
4. Edit the new camera. Under **Lens Calibration**, select **Import** and choose the file containing `1-down`. Import the same file under **Workspace Alignment**.
5. Choose **Finish**, then **OK**. Press **Update Overlay**.

The picture should be upright with the bed’s top-left corner at the workspace’s top left. The expected scale is about four pixels per millimetre. If inverted, try `2-up`. If LightBurn rejects the calibration, use `3-lens`. Menu names are from LightBurn Pro 2.2.00 on macOS.

## Match the camera to the beam

The **Shop → Camera matching** tool uses a 20-cross pattern. This is a powered calibration job. Review [Safety](../SAFETY.md) first. Use a flat, approved sheet with good contrast that covers the planned pattern. Stay with the machine.

![The camera matching workflow in the dashboard simulator with sheet dimensions, placement and review steps.](images/camera-matching.png)

*Camera matching in simulator mode. The earlier workshop measurement used a separate 30-cross grid.*

1. Enter the measured thickness and sheet dimensions. Choose **Show where it goes** and verify placement.
2. Place the sheet and review the selected material and proposed job. Choose **Send the marks to the laser** only when ready for supervised marking.
3. Confirm the correct waiting job at the machine with the enclosure closed. After completion, leave the sheet and lid undisturbed.
4. Choose **Take the photo and find the marks**. Inspect the detected centres and reported error before selecting **Save this matching**.
5. Refresh the LightBurn overlay. Verify placement on fresh scrap, including near the edges and at your working height.

The workshop correction placed 26 of 29 measurable crosses within 0.28 mm on the calibration sheet. Three remained 0.8–2.4 mm off. Verify a new layout independently before relying on that accuracy.

## Image freshness and lighting

The driver refreshes the camera while the machine is idle. An open lid, waiting job or active job can leave the last frame on screen. Use **Update Overlay** after material changes. If the URL specifies a fixed height, copy a new corrected URL for the new surface height.

Clear, dark and reflective materials can reduce detection accuracy. With the machine idle, use **Live laser → Maintenance → Back up settings and calibration**. A valid white reference makes **Balance lighting** available in **Camera → Stock view**. This corrects image brightness locally and leaves laser power and firmware unchanged.
