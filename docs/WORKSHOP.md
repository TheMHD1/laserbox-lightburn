# Full LightBurn driver for the original Makeblock Laserbox Education

**A complete job ran over Wi-Fi on the original 40 W CO₂ Laserbox.** USB and wired Ethernet also worked. The driver uses LightBurn’s native GRBL controls, the built-in bed camera and the original Laserbox controller. The machine keeps its stock firmware.

[Source and driver](https://github.com/TheMHD1/laserbox-lightburn) · [Windows downloads](https://github.com/TheMHD1/laserbox-lightburn/releases/tag/v1.0.0-alpha.2) · [Feature guide](https://github.com/TheMHD1/laserbox-lightburn/blob/main/docs/FEATURES.md)

## The workshop setup

| Equipment | Configuration |
|---|---|
| Laser | Makeblock Laserbox Education, 40 W CO₂, MLP / `V_low_ST407` |
| Computer | M2 Mac mini running LightBurn Pro 2.2.00 |
| Material for the cut and engraving tests | 3 mm acrylic |
| Connections | USB, Ethernet and Wi-Fi |

The workshop log covers one machine on 29 December 2026. The operator separately confirmed the full Wi-Fi job. The Windows x64 installer and portable application include the driver, LightBurn profiles, dashboard and simulator. Windows handles the USB network adapter separately.

## From LightBurn to the laser

Select **Laserbox LIVE** in LightBurn and set the layers as usual. LightBurn sends a GRBL program over a local TCP connection. The driver converts the coordinates, power, speed, focus and air settings into a complete Laserbox job and sends it directly to the controller. The original desktop app can stay closed.

The default workflow uses the machine button to confirm the waiting job. The controller retains the complete job, so a computer or network disconnect can leave it running.

The dashboard shows the outline on a bed photo, progress, job history, lid events, cooling and water temperature. The **Air** switch in LightBurn controls the built-in air pump by layer. Separate dashboard readings cover the exhaust fans, purifier speed and low-airflow warnings when the machine reports them.

## Workshop results

| Check | Observation |
|---|---|
| Wi-Fi | A full job finished with the Laserbox connected over Wi-Fi. |
| Wired Ethernet | With USB disconnected, a frame and a separate beam-off job finished. |
| LightBurn workflow | A beam-off Frame and a 60 mm wide cut finished. LightBurn returned to Ready. |
| Dimensions | A nominal 20 mm square measured 20 mm with a ruler. This single check gives no repeatability estimate. |
| Engraving | Filled text ran at 150 and 200 mm/s. The first engraving took 57 seconds against an estimate of 52 seconds. |
| Air assist | In a three-layer test with the beam off, the pump switched on, off and back on at the layer boundaries. The exhaust fans operated independently. |
| Pause and Stop | Marking stopped after Pause during a cut. Stop returned the paused machine to idle in about 2.5 seconds. Stop also halted a moving, beam-off frame. |

## Why the camera needed a second look

The original overlay looked upright, but a grid of 30 crosses exposed a placement error of about 3.5 mm in typical cases and up to 6 mm toward the right side of the bed.

After the computer corrected the image, **26 of 29 measurable crosses fell within 0.28 mm** of their target positions. The remaining three missed by 0.8–2.4 mm. These are overlay errors measured on the calibration sheet. Repeatability on fresh material, especially near the edges and at different heights, still needs separate measurement.

## LightBurn protocol details

LightBurn 2.2.00 sent an empty line about twice a second. Returning an `ok` for each one prevented LightBurn from staying Busy. Frame also arrived without the program-end marker used for cutting jobs, so the driver recognizes the end of a framing sequence separately.

## Operator notes

The stock copier mode started an unexpected burn during development when no uploaded job was waiting. Check the job name and waiting state before pressing the machine button. Stay with the laser, keep the enclosure and interlocks intact and follow the manufacturer’s emergency procedure if anything goes wrong. Neither an idle status nor a lost connection proves that the beam is off.

## Related documentation

- [Driver setup, controls and test results](https://github.com/TheMHD1/laserbox-lightburn)
- [xTool’s LightBurn and Laserbox export workflow](https://support.xtool.com/article/647)
- [Original Makeblock Laserbox discussion on the LightBurn forum](https://forum.lightburnsoftware.com/t/makeblock-laserbox-and-lightburn/27758)
- [Community discussion of Laserbox job translation](https://forum.lightburnsoftware.com/t/can-lightburn-be-used-as-a-gcode-generator/71515)
- [The separate laserbox-linux project](https://github.com/jkramer5103/laserbox-linux)
