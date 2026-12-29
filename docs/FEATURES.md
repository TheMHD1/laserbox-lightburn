# What the bridge includes

**Tested on USB and network.** This list describes software capabilities for the original Makeblock Laserbox Education. Check the [workshop measurements](TESTED.md) for individual observations.

| Feature | Where to find it |
|---|---|
| Frame, job transfer, Pause and Stop | LightBurn with **Laserbox LIVE**. The machine button confirms the job and resumes after a pause. |
| Per-layer speed, power and air pump | LightBurn layer settings. `$AIR=AUTO` follows Air, including switching between layers. Air assist and exhaust are separate. |
| Material thickness and focus | Live page or `$T`. Thickness sets the focus height. |
| Home, jog and thickness measurement | [Movement permissions](USE.md#commands-in-lightburns-console) and dashboard controls. |
| Faster engraving travel and row changes | `$FAST` options. Compare sample quality after any change. |
| Bed camera and corrected overlay | Camera tab, stock view, grid, surface height and the LightBurn network camera. |
| Alignment and illumination | Shop camera matching, saved reference images and optional lighting balance. |
| Dashboard | Machine state, warnings, temperatures, fans, exhaust, lid events, recent jobs, photos, resending, maintenance and settings backup. |
| Job review | Preview, travel, rectangular or outline framing, scan lines, exposure, grayscale proof, speed curves, kerf and measurement tools. These calculations run on the computer. |
| Shop | Trace, offcuts, blanks, print and cut, camera matching, quotes and tube care. |
| Files | Device profiles, material library, camera templates, geometry-only SVG export, LightBurn SVG/DXF handoff and [test jobs](../examples/README.md). |
| Diagnostics | Local report, status timeline, session export, calibration checks and [offline planning tools](DEVELOPING.md#offline-measurements-and-planning). |
| Optional LAN dashboard | Disabled by default. See [network access](USE.md#from-another-computer) for the separate PIN and viewing permissions. |

## Boundaries

The bridge runs on the computer. It leaves the stock firmware, motor control and boot files unchanged. The experimental controller modifications, firmware images, machine-specific data and vendor app research environment are outside this distribution. The motion tools model or score measurements offline. The simulator uses separate ports and temporary storage. The LightBurn Fire button and laser-on framing remain disabled for this CO₂ machine.

Read [Safety](../SAFETY.md) before connecting hardware. A disconnected computer cannot stop a job already stored on the machine.
