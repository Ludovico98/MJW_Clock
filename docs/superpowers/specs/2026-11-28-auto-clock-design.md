# Automatic MJW Clock: Design

**Date:** 28 November 2026
**Status:** design approved in conversation, section by section. This spec is waiting for review.
**Owner:** Ludovico Bitti

## 1. Goal

Nobody should need to touch the software. The clock runs 24/7. It finds the current time and the hand positions by itself, recovers on its own after a power cut or a crash, and follows daylight saving.

Success means all of these are true:

- After power returns, the hands show the correct local time within a few minutes, with nobody touching the Pi. The only precondition is that the Pi's time is synced.
- The hands show the correct time around the clock. There is no overnight park.
- On both daylight-saving nights the hands end up correct without anyone doing anything.
- The shop panel has no time inputs. It shows status and offers **Re-sync**, **Stop** and **Start**.
- The old `clock9.py` setup stays available as a fallback until the new one is proven on the hardware.

## 2. Decisions taken in conversation

| Decision | Reason |
|---|---|
| Approach A: a new background service (`clockd.py`) is the only program that drives the motors. The panel only talks to it. | It is the only option that recovers with nobody present. It also makes a double start impossible. |
| The overnight park is removed. | The user wants the correct time shown 24/7. |
| The hands track the wall clock, instead of running at a fixed speed with corrections. | The old approach drifts and needs `minRatio ±1` tuning. Tracking cannot drift. |
| Daylight saving falls out of reading local time; there is no special code. | Fewer edge cases. The rule "behind: step, a little ahead: wait" covers both changes. |
| The hands never run backwards. | The existing code and hardware only ever drive forward in normal running. |
| The service waits for time sync before it moves anything. | The Pi 4 has no battery-backed clock, so its time after a power cut is wrong until it syncs. |
| Status and commands are exchanged through files in `/run/mjw-clock/`. | This is simple, easy to test in the rig, and uses RAM, so the SD card does not wear. |
| Stop is not saved. A reboot always comes back running. | It matches the no-interaction goal. |
| Nothing in `Functioning scripts/` or `Ludo Test Script/` is changed. | Section 6 of HANDOFF requires that `clock9.py` and the old panel stay working as the fallback. |

## 3. Out of scope

- Running the hands backwards.
- Network control: no web page, remote API or phone app on the Pi.
- Fitting a battery-backed clock module. That is a hardware decision; section 8 only supports it if one is fitted.
- Fixing bugs in `clock9.py` or the old panel. They stay as the fallback, as they are.

## 4. Files

All new files go in a new folder, `auto_clock/`, at the repository root.

| File | Role |
|---|---|
| `auto_clock/clocklogic.py` | Pure logic with no GPIO and no file I/O: target positions, the step-or-wait rule, mark checks. |
| `auto_clock/clockio.py` | Shared file and system helpers used by the service, the panel, `clockctl.py` and `measure.py`: folders, settings loading, status and command files, saved mark reference, lock, time-sync check, the PC guard. |
| `auto_clock/clockd.py` | The service: the GPIO loop, homing, the state machine. |
| `auto_clock/settings.json` | Pins, step counts, switch marks, offsets, speeds, time zone, thresholds. Every hardware number lives here. |
| `auto_clock/panel.py` | The new shop panel (customtkinter). It reads status and writes commands. It never touches GPIO. |
| `auto_clock/clockctl.py` | Maintenance tool for SSH use: `status`, `resync`, `stop`, `start`, `set-reference`. It only writes commands and reads status; it never touches GPIO. |
| `auto_clock/probe.sh` | Read-only Pi survey. It answers HANDOFF questions 2–7 and saves the output to a file. |
| `auto_clock/measure.py` | Measurement script for the Pi: steps per turn, marks per turn, mark widths, step timing. |
| `auto_clock/mjw-clock.service` | systemd unit. |
| `auto_clock/mjw-clock-panel.desktop` | Desktop autostart entry, also used as the desktop icon, for the new panel. |
| `auto_clock/install.sh` | Installs the service and the panel entries on the Pi, and reports any old clock autostart. |
| `auto_clock/README.md` | How it works, install, fallback, troubleshooting. |
| `auto_clock/tests/` | Unit tests (`unittest`, no third-party packages). |

