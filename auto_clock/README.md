# Automatic MJW clock (`auto_clock/`)

A background service that keeps the clock's hands on the correct local time, 24/7, with nobody touching it. It starts at boot, finds where the hands are, moves them to the current time, and keeps them there. It recovers by itself after a power cut or a crash, and follows daylight saving.

Design: [`docs/superpowers/specs/2026-11-28-auto-clock-design.md`](../docs/superpowers/specs/2026-11-28-auto-clock-design.md). The old setup (`Functioning scripts/clock9.py` and the old control panel) is untouched and stays available as the fallback.

## 1. What it does

1. **Waits for the time.** The Pi 4 has no battery clock, so after a power cut its time is wrong until it syncs over the internet. The hands do not move until `timedatectl` reports the clock is synced.
2. **Homes both hands.** Each hand steps forward to the next mark on its switch disc.
   - The minute disc has one mark, so homing tells it exactly where the hand is.
   - If the hour disc has 12 marks (one per hour), homing finds *a* mark but not *which* hour. The service saves the number of each mark it passes (`state/marks.json`, about once an hour), so after a power cut it knows which hour mark it found. A fresh install needs one `set-reference` (section 5).
3. **Moves to the current time** at the fast pace. This takes up to about 3 minutes.
4. **Runs.** About once a second, it works out where each hand should be from the wall clock and steps the difference. It never runs backwards:
   - **Spring forward:** the hour hand catches up in a few seconds.
   - **Fall back:** the hour hand waits one hour (the panel shows "Waiting for the clocks to go back").
5. **Checks itself.** Every time a hand passes a switch mark, the position is corrected to that mark, so small slips never add up.

Only this service drives the motors. The panel and `clockctl.py` talk to it through two small files in `/run/mjw-clock/`: `status.json` and `command.json`. A lock (`/run/lock/mjw-clock.lock`) stops a second copy of the service, or `measure.py`, from driving the motors at the same time.

**The saved mark reference only stays right while nothing else moves the hands.** If someone turns the hands by hand, or the old clock (`clock9.py`) or `measure.py` moves them, the service cannot tell. The hour hand would then be off by whole hours. Section 5 explains the fix.

## 2. Files

| File | Role |
|---|---|
| `clockd.py` | The service (systemd runs it as `mjw-clock`). |
| `clocklogic.py` | Position maths: where each hand should be, step or wait, which mark. |
| `clockio.py` | Settings, status and command files, saved marks, lock, time-sync check. |
| `settings.json` | Every hardware number: pins, steps per turn, marks, offsets, speeds, time zone. |
| `panel.py` | Shop panel: status, **Re-sync**, **Stop/Start**. No time inputs. |
| `clockctl.py` | Maintenance tool for SSH: `status`, `resync`, `stop`, `start`, `set-reference`. |
| `probe.sh` | Read-only survey of the Pi (git, autostart, time sync, OS, packages, GPIO access). |
| `measure.py` | Measures the discs: mark spacing and width, step timing, home offset. |
| `mjw-clock.service` | The systemd unit. |
| `mjw-clock-panel.desktop` | Panel autostart entry and desktop icon. |
| `install.sh` | Installs the service and the panel (run with `sudo`). |
| `state/` | `marks.json`, the saved mark reference (created by the service, git-ignored). |
| `tests/` | Unit tests; they run on a PC with fake hardware. |

## 3. Install on the Pi

Do these steps in order. Run long motor steps inside `tmux`, so a dropped SSH connection does not stop the motors halfway. Stop any script with **Ctrl+C**, never Ctrl+Z.

```bash
cd /home/pi/MJW_Clock
git status                    # local changes on the Pi? Keep them safe before switching branch
git fetch && git checkout auto-clock
cd auto_clock
```

1. **Survey** (read-only): `bash probe.sh`. Keep the file it writes. It answers HANDOFF section 4, questions 2–7.
2. **Stop the old clock.** Stop anything that starts `clock9.py` (the probe lists it). The old and the new program must never run together.
3. **Measure the discs** and put the numbers in `settings.json` (section 6). `measure.py` moves the hands, so it deletes the saved mark reference itself:
   ```bash
   python3 measure.py edges --hand minute --steps 100000 --out minute.csv
   python3 measure.py edges --hand hour --steps 100000 --out hour.csv --marks 12
   python3 measure.py jog --hand minute     # step until the hand points exactly at 12
   python3 measure.py jog --hand hour
   ```
   Also copy the numbers into `Simulator/pc_rig/hardware.json`, so the PC rig matches the real clock.
