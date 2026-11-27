# PC Test Rig Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Run the MJW clock scripts unmodified on Windows or Linux against a simulated clock (fake `RPi.GPIO`, shared simulated hardware, simulated time) and watch them on a live local page.

**Architecture:** Every simulated script runs through `rigrun.py`, which patches `time` and `subprocess`, puts a fake `RPi.GPIO` first on `sys.path`, and attaches the process to a session file shared by all processes (memory-mapped, cross-process lock). `rig.py` creates the session, starts and stops scripts, limits speed and serves `web/live.html` plus a small JSON API on 127.0.0.1.

**Tech Stack:** Python 3.7+ standard library only (`mmap`, `struct`, `ctypes`/`fcntl`, `runpy`, `http.server`, `unittest`); plain HTML/CSS/JS page. `customtkinter` only for running the control panel.

**Spec:** `docs/superpowers/specs/2026-11-27-pc-test-rig-design.md`

## Global Constraints

- Never edit `Functioning scripts/*` or `Ludo Test Script/*`.
- Python 3.7 compatible syntax and stdlib only in `Simulator/pc_rig/` (no walrus, no `match`, no `list[int]`/`X | Y` annotations, no 3.8+ stdlib calls).
- Windows and Linux. Never call `os.kill(pid, 0)`; only signal a PID whose slot has a heartbeat newer than 2 s.
- The fake `RPi.GPIO` raises `RuntimeError` if imported outside `rigrun.py` (`rigcore.CONTEXT is None`).
- Defaults (hardware.json): minute disc 47087.1 steps/turn, 1 mark, 600 steps wide; hour disc 45641.8 steps/turn, 12 marks, 400 steps wide; pins stepMin 31, stepHr 37, enaMin 29, enaHr 35, dirMin 40, dirHr 33, switchMin 32, switchHr 22; enable level LOW, forward level HIGH; start `11:58:30`, speed 60, hands `12:00`.
- Deadline sleep slack: 0.5 simulated seconds. Gaps larger than 2.0 simulated seconds are idle time, not lost time.
- Server binds 127.0.0.1, default port 8777, tries the next 20 ports. POSTs need header `X-Rig-Token`.
- Speed choices on the page: pause, 1, 10, 60, 300, 600, 1200.
- Do not commit. Ludovico commits when he asks.
- Run tests from the project root: `python -m unittest discover -s Simulator/pc_rig/tests -t Simulator/pc_rig -v` (add `-p test_x.py` for one file).

## Review Focus

1. Run Clock pressed twice, or Skip Hour while the clock runs: two processes step the same motor; every pulse is applied atomically (no corrupted state), and pulses on the one shared STEP pin merge as on real hardware. Test: Task 1 `test_two_processes_step_same_motor`.
2. A script crashes (syntax error in an edited `clock9.py`, missing `customtkinter`): the traceback must reach the console and the slot must show exit code 1. Test: Task 4 `test_crash_is_logged_with_exit_code`.
3. Setting the Pi time while scripts sleep: a sleeping script keeps its remaining sleep, it does not sleep for the size of the jump. Test: Task 2 `test_time_jump_keeps_remaining_sleep`.
4. Closing the rig while a script ignores Ctrl+C: it must be force-killed, no orphan. Test: Task 5 `test_stop_all_kills_stubborn_script`.
5. Port 8777 already taken: the rig moves to the next free port. Test: Task 5 `test_server_skips_busy_port`.

---

### Task 1: Shared session core

**Files:**
- Create: `Simulator/pc_rig/hardware.json`, `Simulator/pc_rig/rigcore.py`, `Simulator/pc_rig/tests/__init__.py`, `Simulator/pc_rig/tests/test_core.py`, `.gitignore` (line `Simulator/pc_rig/run/`)

