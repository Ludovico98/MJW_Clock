# PC test rig: status report

**Date:** 27 Nov 2026, about 17:00
**Status:** paused by Ludovico after Task 2 of 7. Nothing in `Simulator/pc_rig/` can run a clock script yet.

The rig lets the real clock scripts (`clock9.py`, the control panel, `skiphour.py`, `sethour.py`, `setmin.py`) run unmodified on a Windows or Linux PC against a simulated clock, and shows them on a live local page.

- Design: [`docs/superpowers/specs/2026-11-27-pc-test-rig-design.md`](../specs/2026-11-27-pc-test-rig-design.md)
- Plan (7 tasks): [`docs/superpowers/plans/2026-11-27-pc-test-rig.md`](../plans/2026-11-27-pc-test-rig.md)

Where this report and the plan disagree, this report wins: it records decisions made during the build.

---

## 1. Done

| Plan task | Files | Tests | Review |
|---|---|---|---|
| **1. Shared session core** | `Simulator/pc_rig/rigcore.py`, `hardware.json`, `tests/test_core.py`, `tests/__init__.py`, `.gitignore` | 18 | Reviewed. Three Important findings fixed, re-review clean. |
| **2. Simulated time** | `Simulator/pc_rig/simtime.py`, `tests/test_simtime.py`, `tests/support.py` | 13 | **Not reviewed.** The review was stopped before it finished. |

The whole suite passes: 31 tests, about 1 s, on Windows with Python 3.15.2. Task 1 was also run on Linux (WSL Ubuntu, Python 3.14).

```
python -m unittest discover -s Simulator/pc_rig/tests -t Simulator/pc_rig -v
```

What exists now:

- **`rigcore.py`:** one memory-mapped session file shared by every process.
  - The clock mapping: simulated time = `V0 + speed × (rnow − R0)`, with a sequence counter.
  - GPIO pins (BOARD 1–40).
  - The two motors and discs, with their switch marks and edge counters.
  - A reserved table of 32 process slots. Task 3 adds the methods for it.
  - A cross-process lock: a named mutex on Windows, `fcntl.flock` on Linux.
- **`simtime.py`:**
  - `install(session, on_lost=None, on_call=None)` and `uninstall()`. They patch `time.time`, `time_ns`, `localtime`, `gmtime`, `strftime`, `ctime`, `asctime` and `sleep`.
  - Sleeps are deadline-based per thread, with 0.5 simulated seconds of slack. A gap over 2.0 simulated seconds counts as idle.
  - Speed 0 means paused, and time jumps keep the remaining sleep.

Built earlier the same day, and also in this push: `Simulator/mjw-clock-sim.html`, a browser page that replays a JavaScript copy of `clock9.py`'s logic. It does not run the real script.

## 2. Decisions made during the build

These override the plan text where they differ.

1. **One level per GPIO pin.** As on real hardware, pulses from two scripts on one STEP pin merge. `test_two_processes_step_same_motor` asserts `2000 <= pos <= 4000` and `pos == total`.
2. **Hands to disc position uses `math.ceil`.** A hand set exactly on a mark lands on it. With rounding, 1:00 left the hour disc 0.5 steps short of its mark.
3. **`rnow()` uses a clock that is the same in every process:** `QueryPerformanceCounter` through ctypes on Windows, `time.monotonic()` elsewhere. The plan's wall-clock offset check was dropped. Here the wall clock drifts about 29 ppm against QPC, which gave false offsets after about 28 minutes.
4. **Some reads take the session lock:** `pin_state`, `read_switch`/`switch_low`, `motor()` and `edges()`.
   - Why: `struct.pack_into` fills a record with zeros before writing it, and a reader without the lock saw those zeros.
   - The clock's sequence counter starts at 2 and is written by slice assignment, so it is never read as 0.
   - **Rule for new code:** any field written with `pack_into` must be read under the lock.
5. **Windows mutex name:** taken from a random session id stored in the state header, not from a path hash. `%TEMP%` can be a short 8.3 path, so a path hash could give two names for one folder.
6. **`floating_enable`:** both `"disabled"` (the default) and `"enabled"` are honoured.
7. **Test hardware:** the tests use a fixed in-test config from `tests/support.py`. Only `test_default_hardware_matches_clock9` reads the shipped `hardware.json`, and it checks pins only, so the tests survive real measurements going into `hardware.json`.
8. **`.gitignore`** has `Simulator/pc_rig/run/` and `__pycache__/`.
9. **For Task 3:**
   - `test_homing_loop_stops_on_mark` expects `pos == math.ceil(turn)` (47088), not `round(turn)`.
   - Tests that need "another process" claim a second slot and call `Session` methods directly.
