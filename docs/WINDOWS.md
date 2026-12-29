# LightBurn driver for Windows

Use LightBurn on the same PC as the driver. The installer and portable version support **Windows 10 and 11 x64** with .NET Framework 4.8. Both run under your Windows account with their own Python runtime.

[Installer](https://github.com/TheMHD1/laserbox-lightburn/releases/download/v1.0.0-alpha.3/Laserbox-Setup-x64.exe) · [Portable ZIP](https://github.com/TheMHD1/laserbox-lightburn/releases/download/v1.0.0-alpha.3/Laserbox-Portable-x64.zip) · [Checksums](https://github.com/TheMHD1/laserbox-lightburn/releases/download/v1.0.0-alpha.3/SHA256SUMS.txt)

## Choose a download

- **Laserbox-Setup-x64.exe** installs for your account and adds a Start menu shortcut.
- **Laserbox-Portable-x64.zip** runs from an extracted folder. Keep the entire folder together and open **Laserbox for LightBurn.exe**.

Both include **the Laserbox driver**, launcher, live and preview LightBurn profiles, dashboard, camera and Shop tools, materials, simulator and test jobs. Install LightBurn separately. The project is an unsigned alpha. Download from the [project release](https://github.com/TheMHD1/laserbox-lightburn/releases/tag/v1.0.0-alpha.3) and compare your file with the published SHA-256 checksum.

## Try the simulator

Open **Laserbox for LightBurn** and choose **Try simulator**. The dashboard opens in the browser. Select **Toolpath → Example → Play preview**. The simulator uses separate ports and temporary settings. Choose **Close simulator** to finish.

## Connect the Laserbox

Read [Safety](../SAFETY.md), finish any work in progress and close other programs controlling the machine. Keep the computer and operator beside the laser.

- **USB** — Connect a USB data cable and leave the launcher’s IP field empty. Windows should show a USB network adapter in Device Manager.
- **Ethernet** — Connect to a trusted, isolated network. Enter the Laserbox’s private IPv4 address from the router.
- **Wi-Fi** — Connect the Laserbox and PC to the same trusted network. Enter the printer’s Wi-Fi address. The laser’s own Wi-Fi has not been tested yet, so prefer a cable. If switching from Ethernet, disconnect the network cable while the machine is idle.

**USB driver details.** The included Laserbox driver handles jobs and status. Windows manages the USB network adapter separately. If Device Manager shows an unknown device, check the data cable and follow [Microsoft’s driver update instructions](https://support.microsoft.com/en-us/windows/update-drivers-through-device-manager-in-windows-ec62f46c-ff14-c91d-eead-d7126dc1f7b6). If it remains unrecognized, contact Makeblock for the correct adapter driver or use a network connection.

## Pair and import the profile

1. Choose **Pair Laserbox** and confirm the original Education model, MLP / `V_low_ST407`. Pairing reads the machine identity and camera grid. It sends no job.
2. In LightBurn, choose **Devices → Import**. Select **Laserbox-LIVE.lbdev** in the folder that opens. **Device profiles** reopens the folder and also exports the preview profile and material library.
3. Select **Laserbox LIVE** and **Absolute Coords**. Keep the 490 × 290 mm bed, top-left origin and local TCP address. The driver handles the physical connection even when the printer is plugged in via USB.
4. Choose **Start bridge** in the launcher. The [dashboard](http://127.0.0.1:20004/) opens in your browser. **Refresh** checks the driver state and **Open dashboard** reopens the page.
5. Leave `$FAST` off: it [shifted a long job](TESTED.md#fast1-shifted-a-job). Confirm the measured material thickness on **Live laser → Material**. Verify the machine state and job outline before confirming work at the laser.

The live LightBurn device uses local TCP port 20005. **Laserbox-preview.lbdev** uses 20003 for local previews.

## Air, focus and camera

- Leave the Console setting at `$AIR=AUTO` for each layer’s **Air** switch to control the pump. The dashboard monitors exhaust fans and purifier warnings separately.
- Enter measured thickness on the dashboard or use a Console command such as `$T=3` for a measured 3 mm sheet. This sets the focus height.
- Choose **Camera files** for 3 mm calibration templates. Follow the [camera guide](CAMERA.md) for other heights and the corrected URL. Keep that address private.

## Test jobs

Choose **Test jobs** for the bundled examples. Start with the zero-power motion and air file. The second file requests actual laser output at 10% and 8 mm/s. Read the [test guide](../examples/README.md) first. Press the machine button only when the expected job is waiting. Pressing it with no queued job can trigger the stock copier.

## Stop, update or remove

Closing the launcher leaves the live driver running. **Close idle bridge** shuts down an idle driver. A job can keep running after a PC disconnects. In an emergency follow the manufacturer’s shutdown procedure at the machine.

After the job and head movement have ended, close the idle bridge and exit the launcher. Run a newer installer or replace the extracted portable folder. To remove an installed copy, use **Settings → Apps → Installed apps**. User data stays under `%LOCALAPPDATA%\Laserbox LightBurn`. The launcher’s **App data** button opens it.

**Diagnostics** creates a local report. Review it before sharing. Keep machine data, serial numbers, photos, camera addresses, logs and keys private. The bundled `laserbox.cmd` provides command-line access.

[Daily controls](USE.md) · [Troubleshooting](TROUBLESHOOTING.md) · [Tested configurations](TESTED.md)
