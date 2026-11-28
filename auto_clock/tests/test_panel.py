"""The shop panel's status text (the window itself is checked by hand in the rig)."""
import os
import subprocess
import sys
import unittest

import panel

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NOW = 1000.0


def status(state="running", age=1.0, **fields):
    data = {"state": state, "message": "", "updated": NOW - age, "shown": "03:15",
            "last_check": {"minute": None, "hour": None}, "gap_warn_steps": 200}
    data.update(fields)
    return data


class DescribeTest(unittest.TestCase):
    def test_not_running_when_missing_or_stale(self):
        for st in (None, status(age=11), {"state": "running"}):
            with self.subTest(status=st):
                view = panel.describe(st, NOW)
                self.assertEqual(view.text, "Clock service not running")
                self.assertEqual(view.color, panel.COLORS["bad"])
                self.assertEqual(view.shown, "--:--")
                self.assertEqual(view.check, "")
                self.assertFalse(view.running)

    def test_state_texts(self):
        table = {
            "running": ("Running", "ok"),
            "waiting (DST)": ("Waiting for the clocks to go back (daylight saving)", "ok"),
            "waiting for time sync": ("Waiting for the internet time", "busy"),
            "homing": ("Finding the hand positions", "busy"),
            "moving to time": ("Moving the hands to the current time", "busy"),
            "starting": ("Starting", "busy"),
            "stopped": ("Stopped", "off"),
            "needs reference": ("Needs setting up: call the installer", "bad"),
        }
        for state, (text, color) in table.items():
            with self.subTest(state=state):
                view = panel.describe(status(state), NOW)
                self.assertEqual(view.text, text)
                self.assertEqual(view.color, panel.COLORS[color])
                self.assertTrue(view.running)
                self.assertEqual(view.shown, "03:15")

    def test_error_shows_message(self):
        view = panel.describe(status("error", message="hour switch not found"), NOW)
        self.assertEqual(view.text, "Problem: hour switch not found")
        self.assertEqual(view.color, panel.COLORS["bad"])

    def test_check_text_none_ok_and_off(self):
        self.assertEqual(panel.describe(status(), NOW).check, "Last switch check: none yet")
        ok = {"minute": {"time": 900, "gap_steps": 12}, "hour": None}
        self.assertEqual(panel.describe(status(last_check=ok), NOW).check, "Last switch check: OK")
        off = {"minute": {"time": 900, "gap_steps": 12}, "hour": {"time": 950, "gap_steps": 250}}
        self.assertEqual(panel.describe(status(last_check=off), NOW).check,
                         "Last switch check: hour hand 250 steps off")
        older_off = {"minute": {"time": 990, "gap_steps": -3}, "hour": {"time": 950, "gap_steps": 250}}
        self.assertEqual(panel.describe(status(last_check=older_off), NOW).check, "Last switch check: OK")

    def test_shown_missing(self):
        self.assertEqual(panel.describe(status("homing", shown=None), NOW).shown, "--:--")

    def test_button_label(self):
        self.assertEqual(panel.describe(status("stopped"), NOW).button, "Start")
        self.assertEqual(panel.describe(status("running"), NOW).button, "Stop")
        self.assertEqual(panel.describe(status("error", message="x"), NOW).button, "Stop")

    def test_import_does_not_load_customtkinter_or_rpi(self):
        code = "import sys, panel; print('customtkinter' in sys.modules, 'RPi' in sys.modules)"
        out = subprocess.run([sys.executable, "-c", code], cwd=APP_DIR, capture_output=True, text=True,
                             timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), "False False")


if __name__ == "__main__":
    unittest.main()
