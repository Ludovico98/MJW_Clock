# MJW Clock

Python software that drives the MJW mechanical clock from a Raspberry Pi.

The clock has two discs, a **minute disc** and an **hour disc**. Each disc is turned by its own stepper motor and has a home switch. The program turns the discs at a steady speed and uses the switches to check itself against the Pi's system time. The clock runs every afternoon and evening, and goes back to its home position overnight.

A desktop control panel lets staff start the clock, skip an hour, or set the hands without opening a terminal.

> Current status and known bugs: see [HANDOFF.md](HANDOFF.md).

---

## The control panel

Launched from the **MJW Clock Control** desktop icon (`Ludo Test Script/UserInterface.py`).

```
+------------------------------------------+
|          MJW Clock Control Panel         |
|  +------------------------------------+  |
|  |  Hour (0-23)        Minute (0-59)  |  |
|  |  [ e.g. 10     ]    [ e.g. 30    ] |  |
|  |  [  Set Hour   ]    [ Set Minute ] |  |
|  +------------------------------------+  |
|             [   Run Clock   ]            |
|             [  Skip 1 Hour  ]            |
|                                          |
|          Ready to control clock          |
+------------------------------------------+
```

| Button | Runs | What it does |
|---|---|---|
| **Set Hour** | `sethour.py <hour> --minute <min>` | Sends the hour disc home, then moves it to that hour (plus the minute fraction). |
| **Set Minute** | `setmin.py <minute>` | Sends the minute disc home, then moves it to that minute. |
| **Run Clock** | `clock9.py` | Starts the main clock program in the background. |
| **Skip 1 Hour** | `skiphour.py` | Sends the minute disc home, then moves the hour disc on to the next hour position. |

The status line at the bottom shows progress and any error message.

---

## How the clock program works (`clock9.py`)

```mermaid
flowchart TD
    A[Start clock9.py] --> B[Home both discs:<br/>step fast until each switch closes]
    B --> C{Pi time between<br/>startHour and endHour?}
    C -- yes --> D[Running mode:<br/>minute motor 1238 steps,<br/>then hour motor 100 steps]
    D --> C
    C -- no --> E[Sleep mode:<br/>return both discs home,<br/>switch motors off]
    E --> C
    S1([Minute switch closes]) -.-> F[minCount + 1,<br/>compare with real minute]
    S2([Hour switch closes]) -.-> G[hrCount + 1,<br/>compare with real hour,<br/>adjust minRatio by 1]
```

1. **Startup.** Both motors step fast until their home switches close. The program treats this as the start position. Counters start at `-1`.
2. **Running mode** (from `startHour` to `endHour`, default 12:00 to midnight). The main loop moves the minute motor `minRatio` steps, then the hour motor `hrRatio` steps, one after the other. Each step takes `2 × delayMotor` seconds. With the default values, one loop takes about 94.6 s: (1238 + 100) × 2 × 0.03537 s.
3. **Self-correction.** Each switch triggers an interrupt:
   - Minute switch: `minCount` goes up by 1 and is compared with the real minute. This changes the motor speed by `deltaMin`. `deltaMin` is currently `0`, so this correction is **off**.
   - Hour switch: `hrCount` goes up by 1 and is compared with the real hour. If the clock is behind, `minRatio` goes down by 1, so each loop is shorter. If the clock is ahead, `minRatio` goes up by 1.
4. **Sleep mode** (outside the running window). Both discs are driven back to their home switches and the motors are switched off, ready for the next day.
5. **Stopping.** Press **Ctrl+C**. This switches the motors off and releases the GPIO pins.

> **Use Ctrl+C, not Ctrl+Z.** Ctrl+Z only pauses the program. The motors stay powered, the pins stay claimed, and a second copy of the program started later will fight the paused one. Run `jobs` to list paused copies and `kill %1` (and so on) to end them.

### Settings (top of `clock9.py`)

