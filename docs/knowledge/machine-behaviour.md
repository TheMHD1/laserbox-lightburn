# How the machine behaves

The meaning of **Tested**, **Simulator** and **Read** is in the [overview](README.md).

## Copier mode: the button can burn without a job

If you press the button while no job is waiting, the machine photographs the bed, turns the dark lines it sees into a job of its own and starts burning about 6 seconds later. **Tested, by accident:** it burned for 13 seconds until Stop.

There is a setting for this. Our machine accepted and stored it, and still made a copy job. **Tested.**

The driver watches for the copier states and sends Stop. In one test with a simulated press it cancelled the copy in about a second, before anything burned. **Tested.** This works only while the driver runs and reaches the machine. Otherwise only you can stop it, with the lid or the power switch.

## States that mislead

- **`P_FINISH` also means idle.** It stays until the lid is opened or the next job arrives. **Tested.**
- **`P_FINISH` does not mean success.** The machine sends it after a normal end, a stop, an error during preparation and a thickness measurement. **Simulator.** After a stop, the event `Wx06` comes first. **Read.**
- **Progress stops near 98 %** and falls to 0 at the end. Neither proves anything. **Read.**
- **`P_WORKING` can appear before the button is pressed**, while the job is being prepared. **Read.**
- **Idle is not standstill.** The head may still be on its way home. After a frame it was home about 9 seconds later. **Tested.**
- **Lines sent while the head homes are lost** without an error. **Simulator.** The driver waits for the head before it sends the next job.
- **A stop sent right after an upload can be forgotten.** **Simulator.** The driver repeats Stop until the machine is idle twice in a row.

## Button and light

| Press | Effect |
|---|---|
| Short, a job is waiting, lid closed | starts it. **Tested** |
| Short, paused, lid closed | goes on. **Tested** |
| Short, lid open | nothing. **Simulator** |
| Held 2 to 5 seconds, paused | nothing at all, which looks like a broken button. **Simulator** |
| Pressed twice, paused | goes on, then pauses again. **Simulator** |
| Short, no job waiting | **copier mode**. **Tested** |

**Blue does not mean finished.** It means that a program is connected. Without one, the same states are white. Green is a normal end, red is a fault, green and breathing is sleep. **Read**, and it fits what we saw.

## Lid

- Opening the lid sends an event, and so does closing it. No request tells the present state, so it is unknown until the lid has moved once. **Tested.**
- If a job waits for the button, opening the lid cancels it. **Read.**
- During a job, the motion board turns the laser output off and the machine pauses. **Read.** We did not test this in the middle of a burning cut.
- Closing the lid does not resume. The button does. **Read.**
- A single head move or homing that a computer asked for is **not** stopped by the lid. The laser is off in that case. **Simulator.**
- We could not find out if a separate circuit cuts the laser supply when the lid opens. Do not count on one.

## Stop

Pause took effect within 0.4 seconds, also during a cut, and no more marks came. Stop reached idle in about 2 to 2.5 seconds, from pause and while the head moved with the laser off. **Tested.** Stop during a burning cut was not.

After a stop the head goes back to its corner and homes. Keep the lid closed and your hands out.

## Air and fans

- `M19 S1` switches the fans and air on, `M19 S0` switches all of it off. `M15` is the air pump alone. **Simulator**, and `M15` is **Tested**.
- The machine switches air on at the start of each job and off at the end. **Read.**
- It counts ten low current readings of the air pump, about 10 seconds, before it reports a fault. Readings with the pump off do not count. **Simulator.** With the pump off for a whole job, no fault came. **Tested.**

## Exhaust and purifier

**There is no airflow sensor.** Nothing can tell you that smoke leaves the room.

- Each exhaust fan has one yes or no signal. A fan that spins behind a blocked hose probably looks healthy. **Read.**
- The purifier reports its motor speed and power. It starts at 5000 rpm. If the motor needs little power, too little air is passing, and the board raises the speed step by step up to 5800 rpm. Only at the top speed, after more low readings, does it raise an alarm. **Simulator.** So **rising speed is the early sign** of a filling filter or a blocked hose.
- The alarm needs about a minute of running. A short job ends before it can come. **Simulator.**
- A purifier that draws no power stops the job after about 20 seconds, if the purifier check is on. **Read.**
- The purifier runs on after a job, 5 to 120 seconds, 20 by default. **Read.**

## Water

- Below 4 °C or above 45 °C the machine reports a fault. **Simulator.** The manual gives 5 to 25 °C as the working temperature of the laser.
- While it checks an extreme reading, it reports exactly 25.0 °C for a few seconds. **Simulator.** Do not trust a sudden 25.0.
- The pump signal and the level or flow signal are in the log. We do not know what they are wired to, so "signal good" is not proof that water flows.

## Sleep and faults

- The machine falls asleep after a while. Opening the lid wakes it. **Read.** An upload to a sleeping machine is refused by the driver.
- Most faults end only when the machine is switched off and on. **Read.**
