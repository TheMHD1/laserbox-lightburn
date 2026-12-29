# LightBurn driver for the Makeblock Laserbox

Run the original **40 W CO₂ Laserbox Education** straight from LightBurn. Frame, Start, Pause, Stop, power, speed, air assist and the bed camera all work from LightBurn's own controls. The laser keeps its factory firmware, and the original Laserbox app can stay closed.

[**Download for Windows**](https://github.com/TheMHD1/laserbox-lightburn/releases/download/v1.0.0-alpha.3/Laserbox-Setup-x64.exe) · [Portable ZIP](https://github.com/TheMHD1/laserbox-lightburn/releases/download/v1.0.0-alpha.3/Laserbox-Portable-x64.zip) · [Mac and Linux](docs/INSTALL.md) · [Try it without a laser](#try-it-without-a-laser)

![The dashboard with a simulated Laserbox: job outline on the bed, machine state, water temperature and exhaust.](docs/images/dashboard.png)

*The dashboard, shown with the built-in simulator.*

## Status

**Tested on USB and network** with one Laserbox Education (MLP, `V_low_ST407`) and LightBurn 2.2 on a Mac. A 41-minute engraving and cutting job ran from start to end over the network, with the Mac on Wi-Fi and the laser on its network cable.

> [!IMPORTANT]
> **Leave `$FAST` off.** It is off by default. With `$FAST=1`, the head slipped about 1.4 mm sideways partway through that job. The owner repeated the test with fast off and reports a good result. The slip may come from wear on this one machine, so yours may behave differently. [What happened](docs/TESTED.md#fast1-shifted-a-job)

The Windows app is new. Its installer, launcher and job handling are tested with the simulator, not yet with a real laser. [Everything that was tested, and what was not](docs/TESTED.md)

## What you get

| | |
|---|---|
| **LightBurn controls** | Frame, Start, Pause and Stop. Power, speed, passes and air assist for each layer. |
| **Camera overlay** | Place artwork on a live picture of the bed, matched to where the laser really marks. |
| **Dashboard** | Job outline, progress, lid, water temperature, fans, purifier warnings and job history with bed photos. |
| **Shop tools** | Trace a drawing, print and cut, use offcuts and loose blanks, quote a job, look after the tube. |
| **Simulator** | Try all of it with no laser connected. |

## Install

| Computer | How |
|---|---|
| **Windows 10 or 11** | Run the [installer](https://github.com/TheMHD1/laserbox-lightburn/releases/download/v1.0.0-alpha.3/Laserbox-Setup-x64.exe). Python is included. [Windows guide](docs/WINDOWS.md) |
| **Mac** | [Download the source](https://github.com/TheMHD1/laserbox-lightburn/archive/refs/heads/main.zip), unpack it and open `Install on Mac.command`. [Guide](docs/INSTALL.md#mac) |
| **Linux** | Download the source and run `bash install.sh`. [Guide](docs/INSTALL.md#linux) |

You need LightBurn 2.2 or later. The Windows files are not signed, so Windows may warn you. Compare them with the [checksums](https://github.com/TheMHD1/laserbox-lightburn/releases/download/v1.0.0-alpha.3/SHA256SUMS.txt).

## Your first job

1. Read [Safety](SAFETY.md). Connect the Laserbox by USB or network cable and pair it.
2. In LightBurn, choose the device **Laserbox LIVE** and **Absolute Coords**.
3. Type the material thickness in LightBurn's console, for example `$T=3` for 3 mm. This sets the focus.
4. Put scrap on the bed, close the lid and press **Frame**, then the button on the laser. Frame runs with the laser off.
5. Press **Start**, wait for **Ready**, then press the button on the laser.

[Daily use and all commands](docs/USE.md) · [Test files](examples/README.md)

> [!WARNING]
> **Stay with the laser while it works.** A job keeps running if the computer disconnects. Never press the machine's button when no job is waiting: the original copier mode can start burning. This software does not replace the lid, the power switch or good exhaust.

## Try it without a laser

On Windows, open the app and choose **Try simulator**. On Mac or Linux, run `laserbox demo` after installing. Then open the [simulator dashboard](http://127.0.0.1:21004/) and choose **Toolpath → Example → Play preview**.

## Which machines

| Machine | |
|---|---|
| Laserbox Education, MLP, `V_low_ST407` | **Tested** |
| Others of the same family | Possible, but not tested. [Check yours first](docs/OTHER_MODELS.md) |
| MLM, V1, LaserBot and newer xTool models | Not supported |

`laserbox find` tells you which one you have.

## How it works

LightBurn talks to a small program on your computer as if it were a normal GRBL laser. The program turns the whole job into the Laserbox's own format and sends it over USB or the network. The laser then runs it like a job from the original app. [More](docs/HOW_IT_WORKS.md) · [What we learned about the machine](docs/knowledge/README.md)

## Help

[Troubleshooting](docs/TROUBLESHOOTING.md) · [Camera](docs/CAMERA.md) · [Changes](CHANGELOG.md) · [Developing](docs/DEVELOPING.md) · [Contributing](CONTRIBUTING.md)

Independent project under the [MIT license](LICENSE), not connected with Makeblock, xTool or LightBurn. It contains no Makeblock software.
