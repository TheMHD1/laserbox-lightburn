# Laserbox test jobs

These files target **Laserbox LIVE**, the original Makeblock Laserbox Education bridge with a 490 × 290 mm bed and S-value maximum 1000. The coordinates are absolute, in millimetres, measured from the top left. The two G-code files go through the bridge’s normal job checks.

**The second job requests real laser output.** Only use it with an attended, enclosed machine and verified interlocks, cooling, exhaust, air assist and emergency shutdown. Follow the manufacturer’s instructions. Use approved, identified laser material that covers the entire path. Keep the enclosure closed during operation. A software stop or lost network connection cannot guarantee beam shutdown.

## 1. Check motion and the pump

**01-Motion-and-Air-ZERO-POWER.gcode** requests zero power for every stroke. Expect three groups of moves close to the bed centre. The head traces the left group with air on, the centre group with air off, and the right group with air back on. The full work area is X233–257 and Y141–149 mm. The exhaust remains separate. Verify physical pump operation before proceeding.

## 2. Check a powered mark

**02-POWERED-10pct-8mms.gcode** requests a single pass at 10% power and 8 mm/s with air on. It draws an 8 × 8 mm square centred at X245 Y145, followed by three 4 mm horizontal lines inside it. Travel and the final shutdown commands request zero power. The speed applies to working strokes. Laser-off travel and focusing follow the controller’s normal motion settings.

A 10% request may leave little or no visible mark on a CO₂ tube. A blank sheet cannot establish that the beam was off. Do not infer a measured optical power from the percentage.

## How to use the files

1. Review the geometry in the simulator or dashboard **Toolpath** tab. For the real machine, select **Laserbox LIVE**. Confirm the profile, bed orientation, material placement and measured thickness.
2. Confirm `$AIR=AUTO` in LightBurn’s Console so the first job can switch the pump. Verify that Start from the computer is disarmed with `$DISARM`. Use the normal physical confirmation button.
3. Choose one saved file through LightBurn **Run GCode** or the dashboard’s **Send a G-code file** control. The job must be checked and waiting for confirmation. Verify its outline and name before pressing the machine button. Never press that button when no job is waiting.
4. Finish and inspect the first test before choosing the second. Remain at the machine. If anything is unexpected, use the manufacturer’s emergency shutdown procedure.

**03-Layout-only.svg** is editable geometry for LightBurn. It contains no power or speed settings. It inherits whatever settings you assign in LightBurn.

No file in this folder runs itself. Jog, homing, sensor checks, camera alignment and emergency stops require separate observations. Do not treat a successful pattern as an interlock or electrical safety test.
