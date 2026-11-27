# PC test rig for the MJW clock scripts: design

**Date:** 27 Nov 2026
**Status:** approved in conversation (27 Nov 2026), including "run on Windows and Linux, Python 3.7+".

## Why

Ludovico wants to run the real clock scripts (the control panel and `clock9.py`) on a normal computer and watch a simulated clock respond, so changes can be tested before they go on the Pi. The browser simulator in `Simulator/mjw-clock-sim.html` only replays a JavaScript copy of `clock9.py`. It never runs the real file, so edits and control-panel clicks don't show up in it.

Testing happens on this Windows PC today, and on a Linux machine tomorrow.

## Goals

- Run the project's scripts **unmodified**: `Functioning scripts/clock9.py`, `Functioning scripts/skiphour.py`, `Ludo Test Script/UserInterface.py`, `Ludo Test Script/sethour.py`, `Ludo Test Script/setmin.py` (and `clock_controller.py` through them), plus any future script that uses the same `RPi.GPIO` calls.
- Simulate the hardware the scripts drive: two stepper drivers (step, direction, enable), the minute and hour discs, and their switch marks.
- One simulated clock shared by every script, including the ones the control panel starts as separate programs.
- Simulated time that the user can set (for example 11:58) and speed up or pause, so 12:00, 23:45 and midnight can be tested in minutes.
- A live page on `localhost` showing the dial, motors, switches, each running script with its **current line in the real source file**, its print output and errors, and Stop buttons.
- One command to start everything.
- Works on Windows and Linux with Python 3.7 or later. Only the control panel needs an add-on (`customtkinter`).

## Non-goals

- Matching the Pi's exact timing. The rig honours the scripts' `sleep()` calls; Python overhead on the Pi is not modelled.
- Testing Pi-only setup (autostart, desktop icon, real pin wiring).
- Patching `datetime.now()`. None of the scripts use it.

## Anti-goals (would make this a failure even if it works)

- Any change to the clock scripts, or anything that could make the Pi copy behave differently. The fake `RPi.GPIO` must only load when a script is started through the rig.
- Silently wrong timing. If the computer cannot keep up with the chosen speed, the rig must slow down and say so rather than let the hands drift for no real reason.
- Touching real hardware, ever.

## Constraints found

- `UserInterface.py` starts every button's script with `python3 …`. On this PC `python3` is the Microsoft Store shortcut.
- `clock_controller.py` runs `from time import sleep` **before** `import RPi.GPIO`, so time must be patched before the script starts, not inside the fake GPIO module.
- `sethour.py` and `setmin.py` import `clock_controller` from their own folder, so the script folder must be first on `sys.path`, as it is when Python runs a file directly.
- `clock9.py` never exits by itself and stops only on Ctrl+C (`KeyboardInterrupt` handler disables the motors and calls `GPIO.cleanup()`).
- RPi.GPIO pin state is global hardware state: if one script calls `GPIO.cleanup()`, another script's output pins stop driving even though that script still thinks they are outputs.
- This PC: Python 3.15.2 with Tk 9.0; `customtkinter` not installed. The Pi may run Python 3.7.
- Linux: `python3-tk` is a separate package; newer distributions refuse a system-wide `pip install` (`externally-managed-environment`).
- `os.kill(pid, 0)` on Windows kills the process, so it can never be used as a liveness check.

## Approaches considered

1. **Custom fake `RPi.GPIO` + simulated hardware + live page (chosen).** The only way to run the scripts unchanged and have their switch loops terminate.
2. **Ready-made GPIO fakes (`fake-rpi`, GPIO emulator packages).** They stub the pins only. `clock9.py`'s startup loop would wait forever for a switch that never closes.
3. **Desktop (Tkinter) window instead of a browser page.** No server needed, but it duplicates the simulator's look in another toolkit and has less room for the source and console. The browser page reuses the simulator's design.

## Design

### Files (`Simulator/pc_rig/`)

| File | Role |
|---|---|
| `rig.py` | Entry point. Creates the session, serves the live page, starts scripts, supervises them, adjusts speed. |
| `rigrun.py` | Wrapper every simulated script runs through: sets paths, patches time and `subprocess`, copies print output to the session log, registers the process, then runs the script as `__main__`. |
| `rigcore.py` | Shared session state: memory-mapped file, cross-process lock, clock mapping, pins, motors, switches, edge counters, process table, logs. |
| `simtime.py` | Simulated `time` functions. |
| `fakes/RPi/__init__.py`, `fakes/RPi/GPIO.py` | The fake `RPi.GPIO`. Only on `sys.path` inside `rigrun.py`. |
| `hardware.json` | Pins and disc numbers, start time and speed defaults. Edited after the Pi measurements. |
| `web/live.html` | The live page. |
| `tests/` | `unittest` tests (no extra packages). |
| `README.md` | Setup and use on Windows and Linux. |

Runtime files go in `Simulator/pc_rig/run/<session>/` (ignored by git).

### Shared state

One memory-mapped file per session, opened by the rig and by every script process:

- **Header:** magic and version; the clock mapping (`V0`, `R0`, `speed`) guarded by a sequence counter so readers never see a half-written mapping.
- **Pins** (BOARD 1–40): mode (unset, in, out), level, last writer.
- **Motors** (minute, hour): position in steps, total steps, time of last step, last direction.
- **Switch edges** (per switch pin): falling and rising counters and the simulated time of the last of each.
- **Process table** (32 slots): state, PID, name, script path, heartbeat, stop request, lost time, and the last three source frames (file, line, function) for the main thread and for callback threads.

Writes go through one cross-process lock: a named mutex on Windows, `fcntl.flock` on Linux, plus a thread lock inside each process.

### Hardware model

