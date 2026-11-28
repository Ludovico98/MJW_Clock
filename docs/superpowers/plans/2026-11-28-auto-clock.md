# Automatic MJW Clock Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a background service (`clockd.py`) that keeps the MJW clock's hands on local wall-clock time 24/7. It recovers by itself after power cuts and crashes, and follows daylight saving. The plan also replaces the manual time inputs with a status-only shop panel.

**Architecture:**
- Pure position logic lives in `clocklogic.py`.
- File and system helpers live in `clockio.py`.
- The GPIO driver and state machine live in `clockd.py`. GPIO and the clock are passed in, so the whole service runs in unit tests against a fake disc.
- The panel and `clockctl.py` only exchange JSON files with the service, through `/run/mjw-clock/`.
- The PC rig gains launch support and end-to-end tests at high simulated speed.

**Tech Stack:** Python 3.7+ standard library, `unittest`, customtkinter (panel only), systemd, bash.

**Spec:** `docs/superpowers/specs/2026-11-28-auto-clock-design.md`

## Global Constraints

- Runs on **Python 3.7**: no `zoneinfo`, walrus operator, `dict | dict`, `functools.cached_property`, `math.prod`, `shlex.join` or `importlib.metadata`.
- Standard library only. The single exception is `customtkinter`, which is imported **inside `panel.main()` only**.
- **Time:** only `time.time()`, `time.localtime()` and `time.sleep()`, always through an injected `clock` object (the `time` module in production). Never `datetime.now()`.
- **Never change anything** in `Functioning scripts/` or `Ludo Test Script/`.
- **No `git commit` and no `git push`.** The owner's rule: each task ends with its tests passing, and the controller snapshots the result. Wherever the template says "Commit", read it as "Snapshot".
- **The real `RPi.GPIO` is installed on this PC.**
  - `RPi.GPIO` is imported only inside `clockd.main()` and `measure.main()`, and only after `clockio.gpio_guard()` has passed.
  - Tests never import it.
  - Never run `clockd.py` or `measure.py` directly on this PC; use the rig.
- **Pins** (BOARD numbering):

  | Hand | step | dir | enable | switch |
  |---|---|---|---|---|
  | minute | 31 | 40 | 29 | 32 |
  | hour | 37 | 33 | 35 | 22 |

  Enable is active `LOW`, forward is DIR `HIGH`, and a switch reads `LOW` on a mark.
- **State strings, exactly:**
  - `starting`
  - `waiting for time sync`
  - `homing`
  - `needs reference`
  - `moving to time`
  - `running`
  - `waiting (DST)`
  - `stopped`
  - `error`

  The error text goes in `message`.
- **`clockd.py` exit codes:** 0 on SIGTERM or Ctrl+C, 2 for invalid settings or a refusal by the PC guard, 3 when another copy is already running.
- **Environment variables:**
  - `MJW_CLOCK_RUN_DIR` (default `/run/mjw-clock`)
  - `MJW_CLOCK_STATE_DIR` (default `auto_clock/state`)
  - `MJW_CLOCK_TIME_SYNC`: `assume` or `never`
  - `MJW_RIG_DIR`: set by the rig, and lets the PC guard pass
- **Test command** (from the repo root), which must pass with no warnings:

  ```
  python3 -W error -m unittest discover -s auto_clock/tests -t auto_clock -v
  ```

  The rig suite must also keep passing:

  ```
  python3 -W error -m unittest discover -s Simulator/pc_rig/tests -t Simulator/pc_rig -v
  ```

  `-W error` turns `ResourceWarning` into a failure, so always close files and subprocess pipes.

## Decisions beyond the spec (rulings for the ledger)

- **`settings.json` layout** is fixed in Task 1. The rig defaults are copied exactly from `Simulator/pc_rig/hardware.json`: `steps_per_turn` 47087.1 and 45641.8, and mark widths 600 and 400 (the widths stay in the rig only). Positions are floats so that a fractional `steps_per_turn` works.
- **`marks.json`** has the form `{"minute": <int>, "hour": <int>, "saved": <unix time>}`.
- **Homing runs one hand at a time**: minute first, then hour. Fast moves and tracking pulse both hands together.
- **`time_zone`** in `settings.json` (`"Europe/London"`) is applied with `os.environ["TZ"]` plus `time.tzset()` where `tzset` exists. On Windows the system time zone is used, and a log line says so.
- **The rig seeds `marks.json`** from the simulated disc positions at session start, so `rig.py clockd` runs without `set-reference`. `--no-clock-reference` turns the seeding off, which is used for spec scenario 4.
- **The rig gains a `--date YYYY-MM-DD` option** for the daylight-saving scenarios.
- **`install.sh` moves the old desktop icon** to `/home/pi/MJW_Clock_old_icon/`, as the updated spec section 10 says.
- **`waiting (DST)`** means the hour hand's decision is `wait` with `ahead_minutes > 5`.
- **`gap_warn_steps` is 200** for both hands. That is about 15 s of minute hand and about 3 min of hour hand.

## Review Focus

