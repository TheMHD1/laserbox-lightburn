# LightBurn controls and daily operation

[Setup](INSTALL.md) · [Camera](CAMERA.md) · [Driver features](FEATURES.md) · [Troubleshooting](TROUBLESHOOTING.md)

Use **Laserbox LIVE** in LightBurn for the physical machine. **Laserbox-preview** and the dashboard’s Toolpath tab provide local previews. Read [Safety](../SAFETY.md) and stay with the machine throughout a job.

## Run a job

1. Choose **Laserbox LIVE** and set **Start From** to **Absolute Coords**. The live bed is 490 × 290 mm with the origin at the top left.
2. Secure the material, confirm its [measured thickness](#thickness-and-focus) and check the layer speeds, power, passes and **Air** settings. Verify cooling and extraction at the machine.
3. Choose **Frame** for a beam-off outline or **Start** to send the job. The driver validates and transfers the complete program. The default workflow waits for confirmation.
4. Review the job name, outline and bed photo under **Live laser** in the [dashboard](http://127.0.0.1:20004/). If placement is wrong, cancel the waiting job with **Stop**, wait for confirmation and correct the design.
5. Confirm that the expected job is waiting. With the lid closed and the bed clear, use the machine button once.

> [!WARNING]
> Pressing the machine button with no job waiting can trigger the built-in copier and start a burn. A stored job can continue if the computer disconnects.

## Pause and stop

| Action | How it works |
|---|---|
| **Pause** | Use LightBurn or the dashboard. Check the machine locally and wait for the paused state. |
| **Resume** | Check the work area, close the lid and press the machine button once, briefly. |
| **Stop** | Use LightBurn or the dashboard. The driver requests cancellation and monitors the controller. Keep clear while the head returns. |
| **Stop unconfirmed or connection lost** | Treat the machine as active. Follow the manufacturer’s emergency procedure at the laser. |

In the [recorded tests](TESTED.md), Stop took approximately 2–2.5 seconds while paused or moving with the beam off. Software Stop depends on the connection and controller response. A reported idle state cannot independently establish beam shutdown.

## Thickness and focus

The driver sets focus from the material thickness. An incorrect value can cause a collision. Measure the sheet and confirm the thickness after every driver restart and material change.

- Use **Live laser → Material**, a thickness macro or the Console. For a measured 3 mm sheet, enter `$T=3`.
- The accepted range is 0–20 mm. Use **Measure** or `$M` only after enabling movement. Check the reading against calipers.
- Refresh the [camera overlay](CAMERA.md) at the new height before using it for placement.

## Air assist

The **Air** switch on each LightBurn layer controls the built-in nozzle pump. Automatic mode follows layer changes. Air assist helps protect the lens and suppress flames during cutting. Use it for cuts.

| Console command | Effect |
|---|---|
| `$AIR` | Display the current mode. |
| `$AIR=AUTO` | Use each layer’s **Air** switch. This is the default. |
| `$AIR=ON` | Force the pump on for subsequent jobs. |
| `$AIR=OFF` | Force the pump off for subsequent jobs. Review material and fire risk before using this override. |

Changes apply to the next job. Return to `$AIR=AUTO` to restore layer control. **Exhaust remains separate.** Check the dashboard for fan faults, purifier speed and low-airflow warnings, then verify extraction at the machine.

## Power and speed

Set speed, power and passes in LightBurn. The live profile uses an S-value maximum of 1000. The material library contains starting points that require testing on approved scrap. A percentage is a controller request, not a measurement of emitted optical power.

## Commands in LightBurn’s Console

| Command | Function |
|---|---|
| `$LB` | Show machine state, water, lid, exhaust, cooling, air mode, material thickness and available position information. |
| `$T`, `$T=3` | Read thickness or set a measured 3 mm thickness. |
| `$AIR`, `$AIR=AUTO` | Read air mode or restore per-layer control. |
| `$FAST`, `$FAST=1`, `$FAST=0` | Check, enable or disable faster travel and row changes. Compare the result on scrap. |
| `$MOVE`, `$MOVE=OFF` | Enable head movement for ten minutes or end permission. |
| `$H` | Home the head. Homing cannot be stopped from the computer. |
| `$M` | Measure material thickness. |
| `$DISARM` | End temporary computer-start permission. |

**Home, Measure and jog** require movement permission. Keep the bed clear, hands outside and enclosure closed. Lid opening may not stop motor travel. The driver reports the last commanded location after homing. The controller provides no measured position feedback.

## The dashboard

The [local dashboard](http://127.0.0.1:20004/) has separate views for live control, the camera, toolpath previews, motion, quality, Shop and setup. [Full dashboard tour](FEATURES.md#dashboard)

- **Live laser** shows status, progress, the job outline, bed photos and recent jobs. A saved LightBurn G-code file or a previous job can be submitted with the current thickness. The normal checks and confirmation still apply.
- **Maintenance → Back up settings and calibration** saves available settings, the paired grid and calibration files with a manifest under `backups` in the [support folder](HOW_IT_WORKS.md#files). Missing files are listed. Keep these read-only backups private.
- **Setup → Session log** records up to 15 minutes or 2,048 entries. Keep the page open to add markers and download a JSON report. Reports exclude job names, camera images and raw controller messages.
- **Setup → Device and API** exports the live and preview profiles.

## Shop tools

Open **Shop** for camera matching, loose blanks, offcuts, print and cut, quotes, tracing and tube care. [See all seven tools](FEATURES.md#seven-shop-tools). Verify new camera-based layouts on scrap before using finished pieces.

## From another computer

The optional network dashboard starts disabled. Use it only on a [trusted, isolated network](../SAFETY.md#the-machine-has-no-password). LightBurn itself stays on the driver computer.

| Command on the driver computer | Purpose |
|---|---|
| `laserbox network-page on` | Enable the page on port 20080. |
| `laserbox network-page pin` | Show the PIN locally. |
| `laserbox network-page status` | Check whether sharing is enabled. |
| `laserbox network-page off` | Disable sharing. |

Open the driver computer’s local network address on port 20080. Anyone who can reach the page can view the dashboard and camera and request Stop. The PIN also allows job submission, Pause and thickness changes. Starting, moving the head and creating backups require the local computer. The dashboard PIN does not protect the Laserbox itself.

## Start without the button

The optional attended computer start is off by default. The machine does not enforce its normal lid check for this request. The driver checks recent lid events and requires an operator at the machine. Only beam-off starts were tested. Keep physical confirmation as the normal workflow.

The local **Start from this computer** panel provides temporary permission, a job-specific confirmation and a five-second countdown. The corresponding local Console controls are `$ARM` for a 15-minute permission, `$START=CODE` for the specific waiting job and `$DISARM` to withdraw permission. Stop cancels the countdown. Permission expires and also ends on Stop, a fault, a lost connection or restart. It cannot resume a paused job. See [operator precautions](../SAFETY.md#starting-from-the-computer).

## Messages

| Message | Next step |
|---|---|
| Set the material thickness first | Confirm the measured thickness for this session. |
| The head is still returning | Wait for the driver to confirm rest. After connecting, this can take about 40 seconds if a home cycle was not observed. |
| Ready. Press the button | Verify the waiting job and placement before confirming at the machine. |
| Stopping | Monitor locally until the controller responds and the head has stopped. |
| **NOT CONFIRMED** or lost contact | Treat the machine as active and follow the emergency procedure at the laser. |
| No fan or airflow problem reported | Verify actual extraction at the hose. |
| The purifier sped up | Inspect the filter and hose when safe to do so. |
| Unknown or stale readings | Check the machine and connection locally before proceeding. |

Use **Diagnostics** on Windows or `laserbox doctor` for a local report. [Troubleshooting](TROUBLESHOOTING.md)