- A rising edge on a STEP pin moves its disc one step, but only if the hardware pin is an output (not reset by another script's `cleanup()`) and the driver is enabled (ENA at the enable level; a pin that is not an output counts as disabled).
- DIR at the forward level means +1, otherwise −1; a DIR pin that is not an output keeps the last direction.
- A switch reads LOW while its disc is inside a mark: minute disc 1 mark per turn, hour disc 12 marks per turn. Default numbers match the browser simulator (47,087 and 45,642 steps per turn, marks 600 and 400 steps wide) and live in `hardware.json`.
- The process making a step updates the edge counters when it moves a disc into or out of a mark.

### Time

- Simulated time `V = V0 + speed × (R − R0)`, where `R` is a real clock shared by all processes (`time.perf_counter()`, with a startup check against the rig's wall-clock offset and a correction if they disagree).
- `rigrun.py` replaces `time.time`, `time.time_ns`, `time.localtime`, `time.gmtime`, `time.strftime`, `time.ctime`, `time.asctime` and `time.sleep` before the script runs. `monotonic` and `perf_counter` stay real.
- `sleep(d)` is deadline-based per thread: each sleep ends at the previous deadline plus `d`, so Python overhead between steps doesn't slow the clock. If a thread falls more than 0.5 simulated seconds behind, the schedule restarts from now and the gap is added to that process's **lost time**.
- Waits are done in slices of at most 50 ms real time (so pause, speed changes and Stop take effect quickly), with a short busy-wait at the end for sub-millisecond accuracy.
- **Speed limiter:** the rig watches lost time. If processes lose more than 2% of simulated time, it lowers the actual speed; it raises it back towards the requested speed when they keep up. The page shows requested and actual speed.

### Fake `RPi.GPIO`

- Same constants and values as RPi.GPIO. Functions: `setmode`, `getmode`, `setwarnings`, `setup`, `output`, `input`, `cleanup`, `add_event_detect`, `remove_event_detect`, `add_event_callback`, `event_detected`, `wait_for_edge`, `gpio_function`, a no-op `PWM`.
- BOARD and BCM numbering (BCM translated to BOARD).
- Same errors as the real library for common mistakes: no `setmode`, output on a channel not set up as an output, input on a channel not set up, invalid channel, conflicting edge detection.
- "Channel already in use" warning when warnings are on and another running script has set the pin up.
- Edge callbacks run on one background thread per process (as RPi.GPIO does), fed by the shared edge counters; `bouncetime` is applied in simulated milliseconds. Exceptions in callbacks are printed, not fatal.
- Pins `cleanup()` resets become inputs in the shared state.
- Notable GPIO events (setmode, setup, ENA and DIR changes, edge detection, callbacks, cleanup, ignored writes) go to the session log. Individual steps do not.

### Processes

- Every simulated script runs as `python rigrun.py <script> [args]`.
- Inside the control panel's process, `subprocess.Popen` is wrapped: a command starting with `python3` or `python` followed by a `.py` file is rewritten to `sys.executable rigrun.py <script> …`. Everything else is untouched.
- Each process claims a slot, updates a heartbeat every 250 ms and records its source frames on every GPIO or time call (only frames from project files, not the rig or the standard library).
- **Stop** works like Ctrl+C: the rig sets the stop request, the process raises `KeyboardInterrupt` in its main thread, so `clock9.py`'s own handler runs. If it has not exited after 3 s the rig kills it. A PID is only signalled while its slot has a fresh heartbeat.
- Closing the rig (Ctrl+C in its terminal) stops every process it knows about.
- stdout and stderr are copied, line by line, to the session log; the script's own output is unchanged.

### Live page

`http://127.0.0.1:<port>/` (default port 8777, next free one if taken), opened automatically.

- Dial with hands from the simulated disc positions, Pi-time ghost hands, switch marks lit while closed.
- Readouts: Pi time, face reading, difference; requested and actual speed.
- Motors: enabled or not, direction, stepping rate, which script last drove them.
- Process list: name, PID, current function and line, lost time, Stop.
- Source panel: the selected process's current file, read from disk, with the main thread's line highlighted, caller lines tinted and callback lines flashing.
- Console: print output, errors and GPIO events from all processes, tagged by script.
- Controls: speed (pause, 1×, 10×, 60×, 300×, 600×, 1200×), set Pi time, set hands, slip a disc off its mark, run the control panel / `clock9.py` / `skiphour.py`, Stop all.
- The server binds to 127.0.0.1 only, serves source files only from inside the project folder, and requires a per-session token on every request that changes something.

### Command line

```
python Simulator/pc_rig/rig.py                     # control panel + live page
python Simulator/pc_rig/rig.py "Functioning scripts/clock9.py"
python Simulator/pc_rig/rig.py --start 11:58 --speed 60 --hands 12:00
python Simulator/pc_rig/rig.py --no-browser --port 8800
```

The rig checks for `customtkinter` before starting the control panel and prints the install command for the current system if it is missing.

## Testing

- Unit tests for the shared state (stepping, enable and direction, switch levels, edge counters, clock mapping, process slots), the fake GPIO (errors, BCM mapping, cleanup effects, edge callbacks with bouncetime) and simulated time (mapping, `strftime`, deadline sleep, pause).
- Integration tests through `rigrun.py`: a homing loop stops on a mark; the real `clock9.py`, started at 11:59:50 at high speed, starts stepping at 12:00 and, when stopped, runs its Ctrl+C handler (both motors disabled).
- A syntax check of every rig file against Python 3.7 grammar (`ast.parse(..., feature_version=(3, 7))`).
- Manual: the control panel on this PC (needs `customtkinter`).

## Left to the builder

- Exact byte layout of the shared file, slot sizes and polling intervals.
- Page layout details, within the look of `Simulator/mjw-clock-sim.html`.
- Wording of log lines.
