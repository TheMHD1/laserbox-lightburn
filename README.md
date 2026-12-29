# Full LightBurn driver for Makeblock Laserbox Education

Cut, engrave and frame jobs on the original **40 W CO₂ Laserbox** using LightBurn’s native GRBL controls. Set power, speed and air assist by layer, position artwork with the built-in camera and monitor the machine from a live dashboard.

**Tested on USB and network.** The original MLP / `V_low_ST407` completed a full job over **Wi-Fi** and also ran over wired Ethernet. [Hardware results](docs/TESTED.md) · [Other models](docs/OTHER_MODELS.md)

[**Download Windows x64**](https://github.com/TheMHD1/laserbox-lightburn/releases/download/v1.0.0-alpha.2/Laserbox-Setup-x64.exe) · [Portable ZIP](https://github.com/TheMHD1/laserbox-lightburn/releases/download/v1.0.0-alpha.2/Laserbox-Portable-x64.zip) · [macOS and Linux](docs/INSTALL.md) · [All features](docs/FEATURES.md) · [Test jobs ZIP](https://github.com/TheMHD1/laserbox-lightburn/releases/download/v1.0.0-alpha.2/Laserbox-Test-Jobs.zip)

Select **Laserbox LIVE** in LightBurn. The driver runs on the same computer and sends complete jobs directly to the stock controller. The original Laserbox app can stay closed. No firmware flash or manual file export is required.

## Native LightBurn controls

| In LightBurn | On the Laserbox |
|---|---|
| **Frame, Start, Pause and Stop** | Check the outline with the beam off, send a job, pause or cancel it. Resume with the machine button. |
| **Cuts / Layers** | Set engraving and cutting speed, power and passes. The **Air** switch controls the built-in pump on each layer. |
| **Camera Control** | Place artwork on a corrected view from the built-in camera. Match the image to the beam at the material height. |
| **Move, Console and Macros** | Home, jog, measure thickness, set focus from material thickness and read machine status. Movement requires temporary permission. |

[Controls and macros](docs/USE.md) · [Air assist and exhaust](docs/FEATURES.md#air-assist-and-exhaust) · [Camera setup](docs/CAMERA.md)

## Live dashboard

Check the job outline on a bed photo, track progress and review cooling, exhaust fans and smoke purifier warnings. Reuse previous jobs, back up calibration files or open the Shop tools for tracing, offcut placement, print and cut, quotes and tube care.

![Dashboard in simulator mode showing a mountain design on the bed, power and air settings, and machine readings.](docs/images/dashboard.png)

*Simulator view.* [Dashboard tour](docs/FEATURES.md#dashboard) · [Physical workshop results](docs/WORKSHOP.md)

## Install

| Platform | Setup |
|---|---|
| **Windows 10 and 11 x64** | [Windows guide](docs/WINDOWS.md). Both downloads include the driver, profiles, dashboard, simulator and Python runtime. |
| **macOS** | [Download the source ZIP](https://github.com/TheMHD1/laserbox-lightburn/archive/refs/heads/main.zip) and open `Install on Mac.command`. [Mac guide](docs/INSTALL.md#mac) |
| **Linux** | [Install from source](docs/INSTALL.md#linux) with Python 3.11+ and a compatible LightBurn version. |

[Windows alpha 2](https://github.com/TheMHD1/laserbox-lightburn/releases/tag/v1.0.0-alpha.2) is unsigned. [Verify checksums](https://github.com/TheMHD1/laserbox-lightburn/releases/download/v1.0.0-alpha.2/SHA256SUMS.txt). Install LightBurn separately. USB uses the operating system’s network adapter driver.

## First job

1. Read [Safety](SAFETY.md), close the vendor app and pair the Laserbox over **USB, Ethernet or Wi-Fi**. Use only a trusted, isolated network.
2. In LightBurn, select **Laserbox LIVE** and **Absolute Coords**. The live bed is 490 × 290 mm with a top-left origin. Keep the profile’s local TCP address for all three connections.
3. Open the [local dashboard](http://127.0.0.1:20004/), confirm the measured material thickness and check the machine status.
4. Review the [test jobs](examples/README.md). The first checks motion and air at zero requested power. The separate second file requests a real mark at 10% and 8 mm/s.

> [!WARNING]
> Stay with the machine. A stored job can keep running after a disconnect. Confirm the expected waiting job before pressing the button. With no waiting job, the stock copier can start an unexpected burn. Follow the manufacturer’s emergency procedure if anything goes wrong.

## Try it without a laser

On Windows choose **Try simulator** in the launcher. For an installed source build run `laserbox demo`. Open the [simulator dashboard](http://127.0.0.1:21004/), then select **Toolpath → Example → Play preview**. The simulator uses temporary data and separate local ports.

[Run the simulator from a source checkout](docs/INSTALL.md#simulator-from-source)

## Which machine

Hardware tests used the **MLP / `V_low_ST407`** with LightBurn Pro 2.2.00. [Check compatibility](docs/OTHER_MODELS.md) before pairing another model.

## Documentation

- [Installation and removal](docs/INSTALL.md) · [Windows](docs/WINDOWS.md) · [Troubleshooting](docs/TROUBLESHOOTING.md)
- [Driver architecture](docs/HOW_IT_WORKS.md) · [Local API](docs/LIVE_API.md) · [Controller and protocol notes](docs/knowledge/README.md)
- [Development and tests](docs/DEVELOPING.md) · [Contributing](CONTRIBUTING.md) · [Release history](CHANGELOG.md)

Independent community driver under the [MIT license](LICENSE). Makeblock, xTool and LightBurn have not endorsed this project. Vendor firmware, LightBurn and private calibration files are separate.