4. **Foreground run.** In `tmux`, window 1:
   ```bash
   MJW_CLOCK_RUN_DIR=/tmp/mjw-clock python3 clockd.py
   ```
   It homes both hands. If it then says `needs reference`, look at the hour hand, which is parked on a mark. In window 2:
   ```bash
   MJW_CLOCK_RUN_DIR=/tmp/mjw-clock python3 clockctl.py set-reference --hour H   # H = the hour it points at
   MJW_CLOCK_RUN_DIR=/tmp/mjw-clock python3 clockctl.py status
   ```
   Watch the hands reach the time and run for a while, then press **Ctrl+C in window 1**.
5. **Install:** `sudo ./install.sh`. It refuses while any clock program is still running (`clockd.py`, `clock9.py`, the old panel, `measure.py`), so stop the foreground run first. The service starts and reuses the reference saved in step 4. Read the "possible old clock autostart" list it prints and disable whatever it shows. Running `install.sh` again later (after an update, or a change to `settings.json`) restarts the service.
6. **Reboot test:** `sudo reboot`. The hands should home and reach the time by themselves, and the panel should open at login.
7. **Power-pull test:** pull the power for a minute and plug it back in. Same result.
8. **Overnight:** leave it running. The next morning, check `journalctl -u mjw-clock --since yesterday` and the switch checks in `clockctl.py status`.

If the panel does not open at login (newer Raspberry Pi OS desktops may ignore `~/.config/autostart`), start it from the **MJW Clock** desktop icon. The clock runs either way.

## 4. Daily use (the panel)

Nothing to do. The panel shows:

- a **status line** in plain words, for example "Running", "Waiting for the internet time" or "Finding the hand positions";
- the **time the hands show**;
- the **last switch check**: "OK", or how many steps a hand was off.

Buttons:

- **Re-sync:** homes both hands again and moves them to the current time. Use it if the hands look a little off. It cannot correct an hour hand that someone turned by whole hours; that needs the fix in section 5.
- **Stop / Start:** Stop turns the motors off, for example for maintenance. Start homes again and carries on. Stop is not remembered: after a reboot or a power cut the clock always runs.

Closing the panel does not affect the clock.

## 5. Maintenance over SSH

```bash
cd /home/pi/MJW_Clock/auto_clock
python3 clockctl.py status                 # state, hands, Pi time, last switch checks
python3 clockctl.py resync | stop | start
python3 clockctl.py set-reference --hour H # only in "needs reference"
journalctl -u mjw-clock -f                 # the service log, live
sudo systemctl restart mjw-clock
```

**If the hands were moved by anything other than the service** (turned by hand, the old clock `clock9.py`, the old Set Hour button), the saved mark reference no longer matches. The service cannot tell, so do this:

```bash
rm state/marks.json                          # forget the saved reference
python3 clockctl.py resync                   # homes again, then says "needs reference"
python3 clockctl.py set-reference --hour H   # H = the hour the parked hour hand points at
```

`clockctl.py set-reference` only works while the service says `needs reference`. Otherwise it refuses with exit code 3. `measure.py` deletes the reference by itself.

For a foreground run (`MJW_CLOCK_RUN_DIR=/tmp/mjw-clock`), give `clockctl.py` the same `MJW_CLOCK_RUN_DIR`.

## 6. Settings (`settings.json`)

The service reads these at start: `sudo systemctl restart mjw-clock` after a change.