10. **For Task 5 and Task 6, the `/api/state` contract:**
    ```
    {v, speed, requested, paused, now_r,
     motors: {min|hr: {pos, total, dir, enabled, switch_low, steps_per_turn, marks, mark_width, last_step_age, writer}},
     procs: [each Session.slots() entry + alive, heartbeat_age, cb_age],
     labels: {pin: label}}
    ```
    Ages are in real seconds.
11. **For Task 5, stopping processes:**
    - Processes the rig started can be killed through their `Popen` handle.
    - A bare PID (a script the control panel started) is signalled only while its slot heartbeat is under 2 s old.
    - Never use `os.kill(pid, 0)`. On Windows it kills the process.
12. **For Task 7:** `HANDOFF.md` and `README.md` only get appended to.

## 3. Minor findings from the Task 1 review, not fixed yet

Fix these during the final review:

- `set_time` uses the raw `v`. Convert it once with `v = float(v)`.
- NaN and inf are accepted by `set_speed`, `set_requested_speed` and the hands. Infinite hands raise in `_init_state` after the mmap and mutex already exist, and nothing closes them.
- The layout `assert`s disappear under `python -O`, and the struct sizes are not tied to the `*_SIZE` constants.
- `_check_slot` accepts a slot that is not an `int`. A float slot fails inside `pack_into` after the pin record has already been zeroed.
- Two `Session` handles for the same session in one thread deadlock on Linux, because flock counts each open separately. Nothing does this today.
- On Linux, `test_two_processes_step_same_motor` catches a missing lock through torn records, so a lock regression could occasionally pass.

## 4. Left to do

1. **Review Task 2** against plan Task 2 and the spec's "Time" section. The review that was started was stopped. Areas to check:
   - Per-thread deadline state.
   - Speed change, pause and `jump_total` handling.
   - The 0.5 s and 2.0 s lost-time thresholds.
   - Explicit-argument calls (`localtime(secs)`, `strftime(fmt, t)`) staying real.
   - `install`/`uninstall` restoring the originals.
   - Busy-wait CPU use.

   The implementer noted two things. Waits shorter than 2 ms of real time busy-spin by design. The idle-gap test has a loose margin.
2. **Task 3:** the fake `RPi.GPIO` (`fakes/RPi/`) plus the process API in `rigcore` (slots, `ProcLog`, `LogTail`, `ProcessContext`).
3. **Task 4:** `rigrun.py`, which runs a script under the rig. It rewrites the `python3` command, copies print output to the log, and turns Stop into Ctrl+C. Its tests include an end-to-end run of the real `clock9.py`.
4. **Task 5:** `rig.py`: supervisor, speed limiter, HTTP API on 127.0.0.1:8777 and the command line.
5. **Task 6:** `web/live.html`, the live page.
6. **Task 7:**
   - Write `Simulator/pc_rig/README.md` and the Python 3.7 syntax test.
   - Install `customtkinter` on the PC. It is not installed there, and Tk 9.0 with it is untested.
   - Check the control panel by hand.
   - Add a short note to HANDOFF.md.
7. **Final whole-branch review,** then one round of fixes, including the minor findings in section 3.
8. **Commit and push.**

## 5. How to pick this up

- Read `HANDOFF.md`, this report, the spec, then the plan from Task 3 on.
- With Claude Code and the superpowers plugin:
  1. Start `superpowers:subagent-driven-development` on the plan.
  2. Review Task 2 first.
  3. Then build Tasks 3–7, carrying section 2 into each task's brief.
- The build so far used no commits and no worktree, because another session had staged changes in this repo. That reason no longer applies once this push lands.
- Environment:
  - Windows PC: `python` is 3.15.2 at `C:\Python315`, and `python3` is the Microsoft Store shortcut.
  - Linux test machine: run `sudo apt install python3-tk`, then install `customtkinter` in a virtual environment.
- Rules from HANDOFF.md still apply:
  - Never edit `Functioning scripts/` or `Ludo Test Script/` for the rig.
  - Keep `clock9.py` working.
  - Commit or push only when Ludovico asks.
