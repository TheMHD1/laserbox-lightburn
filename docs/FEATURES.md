# LightBurn driver feature guide

The **Laserbox LIVE** profile connects LightBurn’s native GRBL interface to the original Makeblock Laserbox Education. The driver translates jobs and monitors the stock controller over USB, Ethernet or Wi-Fi. The same installation includes the dashboard, camera tools, material library and offline simulator.

[Installation](INSTALL.md) · [Daily controls](USE.md) · [Physical test results](TESTED.md) · [Model compatibility](OTHER_MODELS.md)

## LightBurn controls

| Task | Where to find it | What happens |
|---|---|---|
| Cut and engrave | **Cuts / Layers** | Set speed, power and passes. The driver converts vector moves and scanning rows into the machine’s job format. |
| Transfer a job | **Start** | The driver checks the complete program and uploads it. Local button confirmation is the default. |
| Check placement | **Frame** | The machine receives a beam-off framing job. Confirm it at the machine. |
| Pause and cancel | **Pause** and **Stop** | Pause a running job or cancel a waiting or active job. The driver follows controller status. Resume uses the physical button. |
| Move the head | **Move** panel and Console | Enable motion briefly with `$MOVE`, then use Home or the jog arrows with the bed clear. Position is derived from commands. |
| Set focus | **Macros**, Console or **Live laser → Material** | Enter measured thickness, choose a thickness macro or request measurement. The driver sets focus height. |
| Use air assist | **Air** on each layer | The built-in pump follows layer changes in automatic mode. |
| Place artwork | **Camera Control → Update Overlay** | Use the built-in camera as a corrected LightBurn network camera. [Camera setup](CAMERA.md) |
| Check the machine | **Machine status** macro or `$LB` | Read job state, lid, cooling, air and fan information in the Console. |
| Adjust engraving travel | `$FAST` in the Console | Choose faster travel and row changes. Compare samples for your material. |
| Import prepared artwork | LightBurn’s local REST interface | Transfer supported SVG and DXF artwork, including placement from Shop tools. |

The profile uses **490 × 290 mm**, top-left origin, **Absolute Coords** and an S-value maximum of **1000**. There is no homing move on connection. The Fire button and powered framing stay disabled for the invisible CO₂ beam. Use [the separate test files](../examples/README.md) for supervised checks.

## Air assist and exhaust

**Air assist controls the nozzle pump.** Set `$AIR=AUTO` to follow each layer’s Air switch. A three-layer, zero-power test on the Education machine confirmed the pump switched on, off and back on at the layer boundaries. Whole-job overrides are documented in [Daily controls](USE.md#air-assist).

**Exhaust removes smoke.** The stock controller runs the exhaust fans and purifier separately. The dashboard reports fan faults, purifier faults, speed and low-airflow warnings when those readings are available. A clear status cannot confirm that the hose is actually venting outside. Verify extraction at the machine.

## Dashboard

Open [the local dashboard](http://127.0.0.1:20004/) on the computer running the driver.

| View | Tools |
|---|---|
| **Live laser** | Check material and focus, review the job outline on a bed photo, see progress, pause or stop, load saved G-code, revisit job photos and resend work. |
| **Machine** | Monitor water and controller temperatures, lid events, cooling, exhaust and purifier readings, filter-check settings, job hours, warnings and faults. |
| **Camera** | Inspect the bed, switch to the stock projection, correct for surface height, freeze an image, check the grid and balance lighting when a valid reference is available. |
| **Toolpath** | Preview G-code, separate travel from work moves, play the timeline, try rectangular and rubber-band framing and export eligible linework as SVG. |
| **Motion** | Compare speed curves, acceleration, junction behavior and travel estimates offline. |
| **Quality** | Inspect scan lines, grayscale, exposure, retraced paths, kerf and measurement results. |
| **Setup** | Download live and preview profiles, inspect device settings, record a session, mark events and export a report. |
| **Maintenance** | Save private, read-only copies of available machine settings and calibration files. |

![Toolpath view with a mountain drawing, fitted to the preview canvas in simulator mode.](images/simulator.png)

*Toolpath preview in the simulator. The preview workspace is separate from the 490 × 290 mm live device.*

## Seven Shop tools

| Tool | Use |
|---|---|
| **Camera matching** | Measure and compensate for differences between the camera image and marks on the material. |
| **Loose blanks** | Position artwork on separate blanks detected in the bed image. |
| **Offcut shelf** | Save leftover stock with photos and find a piece that fits a design. |
| **Print and cut** | Use registration marks to align a cut with a printed sheet. |
| **Quotes** | Estimate job costs from your own rates. |
| **Trace a drawing** | Turn a drawing on a light background into vector lines. |
| **Tube care** | Monitor water temperature, dew point and maintenance reminders based on job hours. |

Check camera placement on scrap before using a new material height or a new layout. See [recorded camera results](WORKSHOP.md#why-the-camera-needed-a-second-look).

## Driver and access options

- **Windows x64, macOS and Linux** share the same job converter and dashboard. Windows has an installer and portable build.
- **Offline simulator** uses temporary data and separate ports. It can exercise the interface without machine access.
- **Local API** connects the dashboard to the driver. [API reference](LIVE_API.md)
- **Optional network dashboard** supports viewing from other devices on a trusted network. It starts disabled. [Access and permissions](USE.md#from-another-computer)
- **Diagnostics** include a local report, session log, camera checks, calibration backups and [offline motion and quality tools](DEVELOPING.md#offline-measurements-and-planning).

The driver leaves the stock firmware, boot files and motor tuning unchanged. A stored job can continue if the connection drops. Read [Safety](../SAFETY.md) before operating the laser.
