# LightBurn on the original Makeblock Laserbox

We ran a 60 mm wide cut and engraved filled text from LightBurn on an original Makeblock Laserbox Education. A Mac handled the translation. The Laserbox kept its factory firmware, and the original desktop app stayed closed.

This is an independent project report from one machine. The observations below come from our workshop log for 29 December 2026.

![LightBurn sends GRBL to the Mac bridge, which prepares a job for the stock Laserbox controller.](docs/images/bridge.png)

## The machine we used

- **Laser** — Makeblock Laserbox Education, 40 W CO₂, MLP hardware identified as `V_low_ST407`
- **Computer** — M2 Mac mini running LightBurn Pro 2.2.00
- **Connection** — USB for the cutting and engraving tests. We also tested the network connection with the beam off.

## How the bridge works

LightBurn talks to a local GRBL device over TCP. Our Mac software collects the program, converts coordinates and layer settings, and packages a complete job in the format the stock Laserbox service accepts. That service passes the work to the machine’s motion controller. The bridge follows the job state and reports back to LightBurn.

For the cutting tests, Start in LightBurn sent the job and the operator confirmed it at the machine. Once the job is on the Laserbox, the machine can keep running even if the computer disconnects. That distinction matters for cancellation and supervision.

The built-in camera follows a separate path. The Mac corrects the bed image and supplies it to LightBurn as an overlay. A local dashboard also shows machine state, lid events, cooling, fan readings, faults and job history.

## What happened in the workshop

- **Dimensions.** We cut a nominal 20 mm square in 3 mm acrylic. The owner measured 20 mm. This was a single check, with no repeatability or tolerance study.
- **LightBurn workflow.** A beam-off Frame and a 60 mm wide cut both finished, and LightBurn returned to Ready.
- **Engraving.** Filled text ran at 150 and 200 mm/s. The first engraving took 57 seconds against an estimate of 52 seconds. We have no photo engraving results yet.
- **Air assist.** During a three-layer test with the beam off, the pump switched on, off and on at the layer boundaries.
- **Pause and Stop.** We saw marking stop after Pause during a cut. A subsequent Stop returned the paused machine to idle in about 2.5 seconds. We also stopped a moving, beam-off frame. We have yet to test Stop during an active cut.
- **Network.** With USB unplugged, we completed a frame and a separate beam-off job over the network. All reported cuts and engravings used a local operator and the machine’s confirmation button.

## Why the camera needed a second look

An upright overlay looked convincing until we compared it with 30 crosses marked across a 3 mm sheet. The original image was typically about 3.5 mm off and reached 6 mm at its worst. Error increased toward the right.

We corrected the image on the Mac and remeasured the calibration pattern in the resulting feed. Of the 29 marks measured, **26 were within 0.28 mm** of their expected positions. The other three were 0.8–2.4 mm off.

This measures how the corrected picture fits that particular pattern. It says little about a fresh piece at a different height. A useful next test would use new marks between the original crosses, check the bed edges and repeat after opening and closing the lid.

## Two details that held up the software

LightBurn 2.2.00 sent an empty line about twice a second. When the bridge skipped the acknowledgement for those lines, LightBurn could stay Busy. Returning an `ok` for each empty line fixed that behavior on our setup.

Frame also arrived without the program-end marker that the bridge expected from a regular job. The bridge needed to recognize the end of a frame separately. A successful file conversion on its own would have missed both issues.

## Limits and open questions

The stock copier mode started an unexpected burn during development when no uploaded job was waiting. A software guard depends on a running, connected driver. We supervise the machine throughout a job and keep the factory interlocks intact. A connection loss or an idle status message cannot independently verify that the beam is off.

We have not verified Stop during active cutting, Home or jogging from LightBurn, photo engraving, a burning job started from the computer or over the network, automatic recovery after a Mac reboot, or a second installation. The results apply to this particular machine and software version. Other Laserbox models may behave differently.

If you still use an original Laserbox, how does your camera registration change with material height? Have you seen different framing behavior across LightBurn versions?

## Related work and documentation

- [xTool’s documented LightBurn and Laserbox workflow](https://support.xtool.com/article/647)
- [Early LightBurn forum discussion about Makeblock Laserbox compatibility](https://forum.lightburnsoftware.com/t/makeblock-laserbox-and-lightburn/27758)
- [Prior community discussion of a Laserbox bridge](https://forum.lightburnsoftware.com/t/can-lightburn-be-used-as-a-gcode-generator/71515)
- [The separate laserbox-linux project](https://github.com/jkramer5103/laserbox-linux)

## Project status

This independent project has no affiliation with Makeblock, xTool or LightBurn. See the [MIT license](LICENSE).
