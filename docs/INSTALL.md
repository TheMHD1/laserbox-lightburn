# Install

**Tested on USB and network.** On Windows use the [Windows x64 installer or portable app](WINDOWS.md). The instructions below also cover installing from source.

## Requirements

- Python 3.11 or newer with the venv module for source installations only
- a Laserbox that works with its button and the original app. Which models: [README](../README.md#which-machine)
- LightBurn 2.2, opened once
- a computer in the same room as the laser, with internet for a source installation
- a USB cable, or a network cable

Read [SAFETY](../SAFETY.md) first.

## Before you start

1. Switch the Laserbox on and connect it. USB is the simplest.
2. Quit LightBurn and the original Laserbox app. Save your work first.
3. For installation from source, download this project with **Code → Download ZIP** and unpack it.

## Mac

1. Open the unpacked folder and double-click `Install on Mac.command`.
2. The launcher is an unsigned shell script. Review it first. You can also run `bash install.sh` in the project folder.
3. If macOS asks whether to allow devices on the local network, choose **Allow**. The Laserbox is one, also on USB.
4. Answer the questions in the window.

## Windows

Use the [x64 installer](https://github.com/TheMHD1/laserbox-lightburn/releases/download/v1.0.0-alpha.2/Laserbox-Setup-x64.exe) or the [portable ZIP](https://github.com/TheMHD1/laserbox-lightburn/releases/download/v1.0.0-alpha.2/Laserbox-Portable-x64.zip). Follow the [Windows guide](WINDOWS.md). Both include the desktop launcher, embedded Python, dashboard and example files.

For a source installation only, open `Install on Windows.bat` from the source checkout and follow the terminal prompts. Use one installation per machine. Do not run the source driver and packaged app together.

## Linux

In Terminal, in the unpacked folder:

```
bash install.sh
```

The USB network should appear by itself. As far as we know, LightBurn no longer makes new versions for Linux, so you may have to use an older one or another way to run it.

## What the source installer does

It looks for Python 3.11 or later. If there is none, it tells you what to do. It then puts the program into a folder of your user account and starts the setup. It needs no administrator rights and changes nothing on the laser.

The setup goes through these steps:

1. It finds the Laserbox and checks the model.
2. It saves which machine is yours, and its camera grid. This only reads from the machine.
3. It adds the device **Laserbox LIVE** to LightBurn, or writes a file and tells you how to import it.
4. It asks if the driver should start when you log in.
5. It prints how to start the driver and run the connection checks.

Run it again at any time:

```
laserbox setup
```

| Option | Use it when |
|---|---|
| `--ip 192.168.1.50` | the Laserbox is on the network and you know its address |
| `--scan` | it is on your network and you do not know its address |
| `--replace` | this computer worked with another Laserbox before |
| `--try-untested-model` | your model is marked "untested". Read [Other models](OTHER_MODELS.md) first |
| `--network-page` | you want the page for phones and other computers |
| `--yes` | you do not want to be asked |

## Check it

```
laserbox status
laserbox doctor
```

Then open the dashboard at `http://127.0.0.1:20004`. Open and close the lid once. The dashboard must show both. Your first job is in the [README](../README.md#first-job).

## Start and stop the program

```
laserbox run
laserbox autostart on
laserbox autostart off
laserbox autostart status
```

`laserbox run` works in the window where you type it. Close it with Ctrl-C, but not during a job. With autostart, the program starts when you log in, so after a restart of the computer someone must log in once.

Do not let the computer sleep while the laser works.

## Update

For the packaged Windows application, use the [Windows update and removal steps](WINDOWS.md#stop-update-or-remove). The commands below apply to a source installation.

Wait for the last job to finish. For an installation made from a ZIP, download the new version, unpack it, then run the installer again. For a Git checkout, use the following command after reviewing the incoming changes.

```
laserbox update
```

Your settings stay.

## Remove

```
laserbox uninstall
```

The laser needs nothing. The original app works as before. Delete the device **Laserbox LIVE** in LightBurn's **Devices** window if it is still there.

## A second computer

Only one computer may run the driver for one Laserbox. On the old one, run `laserbox uninstall`, or `laserbox autostart off` and stop the program. Then install on the new one.

To keep the camera match, copy the file `shop/beam.json` from the old [support folder](HOW_IT_WORKS.md#files) to the same place on the new computer.

For other computers that should only look, use the [network page](USE.md#from-another-computer).

## Another Laserbox

One computer works with one Laserbox at a time. To change:

```
laserbox setup --replace
```

Then match the camera again, see [CAMERA](CAMERA.md). The old match belongs to the old camera.

## Use the network instead of USB

1. Read [the machine has no password](../SAFETY.md#the-machine-has-no-password) first.
2. Connect the Laserbox to the same network as the computer. Leave the USB cable in for ten more minutes. The driver asks the machine for its address and saves it. Without USB, use `laserbox setup --scan` or `--ip`.
3. Unplug USB and look at the dashboard. It should stay connected.
4. Give the Laserbox a fixed address in your router.

Keep the machine on an isolated network you control.
