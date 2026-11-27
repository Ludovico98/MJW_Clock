# MJW Clock: Handoff Notes

**Last updated:** 27 November 2026
**Owner:** Ludovico Bitti
**Purpose:** let another Claude Code session (or person) pick up this project exactly where it was left.

> **Read this first, then `README.md`.** The README explains how the program works. This file records what has been done, what is broken, and what happens next.

---

## 1. Where things are

| Item | Location |
|---|---|
| GitHub repo | `git@github.com:Ludovico98/MJW_Clock.git`, branch `main` |
| Local copy (Windows PC) | `C:\Dev\LUDO - projects\MJW_Clock` |
| Copy on the Pi | `/home/pi/MJW_Clock` (Raspberry Pi 4 Model B, user `pi`) |
| Last commit before today | `1f3f4fb` (22 Nov 2025, "adding new files") |

**Hardware access:** the Pi that drives the clock is **not** available on 27 Nov 2026. It will be available on **28 Nov 2026** for testing. Nothing in this file has been run on the real hardware yet.

---

## 2. What was done on 27 Nov 2026

### 2.1 Confirmed which script runs the clock

`Functioning scripts/clock9.py` is the live clock program. Evidence:

- `UserInterface.py` starts `clock9.py` when **Run Clock** is pressed.
- The old setup README called it "Main clock control".
- It is the newest in the `clock.py` … `clock8.py` series. Its only differences from `clock8.py` are tuning values and the end-of-day check.
- Git history: `clock9.py` has not changed since the first commit (`70f28a0`, 23 Apr 2025).

### 2.2 Cleaned up the project

Deleted with `git rm`. **Staged, not committed and not pushed.** Ludovico decides when to commit.

| Deleted | Why |
|---|---|
| `Old Code/` (`clock.py`, `clock2.py`, `clock3.py`, `clock4.py`, `clock6old.py`, `clock7.py`, `clock8.py`, `skip.py`) | Older versions of `clock9.py`. `skip.py` was an exact copy of `skiphour.py` apart from one blank line. |
| `back up files/` (`clock.py`, `clock (2).py`) | Old backups of early versions. |
| `Functioning scripts/skipmin.py` | Misnamed. It has been a full copy of the clock program (with different values: `minRatio 611`, `hrRatio 50`, `startHour 23`) since its first commit. It never skipped a minute, and nothing called it. |
| `Ludo Test Script/Clock9_AutoCalibrate.py` | Experimental copy of `clock9.py` with an auto-sync feature. Never wired into the control panel. Its sync logic is wrong: for example, the reset moves the minute disc by only 1 step per minute. Its small bug fixes are listed in section 3 and will be redone in the fix. |
| `Ludo Test Script/MjClock_test.py` | Experimental rewrite with the wrong step maths (assumes 12 steps per minute). Not used. |
| `Ludo Test Script/CalibrateClock.py` | Uses **wrong GPIO pins** (for example, its minute DIR pin is pin 33, which is the hour DIR pin). Running it could move the wrong motor. |
| `Ludo Test Script/Launch_Clock_UI.bat` | Empty file (0 bytes), and Windows-only. |
| `Ludo Test Script/README_Desktop_Setup.md` | Merged into the new `README.md`. It was also out of date (it listed a "Skip 1 Minute" button that does not exist). |
| `Text` | Output of `lsusb` and `lshw` from the Pi. The useful facts (Pi 4 Model B, 4 GB RAM) are now in `README.md`. |
| `2023-05-30-150843_1920x1080_scrot.png` | 2023 screenshot of `clock6.py` open in Thonny. Out of date. |

**To restore any deleted file:**

```bash
git restore --staged --worktree -- "<path>"        # before the deletion is committed
git checkout 1f3f4fb -- "<path>"                    # after the deletion is committed
```

### 2.3 Files kept (the working set)

| File | Role |
|---|---|
| `Functioning scripts/clock9.py` | Main clock program. |
| `Functioning scripts/skiphour.py` | **Skip 1 Hour** button. |
| `Ludo Test Script/UserInterface.py` | Desktop control panel. |
| `Ludo Test Script/clock_controller.py` | Motor and homing class used by `sethour.py` and `setmin.py`. |
| `Ludo Test Script/sethour.py`, `setmin.py` | **Set Hour** and **Set Minute** buttons. |
| `Ludo Test Script/launch_clock_ui.sh`, `create_shortcut.py`, `MJW_Clock_Control.desktop` | Desktop icon setup. |

The folder name `Ludo Test Script` was **kept on purpose**: the desktop icon on the Pi points at `/home/pi/MJW_Clock/Ludo Test Script/`. Renaming it is fine later, as long as `create_shortcut.py` is run again on the Pi.

### 2.4 Documentation written

- `README.md`: describes the program, the control panel, the flowchart, settings, GPIO pins, the file list, Pi installation and troubleshooting.
- `HANDOFF.md`: this file.

**No code was changed today.**

---

## 3. Bugs found (not fixed yet)

### In `Functioning scripts/clock9.py`