The PC rig (`Simulator/pc_rig/`) gets small additions so it can run `clockd.py` and `panel.py` (section 12).

**Python 3.7 compatibility.** Every file must run on Python 3.7, which the Pi may still have. That rules out `zoneinfo`, the walrus operator, `dict | dict` and the like.

**Time functions.** The code uses only `time.time()`, `time.localtime()` and `time.sleep()`, never `datetime.now()`. The PC rig simulates time by patching the `time` module, and `datetime.now()` would bypass that patch.

## 5. Position model

Each hand (minute and hour) is handled the same way, using these settings:

- `steps_per_turn`: motor steps for one full turn of the hand. The minute hand turns once an hour; the hour hand once every 12 hours.
- `marks_per_turn`: how many times the home switch closes per turn. The rig's current assumption is 1 for the minute disc and 12 for the hour disc. This is measured on the Pi.
- `home_offset_steps`: steps from the leading edge of reference mark 0 to the point where the hand points exactly at 12. Default 0, measured on the Pi.

**Position** is a step count `pos` in `[0, steps_per_turn)`. 0 is the leading edge of reference mark 0, which is the first step at which the switch reads LOW while moving forward. Mark `j` is at `j × steps_per_turn / marks_per_turn`. This assumes the marks are evenly spaced; the Pi measurement checks that.

**Target position** for a local time `h:m:s`:

```
minute_fraction = (m + s/60) / 60
hour_fraction   = ((h mod 12) × 60 + m + s/60) / 720
target = (home_offset_steps + fraction × steps_per_turn) mod steps_per_turn, rounded to a whole step
```

**Shown time** (for status) is the inverse calculation from `pos`.

## 6. Main loop and the step-or-wait rule

The loop runs about once per second:

1. Read local time and compute both targets.
2. For each hand, work out `behind = (target − pos) mod steps_per_turn`, which is the forward distance to the target.
3. Decide for each hand:
   - If `behind == 0`, do nothing.
   - If the hand is **ahead** by a small amount, it **waits**. "Ahead" means `steps_per_turn − behind` is no more than `wait_limit`. Settings: `wait_limit` is 65 minutes' worth for the hour hand and 5 minutes' worth for the minute hand.
   - Otherwise it steps forward `behind` steps.
