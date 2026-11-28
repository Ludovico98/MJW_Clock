# MJW clock PC test rig

Runs the clock's Raspberry Pi scripts on a Windows or Linux PC, unmodified, against a simulated clock. A live page in your browser shows the hands, the motors, which line of each script is running, and the console.

## What it does

- Runs the real scripts (`Functioning scripts/clock9.py`, `skiphour.py`, and the control panel in `Ludo Test Script/UserInterface.py` with its `sethour.py` and `setmin.py`) without any change to them.
- Replaces `RPi.GPIO` with a fake one that drives two simulated stepper motors and their position switches.
- Replaces the time functions (`time.sleep`, `time.time` and friends) with a simulated clock that you can speed up (1x to 1200x and more), pause and set.
- Starts any script the panel starts, and shows it as another process on the page.

## What it does not do

- It does not give Pi-exact timing. It shows the logic and the order of events, not how fast the Pi would do it.
- It does not simulate `datetime`. A script that reads `datetime.now()` sees the PC's real time.
- It does not touch real hardware. Nothing here replaces the test on the Pi.

## Setup

You need Python 3.7 or newer. Only the control panel needs an extra package (`customtkinter`). `clock9.py` and `skiphour.py` need nothing.

| System | Steps |
| --- | --- |
| Windows | `py -m pip install customtkinter` |
| Linux | `sudo apt install python3-tk`, then `python3 -m venv .venv`, then `.venv/bin/pip install customtkinter` (run the rig with `.venv/bin/python`) |

If `customtkinter` is missing, `rig.py` prints these steps and stops.

## Commands

Run them from the project folder (`MJW_Clock`). On Windows use `py` instead of `python3`.

```
python3 Simulator/pc_rig/rig.py                          # control panel + live page
python3 Simulator/pc_rig/rig.py clock9                   # run clock9.py straight away
python3 Simulator/pc_rig/rig.py skiphour --start 11:59:30 --speed 300
python3 Simulator/pc_rig/rig.py "Functioning scripts/clock9.py"   # any script by path
```

| Option | Meaning |
| --- | --- |
| `script` | A path, or `panel`, `clock9`, `skiphour`, or the automatic clock's `clockd`, `autopanel`, `auto` (see below). Default: the control panel. |
| `--start H:MM[:SS]` | Simulated time at the start. Default from `hardware.json`. |
| `--speed N` | Simulated seconds per real second. Default from `hardware.json`. |
| `--hands H:MM` | What the hands show at the start (12 hour). Default from `hardware.json`. |
| `--date YYYY-MM-DD` | Simulated date. Default: today. Use it for the daylight-saving nights. |
| `--no-clock-reference` | `clockd` only: start without a saved mark reference. |
| `--port N` | Port of the live page. Default 8777 (the rig tries the next 20 if it is busy). |
| `--no-browser` | Do not open the live page. |
| `--hardware FILE` | Use another hardware file. |

Extra arguments the rig does not know go to the script. The scripts print to the rig's terminal as usual (the page's Console shows the same lines). Ctrl+C stops everything.

The page is at `http://127.0.0.1:8777/`. It listens on this PC only.

## Automatic clock (`auto_clock`)

The rig runs the new service and its panel as they are, against the simulated clock:

```
python3 Simulator/pc_rig/rig.py auto                                   # clockd.py + the new panel
python3 Simulator/pc_rig/rig.py clockd --start 15:20 --speed 60        # the service only
python3 Simulator/pc_rig/rig.py clockd --date 2027-10-31 --start 1:50  # the autumn clock change (02:00 BST)
python3 Simulator/pc_rig/rig.py clockd --date 2027-03-28 --start 0:50  # the spring clock change (01:00 GMT)
```

- **Folders.** The service's runtime and state folders are inside the session folder (`clock/run`, `clock/state`). The rig prints a `clockctl:` line with the `MJW_CLOCK_RUN_DIR` to use, so `clockctl.py status`, `resync`, `stop`, `start` and `set-reference` work from a second terminal.
- **Saved mark reference.** At start the rig writes the saved mark reference from the simulated discs, as on a Pi that has run before. With `--no-clock-reference` the service homes and then waits in `needs reference`. Answer it with `clockctl.py set-reference --hour H`, where H is the hour the simulated hour hand is parked on.
- **Time sync.** The rig tells the service the time is synced (`MJW_CLOCK_TIME_SYNC=assume`). Export `MJW_CLOCK_TIME_SYNC=never` before starting the rig to see it wait.
- **Time zone.** `clockd` always uses `time_zone` from `auto_clock/settings.json` (`Europe/London`). On a PC in another time zone, its hands differ from the page's Pi time by the difference between the zones.
- **Speed.** Above about 300× the rig's per-step cost slows the service's fast moves (homing, catching up) in simulated terms. The results are still right, but start-up takes many simulated minutes. Start slowly and raise the speed once it shows `running`.