| # | Line | Problem | Effect |
|---|---|---|---|
| 1 | 191 | `if not hourStamp == endHour - 1 & minuteStamp > endMinute:` uses `&` (bitwise) instead of `and`. Python reads it as `hourStamp == (23 & minuteStamp) > 45`, which is always `False`. | The 23:45 early stop **never happens**. The clock runs until midnight. |
| 2 | 146 | `hrCount + startHour > hourStamp & minuteStamp > 5`: same `&` problem. | "Ratio up" (slow down when the clock is ahead) triggers at the wrong times. |
| 3 | 132 | `minCount > minuteStamp & secondStamp > 30`: same `&` problem. | "Speed down" is wrong. This has no effect today because of bug 4. |
| 4 | 40 | `deltaMin = delayMotor * 0.00` | Minute-based speed correction is switched **off**. The only active correction is `minRatio ±1` once per hour. |
| 5 | 106–108, 129 | `minCount` keeps counting past 59, but it is compared with the real minute (0–59). | Even with `deltaMin` turned on, after the first hour every check would say "too fast". |
| 6 | 58 | `startupHr()` enables `enaMin` instead of `enaHr`. | No effect today, because both motors are already on at startup. It will matter if startup changes. |
| 7 | 202–218 | The sleep-mode loop has no `sleep()`. | The Pi runs one CPU core at 100% all night. |
| 8 | 170–171 | The program always homes both discs at startup, and counting assumes the clock is at `startHour`:00. | If the clock is started mid-afternoon, it starts from the home position (treated as 12:00) and only creeps towards the right time by `minRatio ±1` per hour. |

**Caution: a wrong fix exists in history.** Commit `82e851f` "fixed" bug 1 in `skipmin.py` as `if not hourStamp == endHour - 1 and minuteStamp > endMinute:`. That is still wrong, because `not` only covers the first comparison, so the clock would run only when minute > 45. The correct form is `if not (hourStamp == endHour - 1 and minuteStamp > endMinute):`.

### In the other scripts

| File | Problem |
|---|---|
| `UserInterface.py` | **Run Clock** can be pressed more than once, which starts several `clock9.py` processes that fight over the same pins. There is no **Stop Clock** button. |
| `UserInterface.py` + `clock9.py` | **Set Hour** and **Set Minute** are undone by **Run Clock**, because `clock9.py` sends both discs home first (bug 8). |
| `skiphour.py` | On a normal exit it leaves the motors enabled and never calls `GPIO.cleanup()`. If `clock9.py` is running at the same time, both drive the same pins. |
| `clock_controller.py` | Assumes 1238 minute-motor steps per clock **minute** and 100 hour-motor steps per minute. In `clock9.py` those same 1238 + 100 steps take **about 94.6 s**, not 60 s. One of the two is wrong, and only the real hardware can say which (see question 4). |
| `MJW_Clock_Control.desktop` | Points to `clock_icon.png`, which does not exist. `create_shortcut.py` rewrites this file with a stock icon, so this is cosmetic. |

---

## 4. Open questions: answer on the Pi on 28 Nov

1. **What is the clock doing wrong right now?** For example: running slow or fast, stopping, starting at the wrong time, or hands out of step with each other.
2. **Is the Pi's copy the same as GitHub?** Run `cd /home/pi/MJW_Clock && git status && git log -1`. The Pi may have local edits that never reached GitHub.
3. **How does `clock9.py` start on boot?** Check `crontab -l`, `sudo crontab -l`, `/etc/rc.local`, `~/.config/autostart/`, `~/.config/lxsession/LXDE-pi/autostart`, and `systemctl list-units --type=service | grep -i clock`.
4. **Disc mechanics.** How many times does each switch close per real hour? How many steps make one full turn of each disc? How long does one loop really take? (Time it with the `print` output.)
5. **Is the Pi's time correct?** The Pi 4 has **no battery-backed clock**. Without network time sync, the time is wrong after every power cut. Check with `timedatectl`, and look for `System clock synchronized: yes`.
6. **Which motor drivers are fitted, and what microstep setting do they use?**
7. **Python and OS version.** Run `python3 --version` and `cat /etc/os-release`. The 2023 screenshot showed Python 3.7.3.

---

## 5. Next steps

1. **Done:** cleanup and documentation (27 Nov).
2. **Next:** write a plan to fix the clock, using the bugs in section 3. Build the changes on 27 Nov without hardware, keeping each change small and easy to undo.
3. **28 Nov, on the Pi:** answer the questions in section 4, then test the changes on the real clock.
4. Commit and push only when Ludovico asks.

---

## 6. Rules for whoever picks this up

- **Never run the motor scripts on a PC.** `RPi.GPIO` only works on the Pi. Test logic with the GPIO calls stubbed out.
- **Do not commit or push** without Ludovico's go-ahead.
- **Keep `clock9.py` working until a replacement is proven on the hardware.** Put the fixed version next to it, or in a branch, so the Pi can go back to the old one straight away.
- Stop clock scripts with **Ctrl+C**, never **Ctrl+Z** (see README).
- Update this file at the end of every session: what was done, what changed, what is still open.

---

## 7. PC test rig (27 Nov 2026, separate session): in progress

A rig to run the real scripts unmodified on a Windows or Linux PC against a simulated clock, with a live local page. It is **half built and not usable yet**.

- **Done:** shared session core and simulated time (`Simulator/pc_rig/`, 31 tests pass).
- **Left:** fake `RPi.GPIO`, `rigrun.py`, `rig.py`, the live page, the README and the final review.
- **Status, decisions and next steps:** [`docs/superpowers/reports/2026-11-27-pc-test-rig-status.md`](docs/superpowers/reports/2026-11-27-pc-test-rig-status.md).
- **Separate from the rig:** `Simulator/mjw-clock-sim.html` is a browser page that replays a copy of `clock9.py`'s logic.
