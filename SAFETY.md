# Safety

A 40 W CO2 laser can blind you, start a fire in seconds and make poisonous smoke. This software does not change that. **You are responsible for what your machine does.** Follow the manual of your Laserbox and the laws where you live.

## Always

1. **Stay with the machine while it works.** Do not leave the room, not even for a minute.
2. **Keep the lid closed.** The beam is invisible. Never bypass the lid switch, and never look into the beam or its red pointers.
3. **Keep a fire extinguisher for electrical fires next to it**, best CO2. Never use water. Remove scraps from the bed and clean the tray often.
4. **Run the exhaust or purifier, and check by hand that air leaves the hose.** The machine has no airflow sensor. Neither it nor this software knows if smoke leaves the room.
5. **Know your material.** See [below](#materials).

## If something looks wrong

Use the manufacturer’s emergency procedure at the machine. Know how to isolate power before you begin. Do not wait for a computer response. Keep the enclosure and all factory interlocks intact.

Software Stop depends on a working connection and a responsive controller. Stop took about 2 to 2.5 seconds in paused and beam-off tests on the development machine. **Stop and lid interlock behavior during an active cut have not been verified.** We do not know whether a separate circuit cuts the laser supply. If Stop is unconfirmed, treat the machine as active.

## The button copies when no job is waiting

**Never press the button on the Laserbox when no job is waiting.** The original copier mode then photographs the bed and burns along the dark lines it sees, about 6 seconds later. Our test machine did this and burned for 13 seconds. Its setting to switch this off had no effect.

The driver cancels a copy job, in our test after about a second. It can do that only while it runs and reaches the machine. Use the manufacturer’s emergency procedure if this happens.

## The machine has no password

Anyone on the same network as your Laserbox can start it, stop it and look through its camera, with or without this software.

- **USB only is the safest.** Then keep the network cable out, leave its Wi-Fi off, and do not share the USB network with other computers.
- **On a network:** never a guest, school or public network. Best is a separate network where only your one computer may reach it. That computer needs the ports 8080, 8081 and 8329. Block all others, and block its way to the internet.
- **Never forward a port to it** in your router.
- **Switch the machine off when nobody is there.**

The optional network page of this software asks for a PIN, but it does not protect the machine itself. The PIN travels without encryption, so use the page only on a network you trust.

## Starting from the computer

The button on the machine is the normal way. Starting from the computer is off by default and switches itself off again.

**The machine does not check the lid for such a start.** The driver checks it just before, which is weaker than a real safety switch. Use it only while you stand at the machine and see the bed. It was tried only with the laser off.

## Other people's programs

Close the original Laserbox app while you work with LightBurn. Only one computer may run this driver for one laser.

## Focus and thickness

The driver sets the height of the head from the thickness you give it. **With a wrong thickness the head can hit the material.** Confirm it whenever the material changes. Use flat sheets and hold them down.

## Materials

**Never cut or engrave:**

- **PVC, vinyl, artificial leather with PVC, and any plastic with chlorine.** They release hydrogen chloride, a gas that damages lungs, eyes and the machine.
- Plastics with fluorine such as PTFE, and any material you cannot identify.
- Polycarbonate, ABS and foams you do not know. They burn, melt and smoke badly.
- Mirrors and shiny metal. They can send the beam back.

Ask the seller for the safety sheet. The material list in this software comes from the original app. These settings are starting points and were not tested here. Try them on scrap.

## Sensors

Water, fan and purifier messages come from the machine. "No problem reported" means only that. Check the water level and the hose yourself. If the machine shows a fault, find the cause before you go on.

## Inside the machine

Do not open the electronics. **The laser supply can hold a deadly charge even after it was unplugged.** Leave it to someone qualified.

## No warranty

This software comes without any warranty, see [LICENSE](LICENSE). An earlier build was tested on one machine. Yours may behave differently, even if it is the same model.
