# Changes

## 1.0.0a3 · Windows app

- **Windows app** with an installer and a portable ZIP. Python is included.
- Two test jobs: motion and air with no laser power, and a small mark at 10 %.
- Tested on USB and network, including a 41-minute job over the network.
- `$FAST=1` shifted that job sideways, possibly because of wear on our machine. The owner reports a good result with it off, which is the default. The Console now warns about it.
- Stop is handled correctly when it arrives while a start from the computer is still being confirmed.
- Smaller than alpha 2: planning and reporting tools that were not needed to run the laser are gone.

## 1.0.0a1 · Public alpha

- Driver for LightBurn: Start, Frame, Pause, Stop, power, speed and air for each layer.
- Dashboard with state, warnings, bed photos, job history and Shop tools.
- Camera overlay for LightBurn, with matching to the beam.
- Optional network page with a PIN. Off by default.
- One command, `laserbox`, for setup, checks, updates and removal on Mac, Windows and Linux.
- `laserbox demo` with a simulated machine.
- Untested models of the same family can be tried step by step, first with the laser off.

See [What was tested](docs/TESTED.md).
