# How the LightBurn driver works

The driver connects LightBurn’s native GRBL interface to the stock Makeblock Laserbox Education controller. It runs locally on Windows, macOS or Linux. LightBurn and the dashboard share one driver and one paired machine.

![LightBurn passes the program to the local Laserbox driver over TCP. The driver converts and transfers it over USB, Ethernet or Wi-Fi.](images/bridge.png)

## From a LightBurn layer to a machine job

1. **Receive.** The Laserbox LIVE profile sends GRBL commands to the driver on the same computer. The driver assembles the complete program. Frame uses a separate completion rule because LightBurn can omit the normal end marker.
2. **Check.** The driver checks the paired machine, supported instructions, 490 × 290 mm bed limits, material thickness and controller state. It blocks known faults and an open lid. Missing readings can produce warnings. The optional attended start requires a fresh closed-lid event.
3. **Convert.** LightBurn coordinates, focus height, scan rows, speed, power and layer air changes become one job in the original controller’s format. A frame requests zero power.
4. **Transfer.** The driver sends the job directly over USB networking, Ethernet or Wi-Fi. The controller stores it locally. By default the operator checks the displayed outline and confirms the waiting job with the physical button.
5. **Follow.** The driver tracks status and controller events, handles Pause and Stop requests and reports completion to LightBurn. It checks for head movement again before transferring another job.

After transfer, the Laserbox can continue without a computer connection. Stop depends on a working link and a responsive controller. Use the manufacturer’s emergency procedure if the job state is uncertain. [Operator guidance](../SAFETY.md)

## Connections and profiles

The live profile always uses GRBL over TCP at `127.0.0.1:20005`. The driver chooses the **printer** connection. It prefers a connected USB network adapter and can remember network addresses for the paired machine. Before accepting a device at a known address it checks the saved identity.

| Local service | Default port | Purpose |
|---|---|---|
| LightBurn live driver | 20005 | Receive GRBL programs and real-time commands. |
| Dashboard | 20004 | Operate and monitor the paired machine from a browser on this computer. |
| Driver API | 20006 | Exchange authenticated requests between the dashboard and the driver. [API reference](LIVE_API.md) |
| Preview device | 20003 | Receive LightBurn programs for local preview only. |
| Optional network page | 20080 | Share selected dashboard functions on a trusted LAN. Disabled by default. [Permissions](USE.md#from-another-computer) |

The simulator uses separate temporary settings and its dashboard opens on port 21004. The launcher manages the driver and dashboard as separate processes. A dashboard restart leaves the driver running.

## Camera and placement

The driver reads the machine’s calibration grid and corrects the image for material height. It can apply a local camera match and lighting balance if a reference is available. LightBurn receives the result as a network camera. The dashboard stores the job outline and available bed photos for later review.

The camera image can freeze during a job. Use the overlay for placement and supervise the physical machine directly. [Set up the camera](CAMERA.md)

## What the machine reports

The controller reports job state, selected temperatures, lid events, cooling faults and exhaust information. The driver combines these sources to show available readings and flag missing or stale data. Position comes from the last commanded move after homing. The controller supplies no independent XY measurement.

The air pump is controlled by layer. The fans and purifier remain under the stock controller. [Air and extraction](FEATURES.md#air-assist-and-exhaust)

## Files

| Platform | Support folder |
|---|---|
| macOS | `~/Library/Application Support/Laserbox LightBurn` |
| Windows | `%LOCALAPPDATA%\Laserbox LightBurn` |
| Linux | `~/.local/share/laserbox-lightburn` |

The `private/` folder holds the machine binding, camera grid, history, photos and keys. Other folders contain logs, Shop data and calibration backups. Keep the entire support folder private. `LASERBOX_HOME` selects a different location for testing.

## Further reading

[Controller protocol](knowledge/protocol.md) · [Job format](knowledge/job-format.md) · [LightBurn integration](knowledge/lightburn.md) · [Camera projection](knowledge/camera.md) · [Development](DEVELOPING.md)