**Interfaces:**
- Produces (in `rigcore`):
  - `PROJECT_ROOT: str`, `RIG_DIR: str`, `PIN_UNSET, PIN_IN, PIN_OUT = 0, 1, 2`, `MOTORS = ("min", "hr")`, `NUM_SLOTS = 32`, `SLOT_FREE, SLOT_RUNNING, SLOT_EXITED = 0, 1, 2`, `CONTEXT = None`
  - `MotorSpec` namedtuple: `name, step, dir, ena, switch, steps_per_turn, marks, mark_width, forward_level, enable_level`
  - `Hardware.load(path) -> Hardware`, `Hardware.default() -> Hardware`; attributes `motors: dict`, `labels: dict[int, str]`, `start: str`, `speed: float`, `hands: str`; `role(pin) -> (motor, "step"|"dir"|"ena"|"switch") | None`; `to_dict() -> dict`
  - `Session.create(session_dir, hw, start_v, speed, hands_minutes) -> Session`, `Session.open(session_dir) -> Session`, `close()`
  - Time: `rnow() -> float`, `clock() -> (v0, r0, speed)`, `vnow() -> float`, `set_speed(speed)`, `set_time(v)`, `jump_total() -> float`, `requested_speed() -> float`, `set_requested_speed(s)`
  - Pins: `pin_state(pin) -> (mode, level, writer_slot)` (writer `-1` if none), `set_pin_mode(pin, mode, slot)`, `write_pin(pin, level, slot) -> bool`, `read_switch(pin) -> int | None`
  - Motors: `motor(name) -> {"pos", "total", "last_step_r", "dir"}`, `switch_low(name) -> bool`, `set_motor_pos(name, pos)`, `edges(pin) -> (falling, rising, last_falling_v, last_rising_v)`

- [ ] **Step 1: Write the failing tests** in `test_core.py` (each test creates a session in `tempfile.mkdtemp()`):

```python
def test_default_hardware_matches_clock9(self):
    hw = rigcore.Hardware.default()
    self.assertEqual(hw.motors["min"].step, 31); self.assertEqual(hw.motors["hr"].switch, 22)
    self.assertEqual(hw.role(29), ("min", "ena"))

def test_clock_runs_at_speed(self):          # speed 1000: 50 ms real ≈ 50 s simulated (±15)
def test_set_speed_is_continuous(self):      # vnow() before and after set_speed(1) differ < 0.5 s
def test_set_time_jumps_and_counts(self):    # set_time(v0 + 3600) → vnow() ≈ +3600, jump_total() ≈ 3600

def test_step_needs_output_enable_and_rising_edge(self):
    # enaMin LOW + stepMin LOW→HIGH moves +1; HIGH→HIGH does not; enaMin HIGH does not;
    # stepMin set back to PIN_IN (cleanup elsewhere) → write_pin returns False and pos unchanged
def test_direction_low_steps_backwards(self):   # dirMin LOW → pos −1
def test_switch_low_inside_mark_only(self):     # pos 0 → read_switch(32) == 0; pos 600 → 1; pos 599 → 0
def test_hour_disc_has_twelve_marks(self):      # pos round(45641.8/12) → switch_low("hr") True
def test_entering_mark_counts_falling_edge(self):  # set_motor_pos("min", -1) then one step → edges(32)[0] == 1
def test_two_processes_step_same_motor(self):   # two subprocesses each do 2000 step pulses via Session.open → 2000 <= pos <= 4000 and pos == total (one shared pin level; fails without the lock)
```

- [ ] **Step 2: Run to verify they fail**

Run: `python -m unittest discover -s Simulator/pc_rig/tests -t Simulator/pc_rig -p test_core.py -v`
Expected: errors `ModuleNotFoundError: No module named 'rigcore'`

- [ ] **Step 3: Write `hardware.json`** with the Global Constraints defaults (keys `pins`, `motors.min|hr.{steps_per_turn, marks, mark_width}`, `enable_level`, `forward_level`, `start`, `speed`, `hands`, `floating_enable: "disabled"`).

- [ ] **Step 4: Implement `rigcore`** with the signatures above.
  - One file `<session>/state.bin` (`mmap`), header with magic `b"MJWRIG01"`, clock fields behind a sequence counter (writer makes it odd, writes, makes it even; reader retries on odd or change).
  - `rnow()`: `time.perf_counter()` plus an offset: the creator stores `time.time() - perf_counter()`; an opener compares its own value and uses the difference only if it exceeds 0.05 s.
  - Lock: Windows named mutex (`kernel32.CreateMutexW` / `WaitForSingleObject` / `ReleaseMutex`, treat `WAIT_ABANDONED` as acquired), elsewhere `fcntl.flock` on `<session>/lock`; both wrapped with a process-wide `threading.RLock`.
  - `write_pin` on a STEP pin: step only on LOW→HIGH, only if the pin's hardware mode is `PIN_OUT`, only if the ENA pin is `PIN_OUT` at `enable_level`; direction from DIR if it is an output, else last direction; record a falling edge (with `vnow()`) when entering a mark and a rising edge when leaving.
  - Switch pins: LOW while `pos mod (steps_per_turn / marks) < mark_width`.
  - `Session.create` sets motor positions from `hands_minutes` (minute disc `(m mod 60)/60 × turn`, hour disc `(m mod 720)/720 × turn`, rounded).

