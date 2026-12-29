# Laserbox for LightBurn on Windows

**Tested on USB and network.** This bridge is for the original Makeblock Laserbox Education, MLP V_low_ST407. LightBurn runs on the same PC as the bridge. The laser keeps its stock firmware.

## Choose a download

**Laserbox-Setup-x64.exe** installs for your Windows account and adds a Start menu shortcut. **Laserbox-Portable-x64.zip** runs from an extracted folder. Keep the entire folder together. Both include the same bridge, dashboard, shop tools, simulation, LightBurn profiles and test jobs. No separate Python installation or administrator account is required.

Use Windows 10 or 11 x64 with .NET Framework 4.8 and a licensed copy of LightBurn. The program is unsigned. Check that your download came from this project’s GitHub release and compare it against SHA256SUMS.txt. LightBurn and device drivers are separate products.

## Try the simulator

Open **Laserbox for LightBurn** and click **Try simulator**. The window opens a local demo in your browser. Choose **Toolpath → Example → Play preview**. Press **Close simulator** to end it. The simulator uses separate ports and temporary settings.

## Connect your machine

1. Read the safety guide, keep the machine attended and finish any work in progress. Close any other Laserbox driver or vendor app controlling it.
2. Connect the Laserbox by USB or to a trusted, isolated network. USB appears as a network adapter. If Windows does not recognize it, check Device Manager and the manufacturer’s USB driver. You can also use Ethernet.
3. For USB, leave the IP field empty. For a network connection, enter the printer’s private IPv4 address from your router. Choose **Pair Laserbox** and confirm the model. This reads the identity and camera grid. It does not send a job.
4. In LightBurn, choose **Devices → Import**, select **Laserbox-LIVE.lbdev** in the folder that opens, then select **Laserbox LIVE**. Choose **Absolute Coords**. The profile points to the bridge on the PC. Leave its loopback address unchanged.
5. Click **Start bridge**. The dashboard opens at http://127.0.0.1:20004/. Use **Refresh** to check its state or **Open dashboard** to reopen it. Set the measured material thickness before sending work.

The **Laserbox-preview.lbdev** profile is for local previews only. **Device profiles** exports both profiles and the optional material library. The live device uses TCP port 20005. The preview uses 20003.

## Air, focus and camera

The **Air** switch on each LightBurn layer controls the air pump. Use `$AIR=AUTO` to follow layers after a manual override. Air assist and exhaust are separate systems.

Use the dashboard’s thickness field or type `$T=3` in the LightBurn Console for a measured 3 mm sheet. The driver uses thickness for focus. Change it to match your material.

Choose **Camera files** to generate local LightBurn calibration templates for 3 mm. Follow [the camera guide](CAMERA.md) and use the corrected URL from your own dashboard. Keep the camera URL private. Check placement on your machine before relying on the overlay.

## Test jobs

**Test jobs** opens the examples folder. Start with the zero-power motion and air file. The second file requests laser output. Read the [test guide](../examples/README.md) and confirm the job at the machine. Do not press the button when no job is waiting. The stock copier can start an unexpected burn.

## Stop, update or remove

A job can keep running after the PC disconnects. Closing the launcher leaves the live bridge running. **Close idle bridge** is for shutting down an idle driver. It is not an emergency stop.

After the job and head movement have ended, close the idle bridge, exit the launcher, then run the new installer or replace the portable folder. Remove an installed copy through **Settings → Apps → Installed apps**. Local data stays under `%LOCALAPPDATA%\Laserbox LightBurn`. You can reopen it with **App data**.

**Diagnostics** creates a local report. Review the file before sharing. Never publish the app data folder, raw logs, private camera addresses, serial numbers, photos or keys. The bundled `laserbox.cmd` exposes the command line for advanced users.
