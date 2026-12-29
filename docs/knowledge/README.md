# Laserbox controller and LightBurn integration

These notes describe the original Makeblock Laserbox Education, MLP / `V_low_ST407`. The workshop machine reported service `40.15.022.01.ht1` and motion firmware `40.15.002.03.113`.

For setup, start with the [driver guide](../../README.md). For the control path and network ports, see [driver architecture](../HOW_IT_WORKS.md).

## Reference

| Topic | Coverage |
|---|---|
| [LightBurn](lightburn.md) | Native GRBL controls, device profile, camera calibration and local REST integration. |
| [Machine protocol](protocol.md) | USB networking, Ethernet, Wi-Fi, status events and job transfer. |
| [Job format](job-format.md) | Coordinates, focus, power, scan rows, layer air assist and controller packaging. |
| [Machine behavior](machine-behaviour.md) | Job states, button, lid, copier mode, air, cooling and sleep. |
| [Motion](motion.md) | Speed limits, acceleration and engraving travel. |
| [Camera](camera.md) | Bed projection, calibration grid and alignment. |
| [Firmware](firmware.md) | Controller components, versions and firmware families. |

## Evidence labels

- **Tested** means observed on the Education machine. [Hardware test results](../TESTED.md) list the conditions and limits.
- **Simulator** means an observation from offline execution. It cannot establish motor movement, beam behavior or physical timing.
- **Read** means an inference from software inspection that needs a hardware check.

The firmware installed on the machine and the downloaded firmware were identified by version. Their binary contents have not been compared byte for byte. The repository distributes the independent driver and documentation. Keep vendor binaries and machine-specific files private.

[Share a correction or measurement](../../CONTRIBUTING.md)