- [ ] **Step 5: Run to verify they pass** (same command). Expected: `OK`.

---

### Task 2: Simulated time

**Files:**
- Create: `Simulator/pc_rig/simtime.py`, `Simulator/pc_rig/tests/test_simtime.py`

**Interfaces:**
- Consumes: `Session.vnow()`, `Session.clock()`, `Session.jump_total()`, `Session.rnow()`
- Produces: `simtime.install(session, on_lost=None, on_call=None) -> None`, `simtime.uninstall() -> None`, `simtime.real_sleep(seconds) -> None`, `simtime.SLACK_V = 0.5`. After `install`, `time.time`, `time.time_ns`, `time.localtime`, `time.gmtime`, `time.strftime`, `time.ctime`, `time.asctime`, `time.sleep` follow the session. `on_lost(seconds_v)` is called when a thread's schedule restarts; `on_call()` on every patched call.

- [ ] **Step 1: Write the failing tests** (`setUp`: session at 11:58:30 today, speed 1000; `tearDown`: `simtime.uninstall()`):

```python
def test_strftime_reads_simulated_clock(self):
    simtime.install(self.s)
    self.assertEqual(time.strftime("%H:%M"), "11:58")
def test_from_time_import_sleep_after_install_is_patched(self):
    simtime.install(self.s); from time import sleep; self.assertIs(sleep, time.sleep)
def test_sleep_waits_simulated_seconds(self):      # sleep(30) at speed 1000 → ≈30 ms real, vnow +30 (±2)
def test_many_small_sleeps_keep_schedule(self):    # 200 × sleep(0.07074) → simulated elapsed 14.148 (±0.3)
def test_overloaded_thread_reports_lost_time(self):  # speed 100000, 2000 × sleep(0.001) → on_lost total > 0
def test_pause_blocks_sleep(self):                 # set_speed(0), sleep(1) in a thread → still alive after 0.2 s real; set_speed(1000) → finishes
def test_time_jump_keeps_remaining_sleep(self):    # thread sleep(10) at speed 100; after 30 ms real set_time(vnow()-3600) → thread done within 0.3 s real
def test_uninstall_restores_real_time(self):
```

- [ ] **Step 2: Run to verify they fail** — `-p test_simtime.py`. Expected: `No module named 'simtime'`.

- [ ] **Step 3: Implement `simtime`.** Per-thread `threading.local` holds `deadline` and the `jump_total` seen when it was set.

```text
sleep(d): now = vnow(); adjust stored deadline by (jump_total() - stored_jump)
          lag = now - deadline
          base = deadline if deadline is set and lag <= SLACK_V else now
          if deadline is set and SLACK_V < lag <= 2.0: on_lost(lag)
          target = base + d; store target; wait until vnow() >= target + (jump_total() - jump_at_start)
wait:     paused (speed 0) → real_sleep(0.05) and re-check
          remaining real = (target - vnow()) / speed; > 2 ms → real_sleep(min(remaining - 1 ms, 0.05)); else busy-wait on perf_counter
```

- [ ] **Step 4: Run to verify they pass.** Expected: `OK`.

---

### Task 3: Fake `RPi.GPIO` and process context

**Files:**
- Create: `Simulator/pc_rig/fakes/RPi/__init__.py`, `Simulator/pc_rig/fakes/RPi/GPIO.py`, `Simulator/pc_rig/tests/test_gpio.py`
- Modify: `Simulator/pc_rig/rigcore.py` (add the process API below)

