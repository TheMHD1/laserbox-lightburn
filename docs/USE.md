# Daily use

Stay with the machine while it works. If anything looks wrong, **open the lid**. The rules are in [SAFETY](../SAFETY.md).

## Run a job

1. Switch the Laserbox on. In LightBurn choose the device **Laserbox LIVE** and **Start From: Absolute Coords**. The bed is 490 x 290 mm, with the origin at the top left.
2. Put the material in and [set its thickness](#thickness-and-focus). Do it whenever the material changes.
3. Press **Start** in LightBurn. The job is checked, uploaded, and waits. The laser is still off.
4. Look at the outline on the bed photo, on the dashboard's **Live laser** page. If it is in the wrong place, press **Stop**, correct it and send it again.
5. Close the lid and press the button on the Laserbox.

**Never press the button when no job is waiting.** The machine then copies what it sees on the bed and burns.

**Frame** is also an uploaded job, with the laser off. It needs the button too.

## Pause and stop

- **Pause** in LightBurn or on the dashboard. To go on, close the lid and press the button **once, briefly**. A long press or two quick presses do not work.
- **Stop** in LightBurn or on the dashboard. It takes about two seconds. The head then goes back to its corner, so keep the lid closed.
- **The lid** pauses a running job and cancels a waiting one.
- If you see **NOT CONFIRMED**, nobody knows if the machine obeyed. Open the lid or switch it off.

After the upload, the job is stored in the machine. If LightBurn is closed or the connection breaks, the job goes on.

## Thickness and focus

The driver sets the height of the head from the thickness. A wrong value gives a bad focus, and the head could hit the material.

- Measure with calipers. Type `$T=3` in LightBurn's Console for 3 mm, use a button in LightBurn's **Macros** window, or set it on the Live page.
- After a restart the driver shows the last thickness but waits until you confirm it.
- The range is 0 to 20 mm.
- The machine can measure it by itself, with `$M` or **Measure**. Confirm the result with calipers.

## Air assist

The driver follows the **Air** switch of each LightBurn layer. Use air for cutting: it keeps flames down. For engraving, some materials look better without.

`$AIR=ON` or `$AIR=OFF` overrules the layers for every job until you type `$AIR=AUTO`.

## Power and speed

They come from your LightBurn layers. The material presets on the Live page come from the original app and were not tested. Start on scrap. A power of 10 % left no mark on 3 mm acrylic at 15 mm/s.

## Commands in LightBurn's Console

| Type | What it does |
|---|---|
| `$T=3`, `$T` | sets the thickness to 3 mm, shows it |
| `$LB` | shows state, water, lid, fans, air and cooling |
| `$AIR=AUTO`, `$AIR=ON`, `$AIR=OFF` | air by layer, always on, always off |
| `$FAST=1`, `$FAST=0` | faster travel and row changes, on or off. Compare quality on an approved scrap before applying new settings |
| `$MOVE`, `$MOVE=OFF` | allows moving the head for 10 minutes, ends it |
| `$H` | homes the head. Cannot be stopped from the computer |
| `$M` | measures the thickness |
| `$ARM`, `$ARM=30` | allows a start from the computer for 15 or 30 minutes |
| `$START=CODE` | starts the waiting job with this code |
| `$DISARM` | ends the permission |

`$H`, `$M` and LightBurn's arrow buttons need `$MOVE` first. The laser stays off. **The lid does not stop such a move**, so the bed must be clear and your hands out.

## The dashboard

Open `http://127.0.0.1:20004` on the computer that runs the driver.

- **Live laser:** state, lid, water, fans, faults, Pause, Stop, thickness, bed photo with the outline, job history, moving the head. A red band means that the buttons control the real machine.
- **Camera:** the bed picture, and the address for LightBurn. See [CAMERA](CAMERA.md).
- **Toolpath, Motion, Quality:** look at a G-code file and calculate. They only draw. A grey band says **PREVIEW**.
- **Shop:** see below.

On the Live page you can also send a G-code file saved from LightBurn, or send an old job again. Both are checked and then wait for the button, with the thickness set now.

**Live laser → Maintenance → Back up settings and calibration** saves available settings, the paired grid and calibration files under `backups` in the [support folder](HOW_IT_WORKS.md#files). It reads the idle machine and makes a local manifest. Missing files are listed. There is no automatic restore or firmware write. Keep these files private.

**Setup → Session log** records up to 15 minutes or 2,048 entries from the current dashboard status and event stream. Keep the page open. You can add a marker, finish and download the JSON report. The report includes readings, interruptions and state transitions without job names, camera images or raw controller messages.

**Setup → Device and API** offers downloads of the live and preview LightBurn profiles. The live profile uses the Air switch of each layer when `$AIR=AUTO` is set. The exhaust fans operate independently of the air pump.

## Shop tools

- **Camera matching:** makes the camera agree with the beam. Do this first, the others depend on it.
- **Trace a drawing:** a pen drawing on white paper becomes lines for LightBurn.
- **Offcut shelf:** remembers leftover pieces with a photo and finds one that fits a design.
- **Loose blanks:** puts a design on each blank that lies on the bed.
- **Print and cut:** prints a sheet with marks, finds them on the bed, and places the cut.
- **Quotes:** works out a price from your own rates.
- **Tube care:** water temperature, dew point, and reminders by job hours.

They make drawings for LightBurn or jobs that wait for the button. None of them starts the laser. The tools that use the camera were tried with pictures, not yet with finished pieces, so test on scrap.

## From another computer

The network page shows the dashboard on phones and other computers in your network. It is off until you switch it on:

```
laserbox network-page on
laserbox network-page pin
laserbox network-page off
```

Then open `http://NAME-OF-THE-COMPUTER.local:20080`.

- **Everyone in your network** can look, see the camera and press Stop.
- **With the PIN** you can also send jobs, pause and change the thickness.
- **Starting, moving the head and backups are not possible from there.** Someone at the machine presses the button.

LightBurn itself must run on the computer with the driver.

## Start without the button

Off by default. **The machine does not check the lid for this kind of start.** The driver checks it just before. Use it only while you stand at the machine. The physical confirmation button is the default.

1. Open and close the lid once, so that the driver knows it.
2. On the Live page choose **Allow for a short time**, then **Start this job**. Or type `$ARM` in the Console, send the job, and type `$START=CODE` with the code you see.
3. The job starts after 5 seconds. Stop cancels it.

The permission ends by itself, and with a Stop, a fault, a lost connection or a restart. It never resumes a paused job.

## Messages

| You see | It means | Do this |
|---|---|---|
| Set the material thickness first | not confirmed since the last start | set it, press Start again |
| The head is still returning | the last job has just ended | wait, the job is sent by itself |
| Ready. Press the button | the job is uploaded, the laser is off | check the bed, close the lid, press the button |
| Paused | you paused, or the lid was opened | close the lid, press the button briefly |
| Stopping, or Stop requested | the machine has not answered yet | watch the machine |
| **NOT CONFIRMED** | nobody knows if the machine obeyed | **open the lid or switch it off** |
| Lost contact | the connection failed, the job may still run | go to the machine |
| The Laserbox reports a fault | the machine found a problem | look at it. Most faults end only when it is switched off and on |
| No fan or airflow problem reported | only that | check by hand that air leaves the hose |
| The purifier sped up | the filter or hose may be filling up | check both |
| The Laserbox is asleep | it went to sleep | open and close the lid, press Start again |
| Unknown | exactly that | look at the machine |

For anything else: `laserbox doctor` and [Troubleshooting](TROUBLESHOOTING.md).