4. Step pace:
   - A normal tracking gap (up to `catchup_threshold`, a few seconds' worth) is spread evenly across the next second, so the motion looks continuous. That is about 13 steps a second for the minute hand.
   - A larger gap is covered at the fast pace (`fast_delay`, default 0.001 s per half-step, as in `clock_controller.py`).
5. The motors stay enabled while running, as in `clock9.py`, so they hold position.

**Daylight saving** works through the same rule:

- **Spring forward:** the hour target jumps 60 minutes ahead. The hour hand is then behind and catches up at the fast pace, which takes seconds.
- **Fall back:** the hour target drops 60 minutes. The hour hand is then 60 minutes ahead, which is within `wait_limit`, so it waits until time catches up.
- The minute hand is not affected by either change.

**After an outage** (and at any start), the gap is usually large, so the hands cover it at the fast pace.

**At start the hands do not wait long.** Homing always stops on the *next* mark, so after any start the hour hand can be up to an hour ahead.

- On the **first decision after homing**, a hand that is more than 2 minutes ahead goes the long way round at the fast pace (up to about 90 s), instead of waiting up to an hour with the wrong hour showing.
- A hand at most 2 minutes ahead waits.
- Later decisions follow the normal rule. A lead left by switch checks during the trip, which happens when a disc's real turn differs a little from `steps_per_turn`, is waited out. It never sends the hand round again.

Waiting for long only happens in `running`: for the autumn clock change and for small overshoots.

## 7. Homing, switch checks and the mark reference

The service polls the switches after every step. It uses no interrupts, so there are no threads and no bounce timers. A **leading edge** is a change from HIGH to LOW while moving forward.

**Homing at start** (boot, crash restart, Re-sync, Start), for each hand:

1. If the switch already reads LOW, step **backwards** until it reads HIGH. Give up after `release_limit` steps; this is the same idea as `clock_controller.py`.
2. Step forward until the leading edge. Give up after one full turn plus a margin.
3. The edge is mark `k` (see below), so set `pos = k × steps_per_turn / marks_per_turn`.

**Which mark was found:**

- If `marks_per_turn == 1`, it is always mark 0.
- If `marks_per_turn > 1` (the expected case for the hour disc), the edge alone cannot tell which hour it is. The service then uses a **saved mark reference**:
  - Every time a leading edge is detected, while homing or running, the service immediately saves that mark's index to `state/marks.json`. The save is atomic, with `fsync`. That is about one write an hour per hand, which is fine for the SD card.
  - At start, if the switch was LOW (step 1 ran), the hand is inside the saved mark, so `k = saved`.
  - If the switch was HIGH, the hand is between the saved mark and the next one, so `k = (saved + 1) mod marks_per_turn`.
  - If there is no saved reference (a fresh install), homing still runs, so the hand stops on the leading edge of a mark. The service then goes to the `needs reference` state with the motors off.
- **`set-reference`** is a one-time step at install, and again only if someone turns the hands by hand.
  - While the service is in `needs reference`, the person installing it looks at the hour hand, which is parked on a mark. They run `clockctl.py set-reference --hour H`, where H (1–12) is the hour it points at. For a minute disc with several marks, `--minute M` is used too.
  - `clockctl.py` sends this as a command (`{"cmd": "set-reference", "hour": H}`). The service converts H to a mark index using the position model, saves it, and continues to `moving to time`.
  - It is used over SSH. It is not on the shop panel.
  - The command is refused, and logged, in any state other than `needs reference`.

**Switch check while running.** At every leading edge, the service:

- finds the nearest mark `j` to `pos`;
- sets `gap = pos − mark_j`;
- sets `pos = mark_j` and saves `j`.

The last gap and its time go into the status. If `|gap|` is more than `gap_warn_steps`, the event is logged as a warning and shown in the panel. Small slips are corrected on every pass: hourly for the minute hand, hourly for an hour disc with 12 marks.

## 8. Startup sequence and states

`starting` → `waiting for time sync` → `homing` → (`needs reference`) → `moving to time` → `running`

There are also `waiting (DST)` and `stopped`, and `error: <message>`, which can follow any state.

- **`waiting (DST)`** is shown while the hour hand waits more than 5 minutes because it is ahead.
- **Time sync.** The service runs `timedatectl show -p NTPSynchronized --value` and waits for `yes`, checking every 10 s. It waits for ever, with no guessing. If that command is missing (old systemd), it parses `System clock synchronized: yes` from `timedatectl status` instead.
- **Clock module.** If `settings.json` has `"trust_system_clock": true` (to be used only with a battery-backed clock module fitted), the service skips the sync wait.
- **For the rig and tests,** the environment variable `MJW_CLOCK_TIME_SYNC` can be set to `assume` (treat as synced) or `never` (never synced), and this overrides the check.
- After sync, the time is checked only at startup. Losing sync later does not stop the clock, because the system clock stays accurate for days.

## 9. Status, commands and the panel

**Folders.** Defaults:

- runtime: `/run/mjw-clock/`, created by systemd as `RuntimeDirectory`, so it disappears when the service stops;
- saved state (the mark reference): `auto_clock/state/`, which is git-ignored. It is the same folder whether the service or a foreground run is using it.

Both can be overridden with `MJW_CLOCK_RUN_DIR` and `MJW_CLOCK_STATE_DIR`:

- the rig and the tests use this;
- a foreground run on the Pi needs `MJW_CLOCK_RUN_DIR=/tmp/mjw-clock`, because `/run/mjw-clock` only exists under systemd.

`panel.py` and `clockctl.py` resolve the runtime folder the same way.

**`status.json`** is written about once a second, as a temporary file and then a rename. It contains:

- `state` and `message`;
- `updated` (a Unix time);
- `shown` ("HH:MM" from the hand positions) and `local_time`;
- `last_check` for each hand: `{"time": ..., "gap_steps": ...}`;
- `pid`.

**`command.json`** is written by the panel or `clockctl.py`:

- the format is `{"cmd": "resync" | "stop" | "start" | "set-reference", "sent": <time>}`, plus `hour` / `minute` for `set-reference` (section 7);
- the service picks it up at its next loop and deletes it;
- unknown or broken commands are logged and deleted.

**Command behaviour:**

- `stop` disables both motors and sets `stopped`.
- `start` and `resync` both run the full startup from homing. This is because a stopped, disabled motor may have slipped.

**Lock.** `clockd.py` and `measure.py` take an exclusive `flock` on `/run/lock/mjw-clock.lock` (`MJW_CLOCK_LOCK` overrides it, for the rig and tests). The lock does not follow the runtime folder, so a foreground run and the service lock each other out. A second copy of `clockd.py` exits with code 3 and a clear message.

**Saving the reference while homing.** The service saves each hand's mark the moment homing finds it. If a closed switch was backed off, it also saves the mark behind the hand at the moment the switch opens. A homing interrupted at any step (Re-sync, SIGTERM, a power cut) then still works out the right mark.

**Panel (`panel.py`):**

- A large status line, the shown time, and the last switch check ("OK" or "N steps off").
- Buttons: **Re-sync**, and **Stop** / **Start** (one button whose label changes).
- If `status.json` is missing or older than 10 s, the panel shows **"Clock service not running"** in red.
- It polls once a second. It never imports `RPi.GPIO`, so it is safe to run anywhere.
- It opens at desktop login through autostart. Closing it does not affect the clock.

## 10. Service and install

**`mjw-clock.service`:**

```
[Unit]
Description=MJW clock
StartLimitIntervalSec=0

[Service]
User=pi
Group=gpio
WorkingDirectory=/home/pi/MJW_Clock/auto_clock
ExecStart=/usr/bin/python3 /home/pi/MJW_Clock/auto_clock/clockd.py
Restart=always
RestartSec=5
RuntimeDirectory=mjw-clock
KillSignal=SIGTERM
TimeoutStopSec=10

[Install]
WantedBy=multi-user.target
```

On SIGTERM, the service disables both motors, calls `GPIO.cleanup()` and exits 0. The logs go to the journal (`journalctl -u mjw-clock`).

**`install.sh`** (run with `sudo` on the Pi):

0. **Refuses while a clock program is running** (`clock9.py`, `skiphour.py`, `sethour.py`, `setmin.py`, the old panel, `clockd.py`, `measure.py`), because it would drive the same motors. A running `mjw-clock` service is stopped first and started again in step 2, so an update takes effect.
1. Looks for any old clock autostart and **lists** what it finds. It checks crontabs, `rc.local`, `/etc/cron.d`, `/etc/xdg/autostart`, the LXDE, labwc and wayfire autostart files, `~/.config/autostart`, `~/.bashrc`, `~/.profile` and other systemd units. It removes nothing; those are disabled by hand together on the Pi.
2. Copies the unit to `/etc/systemd/system/`, then runs `daemon-reload`, `enable` and `restart`. On a fresh install with a multi-mark disc, the service homes and waits in `needs reference` until `clockctl.py set-reference` is run.
3. Installs the panel autostart entry and the desktop icon for user `pi`.

**Fallback to the old clock:** run `sudo systemctl disable --now mjw-clock`, then use the old desktop icon or `clock9.py`. `install.sh` moves the old desktop icon off the desktop into `/home/pi/MJW_Clock_old_icon/`, so staff cannot start `clock9.py` next to the service by accident. It does not delete the icon; the README explains how to put it back.

## 11. Error handling

| Situation | Behaviour |
|---|---|
| Power cut at any moment | The next start homes again. The saved mark reference is at most one hand-movement old, and each write is atomic. |
| No time sync | `waiting for time sync`; the hands do not move. |
| Switch not found within one turn plus a margin | `error: minute/hour switch not found`, motors off, homing retried every 5 min. |
| Switch stuck LOW (release limit reached) | Same as above, with the message `switch stuck`. |
| Large gap at a switch check | Warning logged and shown in the panel; position corrected to the nearest mark. |
| No saved mark reference (multi-mark disc) | Homes, then `needs reference` with the motors off, until `clockctl.py set-reference`. |
| Crash or uncaught exception | Logged, motors disabled in a `finally` block; systemd restarts the service after 5 s. |
| Second copy started | Exits with code 3; the running copy is unaffected. |
| `settings.json` missing or invalid | `error` with the reason, exit code 2. systemd keeps retrying, and the problem shows in the journal. |

## 12. Testing

**Unit tests** (`auto_clock/tests/`, run on the PC):

- target positions at chosen times, wrap at 12:00 and on the hour, `home_offset_steps`;
- the step-or-wait rule at the edges of `wait_limit`, for both hands;
- daylight saving with `TZ=Europe/London` on 28 Mar 2027 and 31 Oct 2027 (`time.tzset`; skipped where `tzset` is not available);
- switch check: nearest mark, the gap, saving the mark index; working out `k` at start for LOW, HIGH and no-reference cases;
- status and command files: atomic write, stale detection in the panel's reader, unknown or broken commands;
- the time-sync check parsing both `timedatectl` forms, and the environment override;
- Python 3.7 syntax check over all `auto_clock/*.py` (the same approach as the rig's `test_py37.py`).

**PC rig, whole system at high speed:**

The rig additions are:

- `rig.py clockd` launches `clockd.py` with the runtime and state folders set inside the session folder and `MJW_CLOCK_TIME_SYNC=assume`;
- `rig.py auto` launches `clockd.py` and `panel.py` together;
- `hardware.json` values are kept the same as `settings.json`.

Scenarios:

1. Start at a random time: homes, then reaches the correct time.
2. Run across both daylight-saving nights: jump ahead, then a 1-hour wait.
3. Kill and restart (a simulated power cut): recovers using the saved mark reference.
4. No reference saved: homes, then `needs reference`, then `clockctl.py set-reference`, then running. `set-reference` sent while running is refused.
5. Switch jammed: `error`, with a retry every 5 minutes.
6. Panel buttons Re-sync, Stop and Start; the panel shows "not running" after the service is killed.
7. A second `clockd.py`: exits with code 3.
8. `MJW_CLOCK_TIME_SYNC=never`: waits for ever with the hands still.

**On the Pi (28 Nov 2026), in order:**

1. `probe.sh`: HANDOFF questions 2–7.
2. `measure.py`: steps per turn, marks per turn, mark spacing and width, step timing. Put the numbers in `settings.json` and the rig's `hardware.json`.
3. `MJW_CLOCK_RUN_DIR=/tmp/mjw-clock python3 clockd.py` in the foreground inside `tmux`. Then, from a second window, `clockctl.py set-reference --hour H`. Watch the hands for a while, then stop with Ctrl+C.
4. `sudo ./install.sh`, which starts the service (the reference saved in step 3 is reused). Then a reboot test, then a **real power-pull test**.
5. Leave it running overnight. The next morning, check `journalctl -u mjw-clock` and the switch-check gaps.

## 13. Numbers measured on the Pi

These go into `settings.json`. Until they are measured, the defaults match the rig's `hardware.json`.

| Setting | Rig default | How it is measured |
|---|---|---|
| minute `steps_per_turn` | 47,087 | Steps between two passes of the same mark (`measure.py`). |
| hour `steps_per_turn` | 45,642 | Same, over a full turn at the fast pace. |
| minute / hour `marks_per_turn` | 1 / 12 | Count the leading edges in one turn. |
| `home_offset_steps` | 0 / 0 | Step from the edge until the hand points exactly at 12, by eye. |
| mark width | 600 / 400 | Steps the switch stays LOW. |
| whether marks are evenly spaced | assumed | Edge positions recorded over one turn. |

## 14. Risks

- **The hardware numbers are unknown.** HANDOFF already reports a conflict between `clock_controller.py` (1,238 steps per minute) and the observed timing of `clock9.py` (about 94.6 s per 1,238 + 100 steps). The design keeps every number in `settings.json`, so measuring them does not change any code.
- **Marks may not be evenly spaced**, or one mark may be different. If they are uneven, `measure.py` records each mark's position and `settings.json` gains an optional list of mark positions. This is a small extension, not a redesign. A distinct mark (for example, a wider one) could replace the saved reference later.
- **Someone turns the hands by hand.** The saved reference is then wrong, and the hour hand will be out by whole hours. The fix is to run `clockctl.py set-reference` again. The README and HANDOFF say so.
- **The shop network blocks device-to-device traffic.** This affects SSH work on the Pi day only, not the running clock. The fallbacks are in HANDOFF section 11.
- **Motor heat while holding.** The motors stay enabled 24/7. If they run hot on the Pi, a setting can be added to disable them between steps. That can only be judged on the hardware.