Check by hand with `rig.py auto`:

1. The panel shows "Finding the hand positions", then "Moving the hands to the current time", then "Running". The hands reach the Pi time.
2. **Stop:** the panel shows "Stopped", the motors go off, the hands stay still. **Start:** it homes again and returns to "Running".
3. **Re-sync:** it homes again and returns to "Running".
4. Stop `clockd` from the page: within about 10 s the panel shows "Clock service not running" and its buttons are greyed out. Run `clockd` again from the page: it recovers.
5. Set the Pi time back by 2 hours on the page: the hour hand goes forward the long way, and the panel never says "Waiting for the clocks to go back".

The end-to-end tests (`tests/test_auto_clock.py`) run these scenarios automatically and take about a minute. `MJW_E2E=0` skips them.

## The live page

| Section | What it shows |
| --- | --- |
| Controls | Speed (Pause, 1, 10, 60, 300, 600, 1200), set the Pi time, set what the hands show, slip a disc off its mark, run the panel or a script, Stop all. |
| Dial | The hands (from the motor positions), the Pi time as a ghost hand, the switch marks (bright when the switch is closed). |
| Readouts | Pi time, the time read from the hands, the difference, requested and actual speed, state. |
| Motors | Enabled, direction, stepping, position, which script drives each motor. |
| Processes | Each script: PID, state, current function and line, lost time, Stop. |
| Source | The selected script. Orange line: running now. Tan: callers. Blue flash: a switch callback ran. |
| Console | Script output and GPIO events, tagged by script. |

"Slip" moves a disc off its home mark, to test how a script recovers.

The rig slows itself down when the PC cannot keep up (the "actual speed" drops below "requested"), so a script does not lose time.

## hardware.json

`Simulator/pc_rig/hardware.json` describes the clock. After the Pi measurements on 28 Nov, edit these:

| Key | What it is |
| --- | --- |
| `pins` | BOARD pin numbers for step, enable, direction and switch of each motor. |
| `motors.min`, `motors.hr` | `steps_per_turn` (measured), `marks` (switch marks per turn), `mark_width` (steps the switch stays closed). |
| `enable_level`, `forward_level` | `LOW` or `HIGH`: the level that enables a driver and the level for forward. |
| `floating_enable` | What an enable pin does when it is not driven (`disabled` or `enabled`). |
| `start`, `speed`, `hands` | Default start time, speed and hands reading. |

## Limits

- Timing is not Pi-exact. The simulated time is a model.
- The Pi may run Python 3.7. The rig sources are checked to parse as 3.7 (`tests/test_py37.py`), but only a run on the Pi proves it.
- `datetime` is not simulated (see above).
- On Windows, before Python 3.11, `time.sleep` can wake up about 15 ms late. At high speed that is many simulated seconds (18 s at 1200x), and the rig counts it as lost time, so the actual speed may drop below the requested one. That is the PC, not the script. (A script that comes back late counts as idle, not as losing time, only when it was away for more than 2 simulated seconds and also more than 0.25 real seconds.)
- State files the scripts write next to themselves are redirected into the session folder (currently `clock_state.json`), so a run does not change the saved hand positions in the script folder.
- Closing the rig by any means (Ctrl+C, closing its terminal, killing it) stops its scripts within about 10 s.
- The rig runs whatever is in the working copy of the scripts, including uncommitted edits. Check which version you are testing.
- A script started by the panel that hangs and stops sending its heartbeat for more than 2 s is not force-killed. Use Stop all, or close the rig.
- Windows was not run when this was written (built and tested on Linux, Python 3.12).

## Tests

From the project folder:

```
python3 -W error -m unittest discover -s Simulator/pc_rig/tests -t Simulator/pc_rig -v
```

Each run writes a session folder under `Simulator/pc_rig/run/`. It is ignored by git and old ones are cleaned up on the next start.
