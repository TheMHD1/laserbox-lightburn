# Laserbox for LightBurn

Use LightBurn with an original Makeblock Laserbox through a local bridge. The bridge presents a GRBL device to LightBurn, collects the whole program and converts it into a job for the stock Laserbox controller. The original desktop application can stay closed. **No firmware flash is required.**

**Public alpha · 1.0.0a1** — We ran cuts and filled-text engraving with an earlier Mac build on one Laserbox Education. The repackaged driver, installer and command line have only been tested offline. [Read the workshop report](docs/WORKSHOP.md) and [the test limits](docs/TESTED.md).

> [!WARNING]
> This software can operate a real 40 W CO₂ laser. Read [SAFETY.md](SAFETY.md) before connecting hardware. Stay at the machine. A lost connection can leave a job running. We have not verified Stop during an active cut. The stock copier mode can start an unexpected burn when the button is pressed without a queued job.

![LightBurn sends a GRBL program to a local Mac bridge, which prepares a job for operator confirmation at the Laserbox.](docs/images/bridge.png)

## Try it without a laser

Download the [source ZIP](https://github.com/TheMHD1/laserbox-lightburn/archive/refs/heads/main.zip), unpack it and open a terminal in the project folder. Use Python 3.11 or newer. The simulator uses a temporary folder and separate loopback ports.

On macOS or Linux, run

```sh
python3 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/laserbox demo
```

On Windows, run

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\laserbox.exe demo
```

Open [the simulator dashboard](http://127.0.0.1:21004/) on the same computer. Choose **Toolpath → Example → Play preview**. LightBurn pairing is disabled for the demo. End it with Ctrl+C. The demo leaves the real device profile and settings alone.

<details>
<summary>See the simulator dashboard</summary>

![Example toolpath in the local simulator with simulated controller readings](docs/images/simulator.png)

</details>

## Which machine

| Hardware | Evidence |
|---|---|
| Makeblock Laserbox Education, MLP, `V_low_ST407` | Earlier driver tested on one unit with an Apple silicon Mac and LightBurn Pro 2.2.00 |
| Other 40.15 family variants | [Experimental or refused by model](docs/OTHER_MODELS.md). No hardware results here |
| MLM, V1, rotary, LaserBot and newer xTool models | Unsupported |

The hardware tests used USB for cutting and engraving. Ethernet was tested with the beam off. We have no physical results for Windows or Linux. This project does not include LightBurn, vendor firmware or the calibration files from our machine.

## What's in the project

- LightBurn job conversion, Frame, Pause, Stop and layer air assist. The normal workflow uses the confirmation button at the laser.
- Bed camera overlay, placement checks and camera correction. Our [measurements](docs/WORKSHOP.md#why-the-camera-needed-a-second-look) include the three worst residual errors.
- Local dashboard with job history, camera, lid, temperature, cooling and fan information.
- Preview and workshop tools for tracing, offcuts, print and cut, quotes and tube maintenance.
- A simulated Laserbox, offline tests and diagnostics with a separate report for sharing.

## First job

Start with [installation](docs/INSTALL.md) and [daily use](docs/USE.md). An experienced operator should review the setup and validate beam-off behavior, interlocks and emergency shutdown before any powered work. Keep the computer and operator at the machine. Do not rely on the network or a software Stop for emergency shutdown.

## Documentation

- [Setup and removal](docs/INSTALL.md) · [Troubleshooting](docs/TROUBLESHOOTING.md) · [Camera](docs/CAMERA.md)
- [How it works](docs/HOW_IT_WORKS.md) · [Controller and protocol notes](docs/knowledge/README.md) · [Driver interface](docs/LIVE_API.md)
- [Development](docs/DEVELOPING.md) · [Contributing](CONTRIBUTING.md) · [Changes](CHANGELOG.md)

For the maker’s export workflow, see [xTool’s LightBurn and Laserbox guide](https://support.xtool.com/article/647).

## License

Independent community project under the [MIT license](LICENSE). Makeblock, xTool and LightBurn have not approved or endorsed it. Their names and marks belong to their respective owners.
