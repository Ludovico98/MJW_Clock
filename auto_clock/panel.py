#!/usr/bin/env python3
"""MJW clock shop panel: shows what the clock service is doing, with Re-sync and Stop/Start.

There are no time inputs: the service finds the time and the hand positions by itself.
The panel only reads status.json and writes command.json (see clockio.py); it never touches
the motors, and closing it does not affect the clock.
"""
import collections
import sys
import time

import clockio

View = collections.namedtuple("View", "text color shown check button running")

COLORS = {"ok": "#1e7a34", "busy": "#b26a00", "off": "#666666", "bad": "#b00020"}

STATE_TEXT = {
    "running": ("Running", "ok"),
    "waiting (DST)": ("Waiting for the clocks to go back (daylight saving)", "ok"),
    "waiting for time sync": ("Waiting for the internet time", "busy"),
    "homing": ("Finding the hand positions", "busy"),
    "moving to time": ("Moving the hands to the current time", "busy"),
    "starting": ("Starting", "busy"),
    "stopped": ("Stopped", "off"),
    "needs reference": ("Needs setting up: call the installer", "bad"),
}

DEFAULT_GAP_WARN = 200
REFRESH_MS = 1000
SEND_ERROR_S = 3.0  # how long "Could not reach the clock service" stays up


def _check_text(status):
    checks = status.get("last_check") or {}
    latest = None
    for name in ("minute", "hour"):
        check = checks.get(name)
        if isinstance(check, dict) and isinstance(check.get("time"), (int, float)) \
                and isinstance(check.get("gap_steps"), (int, float)):
            if latest is None or check["time"] > latest[0]:
                latest = (check["time"], name, check["gap_steps"])
    if latest is None:
        return "Last switch check: none yet"
    warn = status.get("gap_warn_steps")
    if not isinstance(warn, (int, float)):
        warn = DEFAULT_GAP_WARN
    _, name, gap = latest
    if abs(gap) <= warn:
        return "Last switch check: OK"
    return "Last switch check: %s hand %d steps off" % (name, gap)


def describe(status, now):
    """What the panel shows for a status (None or stale: the service is not running)."""
    age = clockio.status_age(status, now)
    if age is None or age > clockio.STALE_S:
        return View("Clock service not running", COLORS["bad"], "--:--", "", "Stop", False)
    state = status.get("state")
    if state == "error":
        text, color = "Problem: %s" % (status.get("message") or "unknown"), "bad"
    else:
        text, color = STATE_TEXT.get(state, (str(state), "busy"))
    return View(text, COLORS[color], status.get("shown") or "--:--", _check_text(status),
                "Start" if state == "stopped" else "Stop", True)


def main():
    import customtkinter as ctk

    ctk.set_appearance_mode("light")
    ctk.set_default_color_theme("green")
    root = ctk.CTk()
    root.geometry("480x360")
    root.title("MJW Clock")

    frame = ctk.CTkFrame(master=root)
    frame.pack(pady=16, padx=16, fill="both", expand=True)
    status_label = ctk.CTkLabel(master=frame, text="", font=("Arial", 22, "bold"), wraplength=420)
    status_label.pack(pady=(24, 8), padx=10)
    shown_label = ctk.CTkLabel(master=frame, text="--:--", font=("Arial", 40))
    shown_label.pack(pady=8)
    check_label = ctk.CTkLabel(master=frame, text="", font=("Arial", 12))
    check_label.pack(pady=(0, 12))
    buttons = ctk.CTkFrame(master=frame, fg_color="transparent")
    buttons.pack(pady=8)

    current = {"view": None, "send_error_until": 0.0}

    def send(cmd):
        try:
            clockio.send_command(clockio.run_dir(), cmd)
        except (OSError, ValueError):
            current["send_error_until"] = time.time() + SEND_ERROR_S
            status_label.configure(text="Could not reach the clock service", text_color=COLORS["bad"])

    def toggle():
        view = current["view"]
        send("start" if view is not None and view.button == "Start" else "stop")

    resync_button = ctk.CTkButton(master=buttons, text="Re-sync", width=160, height=44,
                                  font=("Arial", 16), command=lambda: send("resync"))
    resync_button.grid(row=0, column=0, padx=8)
    stop_button = ctk.CTkButton(master=buttons, text="Stop", width=160, height=44,
                                font=("Arial", 16), command=toggle)
    stop_button.grid(row=0, column=1, padx=8)

    def refresh():
        view = describe(clockio.read_status(clockio.run_dir()), time.time())
        current["view"] = view
        if time.time() >= current["send_error_until"]:
            status_label.configure(text=view.text, text_color=view.color)
        shown_label.configure(text=view.shown)
        check_label.configure(text=view.check)
        stop_button.configure(text=view.button)
        state = "normal" if view.running else "disabled"
        resync_button.configure(state=state)
        stop_button.configure(state=state)
        root.after(REFRESH_MS, refresh)

    refresh()
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