**Interfaces:**
- Consumes: Task 1 pins/motors/edges, `simtime` patched `time.time()` for bouncetime.
- Produces in `rigcore`:
  - Slots: `claim_slot(pid, name, path) -> int`, `heartbeat(slot)`, `finish_slot(slot, exit_code)`, `request_stop(slot)`, `stop_requested(slot) -> bool`, `add_lost(slot, seconds_v)`, `set_frames(slot, kind, frames)` (kind 0 = main thread, 1 = callback; frames = up to 3 `(file, line, func)`), `slots() -> list[dict]` with keys `slot, state, pid, name, path, exit, started_r, heartbeat_r, lost, main, cb, cb_r`, `log_path(slot) -> str`.
  - `ProcLog(path, name)` with `write(kind, text, v)` (JSON lines `{"t","k","s","p"}`; kinds `out`, `err`, `gpio`, `rig`), `LogTail(session_dir)` with `poll() -> list[dict]` (adds increasing `"id"`).
  - `ProcessContext(session, slot, log)` with `report_frames()` (records frames from files under `PROJECT_ROOT` but not under `RIG_DIR`) and `gpio(text)`.
- Produces `RPi.GPIO`: constants `BOARD=10, BCM=11, OUT=0, IN=1, HIGH=1, LOW=0, PUD_OFF=20, PUD_DOWN=21, PUD_UP=22, RISING=31, FALLING=32, BOTH=33, UNKNOWN=-1, VERSION="0.7.1-mjw-rig"`; functions `setmode, getmode, setwarnings, setup, output, input, cleanup, add_event_detect, remove_event_detect, add_event_callback, event_detected, wait_for_edge, gpio_function`, class `PWM` (no-op).

- [ ] **Step 1: Write the failing tests** (`setUp`: session, `rigcore.CONTEXT = ProcessContext(...)`, `simtime.install`, `sys.path.insert(0, fakes)`, fresh `import RPi.GPIO as GPIO` via `importlib.reload`):

```python
def test_import_outside_rig_raises(self):           # CONTEXT None → importing/using GPIO raises RuntimeError mentioning "rig.py"
def test_setup_before_setmode_raises(self):         # RuntimeError "Please set pin numbering mode"
def test_output_on_non_output_raises(self):         # RuntimeError "has not been set up as an OUTPUT"
def test_invalid_channel_raises(self):              # setup(1, OUT) → ValueError "invalid"
def test_bcm_numbering_maps_to_board(self):         # BCM 6 == BOARD 31 (stepMin)
def test_homing_loop_stops_on_mark(self):           # clock9 startupMin loop with 1 ms sleeps from pos 1000 → switch LOW, pos == math.ceil(turn)
def test_cleanup_makes_other_writes_ineffective(self):  # second process-like context cleanup → write ignored, gpio log mentions it
def test_falling_edge_runs_callback_once_with_bounce(self):  # add_event_detect(32, FALLING, cb, bouncetime=36000); enter mark twice within 10 s sim → cb called once with 32
def test_callback_exception_is_printed_not_fatal(self):
def test_channel_in_use_warning(self):              # another live slot set pin 31 up, warnings on → RuntimeWarning "already in use"; setwarnings(False) → none
def test_frames_point_at_project_file(self):        # call from a file under PROJECT_ROOT → slots()[0]["main"][0] has that file and line
```

- [ ] **Step 2: Run to verify they fail** — `-p test_gpio.py`. Expected: `No module named 'RPi'`.

- [ ] **Step 3: Implement** the slot/log/context API in `rigcore` and the fake module. Edge callbacks: one daemon thread per process polls `edges(pin)` every 1 ms real, compares with the counts seen at `add_event_detect`, applies bouncetime against `time.time()`, calls callbacks with the channel number in the caller's numbering. Every public GPIO function calls `CONTEXT.report_frames()`. Log GPIO events only for setmode, setup, ENA/DIR level changes, edge detection, callbacks, cleanup and ignored writes.

- [ ] **Step 4: Run to verify they pass.** Expected: `OK`.

---

### Task 4: `rigrun.py` wrapper

**Files:**
- Create: `Simulator/pc_rig/rigrun.py`, `Simulator/pc_rig/tests/test_rigrun.py`

**Interfaces:**
- Consumes: `Session.open`, `claim_slot`, `heartbeat`, `stop_requested`, `finish_slot`, `add_lost`, `ProcLog`, `ProcessContext`, `simtime.install`.
- Produces: `python rigrun.py <script> [args...]` (needs env `MJW_RIG_DIR`); `rigrun.rewrite_command(args) -> args` (`["python3"|"python"(+".exe"), "<x>.py", ...]` → `[sys.executable, RIGRUN_PATH, "<x>.py", ...]`, anything else unchanged); `rigrun.RIGRUN_PATH: str`.