| Setting | Value | Meaning |
|---|---|---|
| `delayMotor` | `0.035370` | Half of one step, in seconds. Sets the running speed of both motors. |
| `delayMotorFast` | `0.001` | Half of one step during fast homing moves. |
| `deltaMin` | `delayMotor * 0.00` | Speed change per minute-switch mismatch. `0` means the correction is off. |
| `minRatio` | `1238` | Minute-motor steps per loop. Changes by 1 automatically each hour. |
| `hrRatio` | `100` | Hour-motor steps per loop. |
| `minBounce` | `36000` | Minute-switch debounce time in ms (36 s). |
| `hrBounce` | `200000` | Hour-switch debounce time in ms (200 s). |
| `startHour` | `12` | Hour (24 h) the clock starts running. |
| `endHour` | `startHour + 12` | Hour the clock stops (24 = midnight). |
| `endMinute` | `45` | Meant to stop the clock at `(endHour - 1):45`. **Does not work** (see HANDOFF.md). |

---

## Hardware

- Raspberry Pi 4 Model B, 4 GB RAM, Raspberry Pi OS. User `pi`, project folder `/home/pi/MJW_Clock`.
- Two stepper motors, each on a driver with STEP, DIR and ENA inputs.
- Two home switches. A switch reads `LOW` when its disc is at the switch.

GPIO pins use **BOARD** (physical pin) numbering:

| Signal | Minute disc | Hour disc |
|---|---|---|
| Step | 31 | 37 |
| Direction (`HIGH` = forward) | 40 | 33 |
| Enable (`LOW` = motor on) | 29 | 35 |
| Home switch (`LOW` = at home) | 32 | 22 |

---

## Files

```
MJW_Clock/
├── Functioning scripts/
│   ├── clock9.py              Main clock program (runs the clock all day)
│   └── skiphour.py            Moves the hour disc on to the next hour
├── Ludo Test Script/
│   ├── UserInterface.py       Desktop control panel (CustomTkinter)
│   ├── clock_controller.py    Shared motor and homing code used by sethour/setmin
│   ├── sethour.py             Sets the hour disc to a given hour
│   ├── setmin.py              Sets the minute disc to a given minute
│   ├── launch_clock_ui.sh     Starts the control panel (used by the desktop icon)
│   ├── create_shortcut.py     One-time setup: desktop icon and menu entry
│   └── MJW_Clock_Control.desktop  Desktop icon entry
├── README.md                  This file
├── HANDOFF.md                 Progress log, known bugs, next steps
└── LICENSE
```

> The folder `Ludo Test Script` holds the live control panel despite its name. Do not rename it unless you also run `create_shortcut.py` again on the Pi: the desktop icon points at this path.

---

## Installing on the Raspberry Pi

1. Copy or clone this repository to `/home/pi/MJW_Clock`.
2. Install the system packages:
   ```bash
   sudo apt update
   sudo apt install python3-tk python3-rpi.gpio
   pip3 install customtkinter
   ```
3. Create the desktop icon (this also installs CustomTkinter if it is missing):
   ```bash
   cd "/home/pi/MJW_Clock/Ludo Test Script"
   python3 create_shortcut.py
   ```
4. Double-click **MJW Clock Control** on the desktop.

If the setup script fails, create the icon by hand:

```bash
chmod +x "/home/pi/MJW_Clock/Ludo Test Script/launch_clock_ui.sh"
cp "/home/pi/MJW_Clock/Ludo Test Script/MJW_Clock_Control.desktop" ~/Desktop/
chmod +x ~/Desktop/MJW_Clock_Control.desktop
```

### Running without the control panel

```bash
python3 "/home/pi/MJW_Clock/Ludo Test Script/UserInterface.py"   # control panel
python3 "/home/pi/MJW_Clock/Functioning scripts/clock9.py"        # clock only, stop with Ctrl+C
```

### Troubleshooting

| Problem | Fix |
|---|---|
| Icon does not appear | Log out and back in. |
| `Permission denied` | `chmod +x` the `.sh` and `.desktop` files (see above). |
| `No module named customtkinter` | `pip3 install customtkinter` |
| GPIO errors | Run on the Pi only. `RPi.GPIO` does not work on Windows or Mac. |
| Hands fight or jump | Another copy of a clock script is still running. Check with `ps aux \| grep python`. |

**PC test rig:** to run the scripts on a PC against a simulated clock, see [`Simulator/pc_rig/README.md`](Simulator/pc_rig/README.md).
