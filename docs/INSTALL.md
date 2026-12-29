# Install and connect the Laserbox driver

[Windows](WINDOWS.md) · [Mac](#mac) · [Linux](#linux) · [Simulator](#simulator-from-source) · [Update](#update) · [Remove](#remove)

The driver runs on the same computer as LightBurn. It can reach the original Makeblock Laserbox Education by USB, wired Ethernet or Wi-Fi. All three connections use the same **Laserbox LIVE** profile.

## Before you start

1. Read [Safety](../SAFETY.md) and [check the model](OTHER_MODELS.md). The verified hardware is the 40 W CO₂ Education model, MLP / `V_low_ST407`.
2. Install LightBurn and open it once, then save your work and quit. The workshop used LightBurn Pro 2.2.00. Close the original Laserbox application and any other driver controlling this machine.
3. For a live setup, connect the Laserbox by USB or to a trusted, isolated network. Keep the computer in the same room as the machine.
4. For installation from source, install Python 3.11 or newer with `venv`, then [download the source ZIP](https://github.com/TheMHD1/laserbox-lightburn/archive/refs/heads/main.zip) and extract it. The installer needs internet access to fetch Python dependencies.

## Mac

Open **Install on Mac.command** in the extracted folder. The launcher is an unsigned shell script. You can inspect it first or run `bash install.sh` in Terminal from the same folder. Allow local network access if macOS requests it. The USB connection also appears as a network interface.

Follow the pairing prompts below. Keep the driver running when using LightBurn.

## Windows

Choose the [x64 installer or portable ZIP](WINDOWS.md). Both bundle the driver, profiles, dashboard, simulator and Python runtime.

For a developer installation from source, open **Install on Windows.bat** from the extracted folder. Use a single installation for each machine and close the packaged application before running a source build.

## Linux

Use a Linux-compatible LightBurn release. In the extracted project folder, run

```sh
bash install.sh
```

The Laserbox USB device appears as a network adapter. Continue with the pairing prompts.

## Pairing from a source installation

The installer creates a private installation for your user account. Setup reads the machine identity and camera grid, then installs the **Laserbox LIVE** profile or exports it for **Devices → Import** in LightBurn. The last prompt offers to start the driver when you sign in.

If automatic startup is off, start the driver with `laserbox run`. In another terminal, use `laserbox status` and `laserbox doctor` to check the connection. Open the [local dashboard](http://127.0.0.1:20004/) and confirm the correct device. With the laser idle, check that opening and closing the lid produces both status events.

In LightBurn choose **Laserbox LIVE → Absolute Coords**. Confirm the 490 × 290 mm bed, top-left origin and S-value maximum of 1000. Follow the [first job guide](../README.md#first-job).

### Pairing options

With the driver closed and the machine idle, run `laserbox setup` to pair again. Options can be added to the same command.

| Option | Purpose |
|---|---|
| `--ip 192.168.1.50` | Pair using the printer’s private address. Replace the example with the actual address. |
| `--scan` | Look for a Laserbox on your own private LAN. |
| `--replace` | Replace a previously paired machine. |
| `--try-untested-model` | Request frame-only mode for an eligible variant. Read [Other models](OTHER_MODELS.md) first. |
| `--network-page` | Enable the optional [network dashboard](USE.md#from-another-computer). |
| `--yes` | Accept one matching machine without enabling autostart. |

## Use the network instead of USB

Ethernet and Wi-Fi connect the driver to the Laserbox. LightBurn always connects to the local driver. Keep the profile at `127.0.0.1:20005`.

1. Read [Network access](../SAFETY.md#the-machine-has-no-password). Use a trusted, isolated network. The stock machine has no password.
2. Connect the machine and computer to that network. If switching to Wi-Fi, disconnect the Ethernet cable while the machine is idle. Confirm the printer’s current address in the router.
3. On Windows enter that address in **Pair Laserbox**. For a source installation use `laserbox setup --ip` followed by the address. If the machine is already paired over USB, the driver can also learn its network address while USB stays connected.
4. With the machine idle, disconnect USB and verify that live readings still update. Reserve the address in the router if desired.

## Simulator from source

Run these commands from the extracted source folder. The simulator uses a temporary workspace and separate local ports. It requires no printer.

**macOS and Linux**

```sh
python3 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/laserbox demo
```

**Windows PowerShell**

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\laserbox.exe demo
```

Open [the simulator dashboard](http://127.0.0.1:21004/). Choose **Toolpath → Example → Play preview**. Press Ctrl+C in the terminal to close the demo.

## Startup and shutdown

| Command | Effect |
|---|---|
| `laserbox run` | Run in the current terminal. Use Ctrl+C only after the machine is idle. |
| `laserbox autostart on` | Start the driver when you sign in. |
| `laserbox autostart off` | Disable startup at login. |
| `laserbox autostart status` | Check the current setting. |

Keep the computer awake throughout the job. A job stored on the Laserbox can outlive the computer connection.

## Update

For the Windows desktop build, see [Windows update and removal](WINDOWS.md#stop-update-or-remove). For a source installation, wait for the machine to finish and return to rest. Download and extract the new version, then run its installer. For a Git checkout, review the incoming changes and use `laserbox update`. The driver retains the settings.

## Remove

For a source installation, run `laserbox uninstall` while the machine is idle. Remove **Laserbox LIVE** from LightBurn’s Devices window if it remains. The original vendor app can then control the unmodified machine.

## Switching computers or machines

Run only one driver for a given Laserbox. Disable startup and close the old driver before pairing on another computer. To keep a camera match for the same machine, copy `shop/beam.json` between the two [support folders](HOW_IT_WORKS.md#files). For viewing from another device use the [network dashboard](USE.md#from-another-computer).

To pair a different machine, close the driver and run `laserbox setup --replace`. Repeat [camera matching](CAMERA.md) for that unit.