- [ ] **Step 1: Write the failing tests** (helper runs `[sys.executable, rigrun.py, script]` with `MJW_RIG_DIR` set, timeout 30 s):

```python
def test_rewrite_command(self):
    self.assertEqual(rigrun.rewrite_command(["python3", "a.py", "1"])[1:], [rigrun.RIGRUN_PATH, "a.py", "1"])
    self.assertEqual(rigrun.rewrite_command(["git", "status"]), ["git", "status"])
def test_script_output_reaches_log_and_slot_exits_zero(self):
def test_crash_is_logged_with_exit_code(self):      # script raises → LogTail has "Traceback" (kind err), slot exit == 1
def test_script_folder_is_importable(self):          # script imports a sibling module (like sethour → clock_controller)
def test_child_started_with_python3_is_simulated(self):  # script runs subprocess.run(["python3", "child.py"]); child imports RPi.GPIO and reads switch → exit 0
def test_stop_request_raises_keyboardinterrupt(self):    # script: try loop of sleep(1) / except KeyboardInterrupt: print("stopped")
def test_clock9_starts_at_noon_and_cleans_up_on_stop(self):
    # session start 11:59:50, speed 300, hands 12:00; run real "Functioning scripts/clock9.py";
    # within 10 s real minute motor "total" > 0; request_stop → exits; enaMin and enaHr pins read HIGH or PIN_IN (cleanup)
```

- [ ] **Step 2: Run to verify they fail** — `-p test_rigrun.py`. Expected: `No module named 'rigrun'`.

- [ ] **Step 3: Implement `rigrun.main(argv) -> int`:** open the session from `MJW_RIG_DIR`, claim a slot (name = script file name), create `ProcLog` and `rigcore.CONTEXT`, `simtime.install(session, on_lost=..., on_call=CONTEXT.report_frames)`, replace `subprocess.Popen` with a subclass that applies `rewrite_command`, wrap `sys.stdout`/`sys.stderr` to copy complete lines to the log (kinds `out`/`err`), start a daemon thread (every 250 ms: heartbeat; on stop request call `_thread.interrupt_main()` once per second), set `sys.argv`, put the script folder at `sys.path[0]` and `fakes/` at `sys.path[1]`, `runpy.run_path(script, run_name="__main__")`; map `SystemExit` codes, print tracebacks of other exceptions and return 1; always `finish_slot`.

- [ ] **Step 4: Run to verify they pass.** Expected: `OK`.

---

### Task 5: `rig.py`: supervisor, speed limiter, server, command line

**Files:**
- Create: `Simulator/pc_rig/rig.py`, `Simulator/pc_rig/tests/test_rig.py`

**Interfaces:**
- Consumes: everything above; `rigrun.RIGRUN_PATH`.
- Produces:
  - `parse_time(text) -> (h, m, s)`, `start_epoch(text, today=None) -> float`, `hands_to_minutes(text) -> float` (`"9:37"` → 577.0, 12-hour)
  - `SCRIPTS = {"panel": "Ludo Test Script/UserInterface.py", "clock9": "Functioning scripts/clock9.py", "skiphour": "Functioning scripts/skiphour.py"}`
  - `Supervisor(session)`: `launch(script, args=()) -> Popen`, `stop(slot, grace=3.0)`, `stop_all(grace=3.0)`, `tick()`
  - `SpeedLimiter(session, requested)`: `requested` attribute, `update(now_r)`: lower actual speed ×0.7 when lost time > 2% of simulated time over the last 0.5 s, raise ×1.25 towards `requested` when below 0.2%
  - `make_server(session, supervisor, limiter, port=8777) -> (server, port)`; routes `GET /` (live.html with `{{TOKEN}}` replaced), `GET /api/state`, `GET /api/log?after=N`, `GET /api/source?path=...` (only `.py` under `PROJECT_ROOT`, else 403), `POST /api/control` (JSON `{"action": "speed"|"pause"|"resume"|"set_time"|"set_hands"|"slip"|"run"|"stop"|"stop_all", ...}`)
  - `main(argv=None) -> int`: options `script [args...]`, `--start`, `--speed`, `--hands`, `--port`, `--no-browser`, `--hardware`; prints install help when the panel is requested and `customtkinter` is missing.