| Key | Meaning | How to find it |
|---|---|---|
| `time_zone` | Local time zone, `Europe/London`. | Fixed. |
| `trust_system_clock` | `true` skips the internet-time wait. Use it only with a battery-backed clock module (DS3231) fitted. | Hardware decision. |
| `enable_level`, `forward_level` | Driver levels: enable is active `LOW`; DIR `HIGH` is forward. | As in `clock9.py`. |
| `fast_delay` | Seconds per half-step at the fast pace (0.001). | As in `clock_controller.py`. |
| `catchup_seconds` | A gap larger than this many seconds of motion is covered at the fast pace. | 5. |
| `gap_warn_steps` | A switch check further off than this is logged as a warning. | 200. |
| `home_margin_steps` | Extra steps allowed past one full turn while homing. | 1000. |
| `retry_seconds` | Wait before homing again after a switch error. | 300. |
| `sync_poll_seconds` | How often to check the time sync. | 10. |
| `hands.*.step/dir/enable/switch` | BOARD pin numbers. | As in `clock9.py`. |
| `hands.*.steps_per_turn` | Steps for one full turn of the hand (minute: 1 hour; hour: 12 hours). | `measure.py edges`: `spacing_mean` × marks per turn. |
| `hands.*.marks_per_turn` | Switch marks per turn. | Count the switch closures in one turn. |
| `hands.*.home_offset_steps` | Steps from a mark's leading edge to the hand pointing exactly at 12. | `measure.py jog`. |
| `hands.*.wait_limit_minutes` | A hand this far ahead or less waits instead of going round (minute 5, hour 65). | Fixed. |
| `hands.*.release_limit_steps` | Steps allowed backing off a closed switch before "switch stuck". | Larger than the mark width. |

The values in the file now are the PC rig's defaults. They are **not yet measured** on the real clock.

## 7. Fallback to the old clock

```bash
sudo systemctl disable --now mjw-clock
mv ~/MJW_Clock_old_icon/MJW_Clock_Control.desktop ~/Desktop/      # the old control-panel icon
rm ~/.config/autostart/mjw-clock-panel.desktop                    # stop the new panel opening
```

Then start the clock the old way (old icon → Run Clock).

**To go back to the new service:**

1. Stop the old clock and close the old panel.
2. Delete the reference, because the old clock moved the hands: `rm auto_clock/state/marks.json`.
3. Run `sudo ./install.sh`.
4. When the service says `needs reference`, answer it with `clockctl.py set-reference --hour H`.

## 8. Testing on a PC

Never run `clockd.py` or `measure.py` directly on a PC; they refuse to, because they drive real motors. Use the tests and the PC rig:

```bash
python3 -W error -m unittest discover -s auto_clock/tests -t auto_clock -v       # from the repo root
python3 Simulator/pc_rig/rig.py clockd      # the service against a simulated clock
python3 Simulator/pc_rig/rig.py auto        # the service and the panel together
```

See `Simulator/pc_rig/README.md`, section "Automatic clock".

## 9. Troubleshooting

| Panel / state | What it means | What to do |
|---|---|---|
| Clock service not running | No fresh status: the service is stopped, crashed or starting. | `sudo systemctl status mjw-clock`, `journalctl -u mjw-clock -n 50`. |
| Waiting for the internet time (`waiting for time sync`) | No NTP sync yet. The hands stay still. | Check the network: `timedatectl`. |
| Finding the hand positions (`homing`) | Homing, up to about 1.5 minutes. | Wait. |
| Moving the hands to the current time (`moving to time`) | Fast move after homing, up to about 1.5 minutes. | Wait. |
| Running | Normal. | Nothing. |
| Waiting for the clocks to go back (`waiting (DST)`) | The hour hand waits one hour after the autumn change. | Nothing. |
| Stopped | Someone pressed Stop. | Press Start. |
| Needs setting up (`needs reference`) | The hour disc has several marks and no saved reference. | `clockctl.py set-reference --hour H`. |
| Problem: … switch not found | Homing went a full turn without the switch closing. | Check the switch and its wiring. It retries every 5 minutes. |
| Problem: … switch stuck | The switch stays closed. | Check the switch. It retries every 5 minutes. |
| Problem: settings.json: … | `settings.json` is wrong. | Fix the named key, then `sudo systemctl restart mjw-clock`. |
| Journal: `clockd: already running` | Another copy of the service, a foreground `clockd.py` or `measure.py` holds `/run/lock/mjw-clock.lock`. | Stop the other program. |
| The hour hand is off by whole hours, with switch checks "OK" | The hands were moved by something else. | Section 5: `rm state/marks.json`, resync, set-reference. |