1. **A long move goes silent.** Homing or a fast move can take about 95 s. During it, the panel must not show "not running", and Stop must still work. Covered by `test_status_fresh_and_stop_honoured_during_long_move` (Task 4).
2. **Real GPIO on the PC.** Importing `clockd` or `measure`, or running either on x86 without the rig, must never touch the real `RPi.GPIO`. Covered by `test_import_does_not_load_rpi` (Tasks 3 and 7) and `test_guard_refuses_non_arm_without_rig` (Task 2).
3. **Two programs on the same pins.** After install, the old icon must be off the desktop (moved, not deleted), and any old autostart must be reported. Covered by `test_old_icon_moved_not_deleted` and `test_reports_old_autostart` (Task 8).
4. **A broken or hand-edited `marks.json`** (truncated, a string, or an index out of range) must be treated as "no reference". It must never cause a crash loop. Covered by `test_load_marks_rejects_bad_values` (Task 2) and `test_bad_marks_file_means_needs_reference` (Task 4).
5. **The time jumps back by more than the wait limit** (an NTP correction, or the rig's set-time). The hour hand must go the long way round at the fast pace, not freeze for hours. Covered by `test_decide_long_way_when_far_ahead` (Task 1) and `test_time_jump_back_two_hours_fast_forwards` (Task 4).

---

### Task 1: Pure position logic and settings file

**Files:**
- Create: `auto_clock/clocklogic.py`, `auto_clock/settings.json`, `auto_clock/tests/__init__.py` (empty), `auto_clock/tests/test_clocklogic.py`, `auto_clock/tests/test_py37.py`
- Modify: `.gitignore` (add the line `auto_clock/state/`)

**Interfaces:**
- Produces, in `clocklogic.py`:
  - `MINUTES_PER_TURN = {"minute": 60, "hour": 720}`
  - `HandSettings = namedtuple("HandSettings", "name step dir enable switch steps_per_turn marks_per_turn home_offset_steps wait_limit_minutes release_limit_steps")`
  - `Settings = namedtuple("Settings", "time_zone trust_system_clock enable_level forward_level fast_delay catchup_seconds gap_warn_steps home_margin_steps retry_seconds sync_poll_seconds hands")`. Here `hands` is `{"minute": HandSettings, "hour": HandSettings}`, and the levels are the strings `"LOW"` / `"HIGH"`.
  - `Decision = namedtuple("Decision", "action steps ahead_minutes")`, where `action` is one of `"none"`, `"wait"`, `"step"`.
  - `hand_fraction(name, tm) -> float`. `tm` is anything with `tm_hour`, `tm_min` and `tm_sec`.
  - `target_pos(hand, fraction) -> float`
  - `decide(hand, pos, target) -> Decision`
  - `steps_per_second(hand) -> float`
  - `needs_fast(hand, steps, catchup_seconds) -> bool`
  - `mark_spacing(hand) -> float`
  - `nearest_mark(hand, pos) -> (int, float)`, returning the index and the signed gap.
  - `mark_at_start(hand, was_low, saved) -> int or None`
  - `reference_mark(hand, value) -> int`. `value` is hour 1–12 for the hour hand, or minute 0–59 for the minute hand.
  - `shown_time(minute_hand, minute_pos, hour_hand, hour_pos) -> "HH:MM"`, with the hour from 01 to 12.
  - `spread(counts) -> list of tuples`. `counts` is a dict from name to steps; each slice lists the names that step in it.

**`settings.json`** (exact content):

```json
{
  "time_zone": "Europe/London",
  "trust_system_clock": false,
  "enable_level": "LOW",
  "forward_level": "HIGH",
  "fast_delay": 0.001,
  "catchup_seconds": 5,
  "gap_warn_steps": 200,
  "home_margin_steps": 1000,
  "retry_seconds": 300,
  "sync_poll_seconds": 10,
  "hands": {
    "minute": {"step": 31, "dir": 40, "enable": 29, "switch": 32,
               "steps_per_turn": 47087.1, "marks_per_turn": 1, "home_offset_steps": 0,
               "wait_limit_minutes": 5, "release_limit_steps": 2000},
    "hour":   {"step": 37, "dir": 33, "enable": 35, "switch": 22,
               "steps_per_turn": 45641.8, "marks_per_turn": 12, "home_offset_steps": 0,
               "wait_limit_minutes": 65, "release_limit_steps": 1000}
  }
}
```

**Formulas** (spec section 5):

- `fraction` is `(m + s/60)/60` for the minute hand and `((h % 12)*60 + m + s/60)/720` for the hour hand.
- `target_pos = round((home_offset_steps + fraction*turn) % turn) % turn`
- `decide`:
  - `behind = (target - pos) % turn`, `steps = int(round(behind))`, `ahead = turn - behind`
  - `ahead_minutes = ahead / turn * MINUTES_PER_TURN[name]`
  - If `steps == 0`, or `round(behind) == round(turn)`, the result is `none`.
  - Else, if `ahead_minutes <= wait_limit_minutes`, the result is `wait`.
  - Else the result is `step` with `steps`.
- `steps_per_second = turn / (MINUTES_PER_TURN[name] * 60)`
- `needs_fast` is `steps > catchup_seconds * steps_per_second`.
- `nearest_mark`:
  - `j = int(round(pos / spacing)) % marks`
  - the gap is `pos - j*spacing`, wrapped into `[-turn/2, turn/2)`.
- `mark_at_start`:
  - when `marks_per_turn == 1`, the result is 0;
  - when `saved is None`, the result is None;
  - when `was_low`, the result is `saved`;
  - otherwise it is `(saved + 1) % marks`.
- `reference_mark = int(round(((offset + f*turn) % turn) / spacing)) % marks`. Here `f = (value % 12)*60/720` for the hour hand, or `value/60` for the minute hand.
- `spread`: `N = max(counts)`. Slice `i` (0..N-1) includes a name with count `n` when `floor((i+1)*n/N) > floor(i*n/N)`. When N is 0, the result is an empty list.

- [ ] **Step 1: Write the failing tests** in `test_clocklogic.py`. The helper `_hand(name, turn, marks, offset=0)` builds a `HandSettings` with wait limits of 5 and 65.
  - `test_targets_at_known_times`:
    - with turn 3600 and marks 1, the minute target at 00:15:00 is 900.0 and at 00:59:59 is 3599.0;
    - with turn 43200, the hour target at 15:30:00 is 12600.0 and at 12:00:00 is 0.0.
  - `test_target_wraps_and_offset`:
    - offset 100: minute target at 00:59:59 is `(100 + 3599) % 3600 == 99.0`;
    - turn 47087.1: no target is ever `>= turn`. Check every second of one hour.
  - `test_decide_step_wait_none`:
    - minute turn 3600: pos 900, target 960 gives `step`, 60;
    - pos 960, target 900 gives `wait`, `ahead_minutes == 1.0`;
    - pos 900, target 900 gives `none`.
  - `test_decide_wait_limit_edges`:
    - hour turn 43200 (60 steps per minute): ahead by `65*60` steps gives `wait`;
    - ahead by `65*60 + 60` steps gives `step` with `43200 - 3960`.
  - `test_decide_long_way_when_far_ahead`: hour hand ahead by 120 min gives `step`, `steps == 43200 - 7200`.
  - `test_needs_fast`: minute turn 3600 (1 step per second), catchup 5: 5 steps gives False, 6 gives True.
  - `test_nearest_mark_and_gap`:
    - hour turn 43200, marks 12: pos 3610 gives `(1, 10.0)`;
    - pos 43190 gives `(0, -10.0)`.
  - `test_mark_at_start`:
    - marks 12: `(True, 4)` gives 4, `(False, 4)` gives 5, `(False, 11)` gives 0, and `saved=None` gives None;
    - marks 1: always 0, even with `saved=None`.
  - `test_reference_mark`: hour turn 43200, marks 12, offset 0: hour 12 gives 0, hour 3 gives 3, hour 11 gives 11.
  - `test_shown_time`: minute pos 900 (turn 3600) and hour pos 3600*3 + 900 (turn 43200) give `"03:15"`; both at 0 give `"12:00"`.
  - `test_spread`:
    - `spread({"minute": 13, "hour": 1})` has length 13; `"minute"` appears 13 times and `"hour"` exactly once;
    - `spread({})` and `spread({"minute": 0})` give `[]`.
  - `test_dst_spring_forward_and_fall_back`. Skip it if `time` has no `tzset`. Set `TZ=Europe/London` and call `tzset()`, restoring both in `tearDown`. Epochs come from `calendar.timegm` of UTC times.
    - **Spring forward:** the local time at 2027-03-28 00:59:00Z (00:59 GMT) and at 01:00:00Z (02:00 BST). Hour hand turn 43200: `decide(pos=target(00:59), target(02:00))` gives `step` with 61*60 steps.
    - **Fall back:** the local time at 2027-10-31 00:59:00Z (01:59 BST) and at 01:00:00Z (01:00 GMT). `decide` gives `wait`, `ahead_minutes` 59.0 ± 0.01.
- [ ] **Step 2: Write `test_py37.py`.**
  - It walks the `.py` files in `auto_clock/` (skipping `state` and `__pycache__`) and checks each one with `ast.parse(..., feature_version=(3, 7))`.
  - It applies the `NEWER_THAN_37` and `FORBIDDEN` regex lists. Import them from `Simulator/pc_rig/tests/test_py37.py` by putting `Simulator/pc_rig` on `sys.path` first and then running `from tests.test_py37 import NEWER_THAN_37, FORBIDDEN`. That second step is what the rig needs.
  - Skip this test file itself when scanning.
- [ ] **Step 3:** Run the test command. Expected: FAIL (`ModuleNotFoundError: clocklogic`).
- [ ] **Step 4:** Implement `clocklogic.py` with the formulas above. No I/O, and no imports beyond `collections`, `math` and `time`. Write `settings.json` and the `.gitignore` line.
- [ ] **Step 5:** Run the test command. Expected: all pass.

### Task 2: Shared file and system helpers (`clockio.py`)

**Files:**
- Create: `auto_clock/clockio.py`, `auto_clock/tests/test_clockio.py`

**Interfaces:**
- Consumes: `clocklogic.Settings`, `clocklogic.HandSettings`.
- Produces, in `clockio.py`:
  - **Constants:**
    - `HERE`, the `auto_clock` folder;
    - `SETTINGS_PATH`;
    - `DEFAULT_RUN_DIR = "/run/mjw-clock"`;
    - file names `STATUS_FILE = "status.json"`, `COMMAND_FILE = "command.json"`, `LOCK_FILE = "lock"`, `MARKS_FILE = "marks.json"`;
    - `COMMANDS = ("resync", "stop", "start", "set-reference")`;
    - `STALE_S = 10`.
  - **Folders:** `run_dir() -> str` and `state_dir() -> str`. They read the environment variables, falling back to the defaults; `state_dir`'s default is `HERE/state`.
  - **JSON files:**
    - `write_json_atomic(path, data, durable=False)`: writes a temporary file in the same folder, then `os.replace`. When `durable` is true, it also flushes and `fsync`s the file, and `fsync`s the folder where `os.O_DIRECTORY` exists.
    - `read_json(path) -> object or None`: None when the file is missing, unreadable or not valid JSON.
  - **Status:** `write_status(rdir, status: dict)`, `read_status(rdir) -> dict or None`, and `status_age(status, now) -> float or None`. The age is None when there is no status or no numeric `updated`.
  - **Commands:**
    - `send_command(rdir, cmd, **fields) -> str`, the path written. It raises `ValueError` for an unknown command, and `OSError` when `rdir` does not exist (it never creates the folder). It adds `"sent": time.time()`.
    - `take_command(rdir) -> (dict or None, str or None)`: reads the file and always deletes it.
      - No file gives `(None, None)`.
      - A valid command gives `(cmd, None)`.
      - Anything else gives `(None, reason)`: broken JSON, not an object, an unknown `cmd`, or `set-reference` without `hour` or `minute`. Another invalid case is `hour` that is not an int in 1..12, or `minute` that is not an int in 0..59. `bool` does not count as an int.
  - **Saved mark reference:**
    - `load_marks(sdir, settings) -> {"minute": int or None, "hour": int or None}`. Each value must be an int (not a bool) in `range(marks_per_turn)`; otherwise it is None.
    - `save_marks(sdir, marks)`: durable. It adds `"saved"` and creates `sdir` if needed.
  - **Lock:** `class AlreadyRunning(Exception)` and `acquire_lock(rdir) -> open file`.
    - Uses `fcntl.flock(LOCK_EX | LOCK_NB)`.
    - On Windows, uses `msvcrt.locking(LK_NBLCK, 1)`.
    - Raises `AlreadyRunning` when the lock is held. The caller keeps the file open.
  - **Settings:** `load_settings(path=SETTINGS_PATH) -> Settings`. It raises `ValueError("settings.json: <reason>")` for:
    - a missing or unreadable file, or invalid JSON;
    - a missing key;
    - pins that are not ints;
    - `steps_per_turn` that is not a finite number above 0;
    - `marks_per_turn` that is not an int of at least 1;
    - `fast_delay`, `catchup_seconds`, `retry_seconds` or `sync_poll_seconds` that are not above 0;
    - levels other than `"LOW"` / `"HIGH"`.
  - **Time sync:** `time_synced(trust, env=os.environ, run=subprocess.run) -> bool`.
    - If `env["MJW_CLOCK_TIME_SYNC"]` is `"assume"`, the result is True; if `"never"`, False. Any other value is ignored.
    - If `trust` is set, the result is True.
    - Otherwise it calls `run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"], capture_output=True, text=True, timeout=10)`. Return code 0 means `stdout.strip() == "yes"`.
    - If that return code is not 0, it falls back to `run(["timedatectl", "status"], ...)`. The result is True when a line containing `synchronized:` ends in `yes`.
    - `OSError` and `subprocess.TimeoutExpired` give False.
  - **PC guard:** `gpio_guard(env=os.environ, machine=None) -> str or None`. `machine` defaults to `platform.machine()`. The result is None (allowed) when `MJW_RIG_DIR` is in `env`, or when `machine.lower()` starts with `arm` or `aarch64`. Otherwise it returns the message `"this drives real motors; on a PC run it through Simulator/pc_rig/rig.py"`.

- [ ] **Step 1: Write the failing tests** in `test_clockio.py`. Use `tempfile.TemporaryDirectory`, and close every file.
  - `test_dirs_from_env_and_defaults`: patch `os.environ`.
  - `test_write_json_atomic_leaves_no_tmp`: after writing, the folder holds only the target file. `durable=True` works too.
  - `test_read_json_missing_and_broken_give_none`.
  - `test_status_roundtrip_and_age`: `updated` = 100, now = 112 gives 12.0; a missing status gives None.
  - `test_send_command_needs_existing_dir`: raises `OSError`. Unknown command raises `ValueError`.
  - `test_take_command_valid_and_deletes`.
  - `test_take_command_rejects_and_deletes`: broken JSON, `[]`, `{"cmd": "dance"}`, `set-reference` with no fields, `hour` 0, `hour` 13, `hour` `"3"`, `hour` `True`, `minute` 60. Each one gives `(None, <non-empty reason>)`, and the file is gone afterwards.
  - `test_load_marks_rejects_bad_values`:
    - `{"minute": 0, "hour": 12}` with hour marks 12 gives hour None;
    - `"hour": "3"` gives None;
    - `"hour": -1` gives None;
    - a truncated file gives both None;
    - a valid `{"minute": 0, "hour": 4}` round-trips through `save_marks`.
  - `test_lock_second_acquire_raises`: two `acquire_lock` calls on the same folder in one process. The second raises `AlreadyRunning`. This works with `flock` because each call opens a new file description. Close both afterwards.
  - `test_load_settings_valid_file`: the real `settings.json` gives `hands["hour"].marks_per_turn == 12`.
  - `test_load_settings_errors`: write broken copies (no `hands`, `steps_per_turn` 0, `marks_per_turn` 0, `enable_level` `"low"`, invalid JSON). Each raises `ValueError` starting with `"settings.json:"`.
  - `test_time_synced_paths`. Use a fake `run` that returns `SimpleNamespace(returncode=..., stdout=...)`:
    - `show` → `"yes\n"` gives True;
    - `show` → `"no\n"` gives False;
    - `show` with rc 1, then `status` containing `"System clock synchronized: yes"`, gives True;
    - `OSError` gives False;
    - the environment value `assume` gives True without calling `run`;
    - `never` gives False even with `trust=True`;
    - `trust=True` gives True without calling `run`.
  - `test_guard_refuses_non_arm_without_rig`:
    - `machine="x86_64"`, empty env: the message is returned;
    - `machine="x86_64"` with `MJW_RIG_DIR`: None;
    - `machine="armv7l"` and `"aarch64"`: None.
- [ ] **Step 2:** Run the test command. Expected: the new tests fail with `ModuleNotFoundError: clockio`.
- [ ] **Step 3:** Implement `clockio.py`.
- [ ] **Step 4:** Run the test command. Expected: all pass.

### Task 3: GPIO driver, homing and edge detection (`clockd.py`, part 1)

**Files:**
- Create: `auto_clock/clockd.py` (driver part only), `auto_clock/tests/fakehw.py`, `auto_clock/tests/test_driver.py`

**Interfaces:**
- Consumes: `clocklogic` (all), `clockio.load_settings`.
- Produces, in `clockd.py`:
  - `class HomingError(Exception)`.
  - `class Hand`:
    - attributes `.hs` (`HandSettings`), `.pos` (float or None), `.last_check` (dict or None), and `.prev_low` (bool, the last switch reading);
    - method `switch_low() -> bool`.
  - `class Driver(gpio, clock, settings, on_edge)`:
    - `.hands`, a dict with keys `"minute"` and `"hour"` holding `Hand` objects;
    - `setup()`: BOARD mode, warnings off, pins set up, motors disabled, DIR forward;
    - `enable(name, on)` and `disable_all()`;
    - `step(names, forward=True, hold=None)`: one pulse on every named hand at once. Set DIR for each; set STEP HIGH on all; `clock.sleep(fast_delay)`; STEP LOW; `clock.sleep(hold if hold is not None else fast_delay)`. Then, for each hand: if `pos` is not None, move `pos` by ±1 modulo the turn. Read the switch. If the step was **forward** and `prev_low` was False and the switch is now LOW, call `on_edge(hand)`. Store `prev_low`.
    - `home(name, tick) -> was_low`. Implements spec section 7, homing steps 1 and 2:
      1. Set `pos = None`, then read `was_low`.
      2. While the switch is LOW, step backward. Raise `HomingError("<name> switch stuck")` after `release_limit_steps`.
      3. Step forward until `on_edge` fires for this hand. Raise `HomingError("<name> switch not found")` after `steps_per_turn + home_margin_steps` steps.
      4. Call `tick()` after every step.

      `home()` does not set `pos`; the caller does.
    - `run_steps(counts, tick, seconds=None)`:
      - `seconds=None` means fast. Each round pulses every hand that still has steps left, until all are done.
      - Otherwise, follow `clocklogic.spread(counts)`, pulsing the slice's hands with `hold = max(fast_delay, seconds/len(slices) - fast_delay)`.
      - Call `tick()` after every pulse.
    - `cleanup()`: disable both motors, then `gpio.cleanup()`. Exceptions from a GPIO that is already cleaned up are swallowed.
  - **Module rule:** `clockd.py` must not import `RPi` at module level.
- Produces, in `tests/fakehw.py` (also used by Task 4):
  - `class FakeClock(start, localtime_fn=time.gmtime, until=None)`:
    - `.time()` and `.localtime(secs=None)`;
    - `.sleep(s)` advances time, runs any due `at` hooks, and raises `FakeClock.Done` once the time passes `until`;
    - `.at(t, fn)` runs `fn()` once, when the time first reaches `t`;
    - `.shift(dt)` moves the time by `dt` seconds.
  - `class FakeDisc(step, dir, enable, switch, steps_per_turn, marks, mark_width, pos=0.0)`.
  - `class FakeGPIO(discs)`:
    - the constants `BOARD OUT IN HIGH=1 LOW=0`;
    - `setmode setwarnings setup output input cleanup`;
    - a rising edge on a step pin moves its disc ±1, by the DIR pin (HIGH is forward), but only while its enable pin is LOW;
    - `input(switch)` returns 0 when `pos % (turn/marks) < mark_width`, otherwise 1;
    - it records `.cleaned` and `.enabled(pin) -> bool`.
  - `make_settings(**overrides) -> Settings`: the real `settings.json` with replaced fields; hand fields are given as `hour={...}`.
  - `make_gpio(settings, minute_pos=0.0, hour_pos=0.0, minute_width=600, hour_width=400, minute_turn=None, hour_turn=None) -> FakeGPIO`. The real turn defaults to the settings value; giving a different one lets tests create a gap.

- [ ] **Step 1: Write the failing tests** in `test_driver.py`, using `fakehw`:
  - `test_import_does_not_load_rpi`: in a subprocess (`sys.executable -c`, with `auto_clock` as cwd), `import clockd` followed by `'RPi' in sys.modules` prints `False`.
  - `test_home_from_high_finds_next_edge`: the minute disc starts at 1000.0, which is off the mark. After `home("minute", tick)`, `disc.pos % 47087.1 < 1`, the switch reads LOW, and `was_low` is False.
  - `test_home_from_low_backs_off_first`: the hour disc starts at 50 (inside mark 0, width 400). `home` returns True, the disc ends at the leading edge of mark 0 (`pos % spacing < 1`), and at least one backward step happened.
  - `test_home_switch_not_found`: hour width 0. Raises `HomingError` with the text `"hour switch not found"`.
  - `test_home_switch_stuck`: hour width larger than the spacing, so the switch is always LOW. Raises `"hour switch stuck"`.
  - `test_edges_only_forward_and_pos_wraps`: set `pos = turn - 1`. One forward step gives `pos == 0.0` modulo the turn. A backward step across a mark does not call `on_edge`.
  - `test_run_steps_fast_moves_both`: `{"minute": 500, "hour": 20}` moves the discs by exactly 500 and 20 steps.
  - `test_run_steps_tracking_spread_over_seconds`: `{"minute": 13, "hour": 1}` with `seconds=1.0` advances the `FakeClock` by between 0.95 and 1.1 s. Both discs move by the right number of steps.
  - `test_cleanup_disables_and_cleans`.
- [ ] **Step 2:** Run the test command. Expected: FAIL (`clockd` missing).
- [ ] **Step 3:** Implement `fakehw.py`, then `Hand` and `Driver` in `clockd.py`.
- [ ] **Step 4:** Run the test command. Expected: all pass.

### Task 4: Service state machine and `main()` (`clockd.py`, part 2)

**Files:**
- Modify: `auto_clock/clockd.py`
- Create: `auto_clock/tests/test_clockd.py`

**Interfaces:**
- Consumes: Task 3's `Driver`, `HomingError` and fakes; `clockio` (everything); `clocklogic.decide`, `needs_fast`, `target_pos`, `hand_fraction`, `nearest_mark`, `mark_at_start`, `reference_mark` and `shown_time`.
- Produces, in `clockd.py`:
  - the state constants (the exact strings from Global Constraints) and `EXIT_OK = 0`, `EXIT_SETTINGS = 2`, `EXIT_RUNNING = 3`;
  - `class Command(Exception)`, with the attribute `.cmd` (dict);
  - `class Clockd(settings, gpio, clock, rdir, sdir, synced, log=print)`, where `synced` is a callable with no arguments that returns a bool:
    - `.state`, `.message`, `.driver`;
    - `run()`: loops for ever, and only exceptions end it;
    - `tick()`;
  - `main(argv=None) -> int`.

**Behaviour:**

- **`tick()`** works at most once per second of `clock.time()`, except that the first call always works. Each time it:
  - writes the status: `state`, `message`, `updated`, `shown` (None while either `pos` is None), `local_time` (`"%H:%M:%S"`), `last_check` (`{"minute": ..., "hour": ...}`), `gap_warn_steps` and `pid`;
  - calls `take_command`. A reason is logged as `command ignored: <reason>`.
    - `stop`, `start` and `resync` raise `Command`.
    - `set-reference` raises `Command` only while the state is `needs reference`. In any other state it logs `set-reference refused: state is <state>`.
- **`run()` sequence:**
  1. **Time sync**, only while it has not yet been seen: state `waiting for time sync`. Wait `sync_poll_seconds` between checks, sleeping in pieces of 0.25 s or less and calling `tick()` between pieces.
  2. **Homing**: state `homing`. Home the minute hand, then the hour hand. Enable each hand for its homing; both are disabled afterwards. For each hand, take `k = mark_at_start(hs, was_low, load_marks(...)[name])`. When `k` is not None, set `pos = k*spacing`. Once both hands are homed, save the known indexes with `save_marks` (spec section 7: every edge found is saved).
  3. **Reference**: if any `k` is None, the state becomes `needs reference` with the motors off. Wait (ticking) for a `Command` with `cmd == "set-reference"`.
     - For each hand without a reference, the command must carry the matching field (`hour` or `minute`). Otherwise log `set-reference needs --hour/--minute` and keep waiting.
     - Then set `pos = reference_mark(...) * spacing`, and save the marks.
  4. **Moving to time**: enable both hands, state `moving to time`. Repeat: `decide` for both hands; if any `step` decision `needs_fast`, run `run_steps(counts, tick)` at the fast pace; until no fast step remains.
  5. **Running**: both hands stay enabled. Each loop:
     - make the decisions;
     - if any step needs the fast pace, `run_steps(fast)`;
     - else if there are any steps, `run_steps(counts, tick, seconds=1.0)`;
     - else sleep 1.0 s in pieces, calling `tick()`.

     The state is `waiting (DST)` while the hour hand's decision is `wait` with `ahead_minutes > 5`. Otherwise it is `running`.
- **`on_edge(hand)`** (passed to `Driver`):
  - It does nothing while `hand.pos` is None (during homing). Note that the `Driver` has already detected the edge.
  - Otherwise: `j, gap = nearest_mark(...)`; set `pos = j*spacing`; set `last_check = {"time": clock.time(), "gap_steps": int(round(gap))}`; save the marks with `j` for this hand, keeping the other hand's saved value.
  - Log `warning: <name> switch check <gap> steps off` when `abs(gap) > gap_warn_steps`.
- **Exceptions:**
  - `Command` `stop` (from anywhere): disable all, state `stopped`. Wait (ticking) for `start` or `resync`, then go back to homing. Time sync is not checked again once it has been seen.
  - `Command` `start` or `resync`: go back to homing.
  - `HomingError` `e`: disable all, state `error`, message `str(e)`. Wait `retry_seconds` (ticking; `resync` or `start` retries at once, `stop` goes to stopped), then go back to homing.
- **`main()`:**
  1. Call `gpio_guard()`. On refusal, print the message to stderr and return 2.
  2. `load_settings()`. On `ValueError`, print it; if the run folder can be created, write a status of `state` `error` with that message; return 2.
  3. Apply the `time_zone`.
  4. Create the run folder with `os.makedirs(exist_ok=True)`.
  5. `acquire_lock`. On `AlreadyRunning`, print `clockd: already running` and return 3.
  6. `import RPi.GPIO as GPIO`, then make SIGTERM raise `KeyboardInterrupt`.
  7. Build `Clockd(..., synced=lambda: time_synced(settings.trust_system_clock))`.
  8. Wrap `run()` in `try`. `KeyboardInterrupt` returns 0. Any other exception: log the traceback, then re-raise. A `finally` block always runs `driver.cleanup()` and closes the lock.

The tests drive `Clockd` directly with `FakeGPIO` and `FakeClock(until=...)`, catch `FakeClock.Done`, then inspect the discs and the status files. Helpers convert a disc position into a reading: minutes = `pos / turn * MINUTES_PER_TURN`.

- [ ] **Step 1: Write the failing tests** in `test_clockd.py`. Use temporary run and state folders, `synced=lambda: True` unless stated, and UTC `FakeClock` unless stated.
  - `test_cold_start_reaches_time`:
    - marks saved as `{"minute": 0, "hour": 2}`; the hour disc starts between marks 2 and 3 (pos at 2.5 × spacing); the minute disc starts at 1000;
    - the clock starts 15:20:00 UTC, with `until` = start + 300 s;
    - result: the hour reading equals the clock's final local time ± 1 min (modulo 12 h), the minute reading matches it ± 0.2 min, and the state is `running`.
  - `test_needs_reference_then_set_reference`:
    - no `marks.json`: the state reaches `needs reference` and both motors are disabled;
    - put a `set-reference` command for the hour the hand is parked at (computed from the disc position) in the run folder;
    - the state goes on to `running` with correct hands, and `marks.json` holds the hour index.
  - `test_bad_marks_file_means_needs_reference`: `marks.json` contains `{"hour": "x"}`. The state reaches `needs reference`, with no exception.
  - `test_set_reference_refused_while_running`: once `running`, send `set-reference --hour 3`. A log line contains `refused`, and the hands stay correct.
  - `test_waits_for_time_sync`:
    - `synced` returns False for the first 25 s of clock time, then True;
    - the state is `waiting for time sync` at 20 s (from the status file), and neither disc has moved;
    - the clock then reaches `running`.
  - `test_never_synced_never_moves`: `synced` always False; at the end, both discs are still at their start positions.
  - `test_switch_check_corrects_gap`:
    - the real minute disc turn is 47087.1 + 150 (a 150-step slip per turn);
    - after one simulated hour of running, `last_check["minute"]["gap_steps"]` is within -160..-140 or 140..160, and the reading stays within ±0.3 min.
  - `test_large_gap_logs_warning`: as above, with a slip of 400 steps; a log line contains `warning: minute switch check`.
  - `test_stop_and_start`:
    - while `running`, send `stop`: `stopped`, both motors disabled, and the discs do not move for 60 s;
    - then send `start`: `homing` happens again, and the state reaches `running`.
  - `test_status_fresh_and_stop_honoured_during_long_move`:
    - start with the hour hand needing about 11 hours of travel, which is a fast move of over 30 s of clock time. For example: saved hour 3, the hour disc between marks 3 and 4 (so it homes to 4:00), and a clock time of 02:50 UTC (70 min ahead, so it goes the long way);
    - record every status write: the largest gap between `updated` values while in `moving to time` is at most 1.5 s;
    - a `stop` written 10 s into the move (with `FakeClock.at`) leads to `stopped` within 1.5 s of clock time.
  - `test_homing_error_retries`:
    - hour width 0: the state is `error`, and the message contains `hour switch not found`;
    - after `retry_seconds` (use a settings override of 30), homing starts again: the log shows a second homing attempt;
    - a `resync` sent during the wait retries at once.
  - `test_time_jump_back_two_hours_fast_forwards`:
    - once running at 15:00, `FakeClock.shift(-7200)`;
    - within 120 s of clock time, the hour reading is 13:00 ± 1 min, reached by moving forward (the disc's total travel is above 9 hours' worth), and the state is not `waiting (DST)`.
  - `test_dst_fall_back_waits_then_runs`: skip when `tzset` is missing.
    - `TZ=Europe/London`, with `localtime_fn=time.localtime`;
    - start at 2027-10-31 00:50:00Z (01:50 BST) and run until 02:10:00Z (02:10 GMT). The hand waits from 01:00 GMT to 02:00 GMT;
    - the status shows `waiting (DST)` at some point, the end state is `running`, and the hour reading is 02:10 ± 1 min.
  - `test_dst_spring_forward_catches_up`: skip when `tzset` is missing. Start at 2027-03-28 00:50:00Z and run until 01:10:00Z (02:10 BST). The hour reading is 02:10 ± 1 min.
  - `test_main_exit_codes`, with `main` run in a subprocess and `MJW_CLOCK_RUN_DIR` / `MJW_CLOCK_STATE_DIR` pointing at temporary folders:
    - the guard (no `MJW_RIG_DIR`, x86) returns 2, and stderr contains `rig.py`. Skip this when `platform.machine()` is ARM.
    - With `MJW_RIG_DIR` set, an invalid settings file returns 2. For this, add a hidden `--settings PATH` argument to `main`.
    - A held lock returns 3: the test holds `acquire_lock` on the run folder and passes `--settings` pointing at a valid copy.

    None of these subprocess cases reaches the `RPi` import, because all of them stop at the guard, the settings check or the lock.
- [ ] **Step 2:** Run the test command. Expected: the new tests fail.
- [ ] **Step 3:** Implement `Clockd` and `main()` in `clockd.py`.
- [ ] **Step 4:** Run the test command. Expected: all pass, with the whole `auto_clock` suite taking under 60 s. If it is slower, use a coarser `FakeClock` (it already skips real sleeping); do not weaken the assertions.

### Task 5: Maintenance tool (`clockctl.py`)

**Files:**
- Create: `auto_clock/clockctl.py`, `auto_clock/tests/test_clockctl.py`

**Interfaces:**
- Consumes: `clockio.run_dir`, `read_status`, `status_age`, `send_command`, `STALE_S`, `COMMAND_FILE`.
- Produces: `main(argv=None, out=sys.stdout, wait_s=10.0) -> int`. It has the subcommands `status`, `resync`, `stop`, `start` and `set-reference [--hour H] [--minute M]`.
  - **Exit codes:** 0 for OK, 1 when the service is not running (no folder, or a stale or missing status), and 2 for bad arguments. Bad arguments include an hour outside 1–12, a minute outside 0–59, or `set-reference` with neither option.
  - **`status`** prints the lines `state: ...`, `message: ...`, `hands: HH:MM`, `pi time: HH:MM:SS`, `last check minute: ...`, `last check hour: ...` and `updated: N s ago`. It exits 1 with `clock service not running` when the status is stale.
  - **Command subcommands** need a fresh status. Otherwise they print `clock service not running (<run dir>)` and exit 1. They send the command, then poll every 0.2 s for up to `wait_s` for `command.json` to disappear. They print `sent: <cmd>; picked up by the service` or `sent: <cmd>; not picked up yet`, and exit 0 in both cases.

- [ ] **Step 1: Write the failing tests:**
  - `test_status_prints_fields`;
  - `test_status_stale_exit_1`;
  - `test_command_when_not_running_exit_1`;
  - `test_command_picked_up`: a helper thread deletes `command.json` after 0.3 s; the output contains `picked up`;
  - `test_command_not_picked_up`: `wait_s=0.5`;
  - `test_set_reference_validation_exit_2`: no options, `--hour 0`, `--hour 13`, `--minute 60`;
  - `test_set_reference_writes_fields`: the `--hour 3` command file holds `{"cmd": "set-reference", "hour": 3}`.

  Use a temporary run folder through `MJW_CLOCK_RUN_DIR`. Write the status with `updated = time.time()`.
- [ ] **Step 2:** Run the test command. Expected: FAIL.
- [ ] **Step 3:** Implement with `argparse`. Argparse's own exit 2 is fine for unknown subcommands.
- [ ] **Step 4:** Run the test command. Expected: all pass.

### Task 6: Shop panel (`panel.py`)

**Files:**
- Create: `auto_clock/panel.py`, `auto_clock/tests/test_panel.py`

**Interfaces:**
- Consumes: `clockio.run_dir`, `read_status`, `status_age`, `send_command`, `STALE_S`.
- Produces:
  - `View = namedtuple("View", "text color shown check button running")`;
  - `COLORS = {"ok": "#1e7a34", "busy": "#b26a00", "off": "#666666", "bad": "#b00020"}`;
  - `describe(status, now) -> View`;
  - `main() -> int`, which builds the window and imports customtkinter inside.

**`describe` rules:**

- **Stale or missing status:** text `Clock service not running`, color `bad`, `shown` `"--:--"`, `check` `""`, button `"Stop"`, `running` False.
- **Text by state:**

  | State | Text | Color |
  |---|---|---|
  | `running` | `Running` | `ok` |
  | `waiting (DST)` | `Waiting for the clocks to go back (daylight saving)` | `ok` |
  | `waiting for time sync` | `Waiting for the internet time` | `busy` |
  | `homing` | `Finding the hand positions` | `busy` |
  | `moving to time` | `Moving the hands to the current time` | `busy` |
  | `starting` | `Starting` | `busy` |
  | `stopped` | `Stopped` | `off` |
  | `needs reference` | `Needs setting up: call the installer` | `bad` |
  | `error` | `Problem: <message>` | `bad` |

- **`check`:**
  - when neither hand has a check: `Last switch check: none yet`;
  - otherwise use the latest check by time: `Last switch check: OK` when `abs(gap) <= gap_warn_steps`, else `Last switch check: <hand> hand <gap> steps off`.
- **`button`** is `Start` when the state is `stopped`, otherwise `Stop`. **`running`** is True whenever the status is fresh.

**Window:**

- A 480×360 window titled `MJW Clock`.
- A large status label (22 pt, bold), the time shown (40 pt), the check label (12 pt), and the buttons **Re-sync** and **Stop/Start** (both disabled while `running` is False).
- `root.after(1000, refresh)` keeps it updated.
- Buttons call `send_command(run_dir(), "resync" | "stop" | "start")`. On `OSError`, the status label shows `Could not reach the clock service`.

- [ ] **Step 1: Write the failing tests:**
  - `test_not_running_when_missing_or_stale`: `None`, and age 11 s;
  - one subtest per state in the table, checking the text and color;
  - `test_error_shows_message`;
  - `test_check_text_none_ok_and_off`: latest-by-time is used, and gap 250 with warn 200 gives `hour hand 250 steps off`;
  - `test_button_label`;
  - `test_import_does_not_load_customtkinter_or_rpi`: run in a subprocess.
- [ ] **Step 2:** Run the test command. Expected: FAIL.
- [ ] **Step 3:** Implement `panel.py`.
- [ ] **Step 4:** Run the test command. Expected: all pass.

### Task 7: Pi survey and measurement tools (`probe.sh`, `measure.py`)

**Files:**
- Create: `auto_clock/probe.sh`, `auto_clock/measure.py`, `auto_clock/tests/test_measure.py`, `auto_clock/tests/test_probe.py`

**Interfaces:**
- Consumes: `clockd.Driver`, `clockio.gpio_guard`, `acquire_lock`, `run_dir`, `read_status`, `status_age`, `STALE_S`, `load_settings`.
- Produces:
  - `measure.analyse_edges(events, marks=None) -> dict`. `events` is a list of `(step_index, "down" | "up")`. The result has the keys:
    - `leading` (the step indexes of the "down" events) and `widths` (the steps from each "down" to the next "up");
    - `spacing_mean`, `spacing_min`, `spacing_max` (from consecutive leading edges; None when there are fewer than 2);
    - `count`;
    - `steps_per_turn` (`spacing_mean * marks` when `marks` is given, else None).
  - `measure.main(argv=None) -> int`, with these subcommands:
    - `edges --hand minute|hour --steps N [--out FILE]`: fast forward steps, recording every switch change. It prints the `analyse_edges` summary as JSON and writes the events as CSV when `--out` is given. It also prints the average real seconds per step, measured with `time.monotonic()`.
    - `jog --hand H`: homes to the next leading edge, then loops reading a number of steps from stdin and stepping forward. An empty line ends it. It prints the running total, which is the `home_offset_steps` candidate.

    `main` refuses to run, exiting 2, when the guard fails, or when the status in the run folder is fresh (`clockd service is running; stop it first: sudo systemctl stop mjw-clock`). It also takes the lock.
  - **`probe.sh [OUT_DIR]`** is read-only. It writes `probe-<hostname>-<YYYYmmdd-HHMMSS>.txt` to `OUT_DIR` (default: the current folder) and prints the path. The sections, each headed `== <name> ==`, are:

    | Section | Commands |
    |---|---|
    | `git` | `git -C <repo> status`, `git -C <repo> log -3 --oneline` |
    | `autostart` | `crontab -l`, `/etc/crontab`, `/etc/cron.d/*`, `/etc/rc.local`, `~/.config/autostart/*`, `~/.config/lxsession/LXDE-pi/autostart`, `~/.config/wayfire.ini` and `~/.config/labwc/autostart` (when present), and the systemd units that match `clock` |
    | `time` | `timedatectl`, `timedatectl show -p NTPSynchronized --value` |
    | `system` | `python3 --version`, `/etc/os-release`, `uname -a`, `cat /proc/device-tree/model` |
    | `python packages` | `python3 -c 'import customtkinter, RPi.GPIO; ...versions'` |
    | `network` | `hostname -I` |
    | `gpio access` | `id`, `ls -l /dev/gpiomem*` |

    Each command is run as `cmd 2>&1 || echo "(failed: $?)"`. There is no `sudo` anywhere; for the root crontab, the file prints the line `(run: sudo crontab -l)`. The script exits 0.

- [ ] **Step 1: Write the failing tests:**
  - `test_analyse_edges`: events `[(100,"down"),(700,"up"),(3904,"down"),(4304,"up"),(7708,"down")]` with `marks=12` give `leading == [100, 3904, 7708]`, `widths == [600, 400]`, `spacing_mean == 3804.0` and `steps_per_turn == 45648.0`. Fewer than 2 leading edges give spacing None.
  - `test_import_does_not_load_rpi`: run in a subprocess.
  - `test_main_refuses_when_service_fresh`: set `MJW_RIG_DIR` so the guard passes, and write a fresh status in a temporary run folder. The exit code is 2 and the message contains `systemctl stop`.
  - `test_probe_syntax_and_run`: `bash -n probe.sh` returns 0. Running `bash probe.sh <tmpdir>` returns 0 and writes one file containing `== git ==`, `== time ==` and `== autostart ==`. Running it on this PC is safe because it is read-only.
- [ ] **Step 2:** Run the test command. Expected: FAIL.
- [ ] **Step 3:** Implement both. `measure.main` imports `RPi.GPIO` only after the guard and the checks.
- [ ] **Step 4:** Run the test command. Expected: all pass.

### Task 8: Service unit, installer and README

**Files:**
- Create: `auto_clock/mjw-clock.service` (as in spec section 10, verbatim), `auto_clock/mjw-clock-panel.desktop`, `auto_clock/install.sh`, `auto_clock/README.md`, `auto_clock/tests/test_install.py`

**Interfaces:**
- **`mjw-clock-panel.desktop`:** `Type=Application`, `Name=MJW Clock`, `Exec=python3 /home/pi/MJW_Clock/auto_clock/panel.py`, `Icon=preferences-system-time`, `Terminal=false`.
- **`install.sh`:**
  - **Variables:**
    - `ROOT="${MJW_INSTALL_ROOT:-}"`, which tests set;
    - `USER_NAME="${SUDO_USER:-pi}"`;
    - `USER_HOME="${MJW_INSTALL_HOME:-/home/$USER_NAME}"`;
    - `APP_DIR`, the absolute folder of the script.
  - **Root check:** when `ROOT` is empty and `EUID` is not 0, it prints `run with sudo` and exits 1.
  - **Steps:**
    1. Write the unit to `$ROOT/etc/systemd/system/mjw-clock.service`, with `/home/pi/MJW_Clock/auto_clock` replaced by `$APP_DIR` and `User=pi` replaced by `User=$USER_NAME`.
    2. When `ROOT` is empty, run `systemctl daemon-reload` and `systemctl enable --now mjw-clock`. Otherwise print `skipped: systemctl`.
    3. Write the panel entry, with its `Exec` path replaced by `$APP_DIR`, to `$USER_HOME/.config/autostart/mjw-clock-panel.desktop` and `$USER_HOME/Desktop/MJW_Clock.desktop`. Make both executable, and owned by `$USER_NAME` when `ROOT` is empty.
    4. If `$USER_HOME/Desktop/MJW_Clock_Control.desktop` exists, move it into `$USER_HOME/MJW_Clock_old_icon/` (create the folder) and print where it went.
    5. Report old autostarts. Print `== possible old clock autostart (not changed) ==`, then:
       - each line matching `clock9|UserInterface|launch_clock_ui` in `crontab -l -u $USER_NAME` (skipped in test mode), `$ROOT/etc/rc.local`, `$USER_HOME/.config/autostart/*` (except the new entry) and `$USER_HOME/.config/lxsession/LXDE-pi/autostart`;
       - systemd units matching `clock`, except `mjw-clock` (skipped in test mode).

       When none are found, it prints `none found`.
- **`README.md`** sections:
  1. What it does
  2. Files
  3. Install on the Pi: the order from spec section 12, "On the Pi", including `MJW_CLOCK_RUN_DIR=/tmp/mjw-clock` for a foreground run
  4. Daily use (the panel)
  5. Maintenance: `clockctl.py` commands, `set-reference` and when to run it again, and `journalctl -u mjw-clock`
  6. Settings: every key in `settings.json` and how to measure it with `measure.py`
  7. Fallback to the old clock: the commands, and how to move the old icon back
  8. Testing on a PC: the test command, and `rig.py clockd` / `rig.py auto` from Task 9
  9. Troubleshooting: one row per state in the panel table

- [ ] **Step 1: Write the failing tests** in `test_install.py`. Each runs `bash install.sh` with `MJW_INSTALL_ROOT=<tmp>` and `MJW_INSTALL_HOME=<tmp>/home/pi`:
  - `test_install_writes_unit_with_paths`: the unit exists, contains `ExecStart=/usr/bin/python3 <APP_DIR>/clockd.py` and `RuntimeDirectory=mjw-clock`, and the output contains `skipped: systemctl`.
  - `test_install_writes_panel_entries`: both `.desktop` files exist, are executable, and contain `<APP_DIR>/panel.py`.
  - `test_old_icon_moved_not_deleted`: the old icon has been moved to `MJW_Clock_old_icon/` with the same content, and is gone from the Desktop.
  - `test_reports_old_autostart`: `<tmp>/etc/rc.local` contains `python3 /home/pi/MJW_Clock/Functioning scripts/clock9.py &`. The output contains that line under the report heading, and `rc.local` is unchanged.
  - `test_reports_none_found`.
  - `test_refuses_without_sudo`: no `MJW_INSTALL_ROOT`, and the test is skipped when running as root. The exit code is 1 with `run with sudo`.
  - `test_unit_matches_spec`: the text of `auto_clock/mjw-clock.service` equals the first fenced code block after the line `**\`mjw-clock.service\`:**` in the spec, compared after stripping.
- [ ] **Step 2:** Run the test command. Expected: FAIL.
- [ ] **Step 3:** Implement the three files and the README.
- [ ] **Step 4:** Run the test command. Expected: all pass. Also run `bash -n auto_clock/install.sh`, which must return 0.

### Task 9: PC rig integration and end-to-end scenarios

**Files:**
- Modify: `Simulator/pc_rig/rig.py`, `Simulator/pc_rig/README.md`, `Simulator/pc_rig/tests/test_rig.py`
- Create: `Simulator/pc_rig/tests/test_auto_clock.py`

**Interfaces:**
- Consumes: the `clockd.py` CLI and status file (Task 4), `clockctl.py` (Task 5), the `marks.json` format, and the rig APIs `Session.create`, `Session.motor(name)["pos"]`, `Supervisor.launch`, `stop`, `stop_all`, `start_epoch(text, today)` and `rigcore.Hardware.load`.
- **Produces, in `rig.py`:**
  - `SCRIPTS` gains `"clockd": "auto_clock/clockd.py"` and `"autopanel": "auto_clock/panel.py"`.
  - `clock_dirs(session_dir) -> (run_dir, state_dir)`, which are `<session>/clock/run` and `<session>/clock/state`.
  - `Supervisor.launch` adds `MJW_CLOCK_RUN_DIR` and `MJW_CLOCK_STATE_DIR` from `clock_dirs` (always), and `env.setdefault("MJW_CLOCK_TIME_SYNC", "assume")`.
  - `seed_clock_reference(session, state_dir) -> dict`. For the rig motors `"min"` and `"hr"`, mapped to `"minute"` and `"hour"`, it calculates `index = int(pos // (steps_per_turn / marks)) % marks` and saves it in the `marks.json` format, with `saved` set to `time.time()`. It returns the dict.
  - **CLI additions:**
    - the pseudo-script `auto`: launches `clockd`, then `autopanel`, with the same customtkinter check as `panel`;
    - `--date YYYY-MM-DD`, passed to `start_epoch` as the date;
    - `--no-clock-reference`.

    When `clockd` or `auto` starts, `main` seeds the reference unless that flag is given, and prints `clockctl: MJW_CLOCK_RUN_DIR=<run dir> python3 auto_clock/clockctl.py status`.
  - **Help text:** the script list in `--help` names `clockd`, `autopanel` and `auto`.
  - **README note:** `clockd` always uses the `settings.json` `time_zone`, so on a PC in another time zone its hands differ from the rig page's Pi time by the zone difference.

- [ ] **Step 1: Write the failing unit tests** in `test_rig.py`:
  - `test_clock_scripts_known`: `_script_key("clockd")` and `_script_key("autopanel")` work.
  - `test_launch_sets_clock_env`: launch a tiny script that prints `os.environ` to a file. The three variables are present, and an exported `MJW_CLOCK_TIME_SYNC=never` survives.
  - `test_seed_clock_reference`: the hour disc at 2.5 × spacing gives `{"minute": 0, "hour": 2}` in the file.
  - `test_date_option`: `build_parser().parse_known_args(["--date", "2027-10-31"])`. `main` refuses `--date 2027-13-01` with exit 2.
- [ ] **Step 2: Write the failing end-to-end tests** in `test_auto_clock.py`.
  - **Setup:** `Session.create` in a temporary folder at speed 300, with `Supervisor(quiet=True)`. Launch `auto_clock/clockd.py`. Poll `<run>/status.json` in real time with a timeout of 90 s per wait. Read the hands from `session.motor("min"/"hr")["pos"]`.
  - **Cleanup:** `stop_all` in `tearDown`.
  - **Speed:** keep each test under about 30 s real time. Mark the slow ones with `@unittest.skipUnless(os.environ.get("MJW_E2E", "1") == "1", ...)` so they can be turned off.
  - **Tests:**
    - `test_cold_start_reaches_time`: start 15:20, hands 12:00, seeded reference. The state reaches `running`, and the hands are within 1 min of the Pi time.
    - `test_restart_recovers`: after `running`, stop the process with `Supervisor.stop` and launch again. The state reaches `running` again, the hands are correct, and there is no `needs reference`.
    - `test_no_reference_then_set_reference`: not seeded. The state reaches `needs reference`. Run `clockctl.py set-reference --hour <parked hour>` as a subprocess with `MJW_CLOCK_RUN_DIR` set. The state reaches `running`.
    - `test_never_synced`: `MJW_CLOCK_TIME_SYNC=never` in `os.environ` for the launch. After 60 s of simulated time, the state is `waiting for time sync` and the `"total"` of both motors is 0.
    - `test_jammed_hour_switch`: a `hardware.json` copy with hour `mark_width` 0. The state is `error` and the message contains `hour switch not found`.
    - `test_second_clockd_exits_3`: a second launch's Popen returns 3 within 10 s real time.
    - **Daylight-saving tests.** These are skipped when `time` has no `tzset`. The test sets `TZ=Europe/London` and calls `tzset()` in its own process (restored in `tearDown`); `clockd` applies the `settings.json` `time_zone` by itself. The start epochs come from `calendar.timegm`. Use speed 600.
    - `test_dst_fall_back`: start at 2027-10-30 23:50:00Z (00:50 BST) and run 140 simulated minutes, to 02:10 GMT. The status showed `waiting (DST)` at some point, and the final hour reading is the Pi local time ± 1 min.
    - `test_dst_spring_forward`: start at 2027-03-28 00:50:00Z (00:50 GMT) and run 80 simulated minutes, to 03:10 BST. The hour reading is the Pi local time ± 1 min.
- [ ] **Step 3:** Run the rig suite. Expected: the new tests fail.
- [ ] **Step 4:** Implement the `rig.py` changes. Add a `README.md` section, "Automatic clock (auto_clock)", covering:
  - `rig.py clockd`, `rig.py auto`, `--date`, `--no-clock-reference` and the `clockctl` line;
  - a manual checklist: the panel's Re-sync, Stop and Start; the panel showing "not running" after Stop in the rig page; a kill from the page leading to a relaunch.
- [ ] **Step 5:** Run both suites. Expected: all pass. Also check `rig.py --help`.
- [ ] **Step 6: Manual smoke check.** Run `python3 Simulator/pc_rig/rig.py auto --no-browser --speed 60` on a virtual display (`xvfb-run`):
  - the status reaches `running`;
  - `clockctl.py status` prints `state: running`;
  - Ctrl+C stops both.

  Record the output in the task report.

---

## After all tasks

The controller appends a section to `HANDOFF.md` covering:
- what was built;
- the test counts;
- what is still unverified (the Pi, Windows);
- the order for the Pi day, pointing at `auto_clock/README.md`.

Nothing is committed until Ludovico says so.