- [ ] **Step 1: Write the failing tests**

```python
def test_hands_to_minutes(self): self.assertEqual(rig.hands_to_minutes("9:37"), 577.0); self.assertEqual(rig.hands_to_minutes("21:37"), 577.0)
def test_limiter_slows_down_and_recovers(self):    # fake lost-time growth → actual speed drops below requested; none → climbs back to requested
def test_state_endpoint_shape(self):               # keys v, speed, requested, motors.min.pos, procs
def test_source_outside_project_is_refused(self):  # path=C:/Windows/win.ini (or /etc/passwd) → 403; clock9.py → 200 and contains "def main"
def test_control_needs_token(self):                # POST without header → 403; with token, {"action":"slip","motor":"min"} → 200
def test_server_skips_busy_port(self):             # occupy 8777 → make_server returns another port
def test_stop_all_kills_stubborn_script(self):     # script catches KeyboardInterrupt and keeps looping → stop_all(grace=1) → process gone within 5 s
```

- [ ] **Step 2: Run to verify they fail** — `-p test_rig.py`. Expected: `No module named 'rig'`.

- [ ] **Step 3: Implement `rig.py`.** Sessions go in `Simulator/pc_rig/run/<YYYYmmdd-HHMMSS>/`; old session folders are deleted at start (errors ignored). `slip` moves the disc back until its switch opens (pos − 20, or to 20 steps before the mark start if still inside a mark). `set_hands` sets both positions. `run` accepts the `SCRIPTS` keys. Ctrl+C in the rig terminal → `stop_all()` then exit.

- [ ] **Step 4: Run to verify they pass.** Expected: `OK`.

---

### Task 6: Live page

**Files:**
- Create: `Simulator/pc_rig/web/live.html`

**Interfaces:**
- Consumes: the Task 5 API. `{{TOKEN}}` placeholder for the POST header.

- [ ] **Step 1: Write the page** in the look of `Simulator/mjw-clock-sim.html` (same tokens, fonts, dial drawing, light and dark): dial with hands from `motors.*.pos`, Pi-time ghost hands from `v`, lit switch marks; readouts (Pi time, face, difference, requested and actual speed); motor rows; process list with current function/line, lost time and Stop; source panel for the selected process (fetch `/api/source`, highlight `main[0]`, tint `main[1:]`, flash `cb` lines when `cb_r` is under 1.5 s old); console from `/api/log` tagged by script; controls for speed, Pi time, hands, slip, run buttons, Stop all. Poll `/api/state` every 80 ms and `/api/log` every 250 ms; show a banner when the rig stops responding.

- [ ] **Step 2: Verify by hand:** `python Simulator/pc_rig/rig.py "Functioning scripts/clock9.py" --start 11:59:30 --speed 60 --no-browser`, open the printed URL; at 12:00 the minute hand moves, line 68/70 highlights, `Stop` ends the process and the console shows its exit.

---

### Task 7: README, Python 3.7 check, control panel on this PC

**Files:**
- Create: `Simulator/pc_rig/README.md`, `Simulator/pc_rig/tests/test_py37.py`
- Modify: `HANDOFF.md` (short "PC test rig" section), `README.md` (one line pointing to `Simulator/pc_rig/README.md`)

- [ ] **Step 1: Write the failing test**

```python
def test_rig_sources_parse_as_python37(self):
    for path in all .py files under Simulator/pc_rig (excluding run/):
        ast.parse(source, filename=path, feature_version=(3, 7))
```

- [ ] **Step 2: Run** `-p test_py37.py`. Expected: PASS once everything above follows the constraints (fix any file that fails).

- [ ] **Step 3: Write `Simulator/pc_rig/README.md`:** what it does and does not do, Windows setup (`py -m pip install customtkinter`), Linux setup (`sudo apt install python3-tk`, `python3 -m venv .venv`, `.venv/bin/pip install customtkinter`), commands, the page, hardware.json, limits (timing, Python version on the Pi, `datetime` not simulated).

- [ ] **Step 4: Install `customtkinter`** on this PC and run `python Simulator/pc_rig/rig.py`: the control panel opens, Run Clock starts `clock9.py` in the page's process list, Set Minute moves the minute disc. Record any Tk 9.0 problem in the README.

- [ ] **Step 5: Run the full suite.** Expected: `OK`.
