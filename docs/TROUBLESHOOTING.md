# Troubleshooting

If the machine might still be working, stay with it and follow the manufacturer’s shutdown procedure. A software acknowledgement cannot independently verify that the beam is off. Read [Safety](../SAFETY.md) before using hardware.

## Check the installation

Run `laserbox version` and `laserbox --help`. From a virtual environment, use the full command path shown in the [simulator installation guide](INSTALL.md#simulator-from-source). Use `laserbox demo` to test a local simulation without a machine. The simulated dashboard uses port 21004. The normal dashboard uses port 20004.

## Check a connected setup

Run `laserbox status` to see the local driver state, then `laserbox doctor` for a diagnostic report. Diagnostics read status and settings. They do not upload a job. If another program is using the controller, wait for all work to finish and close it before changing connections.

| Symptom | What to check |
|---|---|
| Windows does not recognize USB | The Laserbox presents a network adapter. Check [Windows USB setup](WINDOWS.md#connect-the-laserbox). |
| Wi-Fi address does not respond | With the machine idle, unplug Ethernet and confirm the printer’s Wi-Fi address at the router. Keep the LightBurn profile pointed at the local driver. |
| A job waits for the head to return on first connection | Without an observed home cycle the driver waits for about 40 seconds of uninterrupted idle readings. Check the machine before retrying. |
| No machine found | Check power and the USB data cable. For a trusted local network use the address shown by your own router. Run `laserbox find`. |
| Wrong identity or firmware | Check the model and the saved machine. Never work around a refusal by editing identity files. |
| LightBurn cannot connect | Confirm the driver is running on the same computer. Use the **Laserbox LIVE** device from this project. Close duplicate drivers. |
| Camera view wrong or incomplete | Check the grid and material height. Revisit [camera alignment](CAMERA.md) before relying on placement. A camera match belongs to one machine. |
| Job upload finished but nothing moves | An upload may still be waiting for operator confirmation. Read the machine state. Never press the button to see what happens. |
| Lost connection, Stop unconfirmed or conflicting readings | Treat the machine as active until the operator has verified shutdown locally. Do not send another job. |
| A model, port or setup step is unavailable | Read [tested configurations](TESTED.md) and [installation](INSTALL.md). No firmware change is needed. |

## Share a report

Run `laserbox doctor --report report.txt`. Read the resulting file before [opening an issue](https://github.com/TheMHD1/laserbox-lightburn/issues/new/choose). Remove anything personal. Avoid sharing raw logs, full serial numbers, private camera URLs, device files, photos, network details, local paths, PINs and pairing keys. Keep `--json` output local.
