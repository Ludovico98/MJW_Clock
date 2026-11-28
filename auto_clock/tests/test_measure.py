"""measure.py: edge analysis, and its refusals before any GPIO is loaded."""
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

import clockio
import measure
from tests.fakehw import make_gpio, make_settings

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class AnalyseTest(unittest.TestCase):
    def test_analyse_edges(self):
        events = [(100, "down"), (700, "up"), (3904, "down"), (4304, "up"), (7708, "down")]
        result = measure.analyse_edges(events, marks=12)
        self.assertEqual(result["leading"], [100, 3904, 7708])
        self.assertEqual(result["widths"], [600, 400])
        self.assertEqual(result["spacing_mean"], 3804.0)
        self.assertEqual((result["spacing_min"], result["spacing_max"]), (3804, 3804))
        self.assertEqual(result["count"], 3)
        self.assertEqual(result["steps_per_turn"], 45648.0)
        self.assertIsNone(measure.analyse_edges(events)["steps_per_turn"])

    def test_analyse_too_few_edges(self):
        result = measure.analyse_edges([(100, "down"), (700, "up")], marks=1)
        self.assertEqual(result["widths"], [600])
        for key in ("spacing_mean", "spacing_min", "spacing_max", "steps_per_turn"):
            self.assertIsNone(result[key])
        self.assertEqual(measure.analyse_edges([])["count"], 0)


class RefusalTest(unittest.TestCase):
    def test_import_does_not_load_rpi(self):
        out = subprocess.run([sys.executable, "-c", "import sys, measure; print('RPi' in sys.modules)"],
                             cwd=APP_DIR, capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), "False")

    def test_main_refuses_when_service_fresh(self):
        with tempfile.TemporaryDirectory() as rdir:
            clockio.write_status(rdir, {"state": "running", "updated": time.time()})
            err = io.StringIO()
            with mock.patch.dict(os.environ, {"MJW_RIG_DIR": rdir, "MJW_CLOCK_RUN_DIR": rdir}), \
                    contextlib.redirect_stderr(err):
                code = measure.main(["edges", "--hand", "minute", "--steps", "10"])
        self.assertEqual(code, 2)
        self.assertIn("systemctl stop", err.getvalue())
        self.assertNotIn("RPi", sys.modules)

    def test_main_refuses_when_lock_held(self):
        class Untouchable(object):
            def __getattr__(self, name):
                raise AssertionError("reached the GPIO library")

        with tempfile.TemporaryDirectory() as tmp:
            lock_path = os.path.join(tmp, "mjw-clock.lock")
            env = {"MJW_RIG_DIR": tmp, "MJW_CLOCK_RUN_DIR": os.path.join(tmp, "run"),
                   "MJW_CLOCK_STATE_DIR": os.path.join(tmp, "state"), "MJW_CLOCK_LOCK": lock_path}
            gpio = Untouchable()
            rpi = types.ModuleType("RPi")
            rpi.GPIO = gpio
            lock = clockio.acquire_lock(lock_path)
            err = io.StringIO()
            try:
                with mock.patch.dict(os.environ, env), mock.patch.dict(sys.modules, {"RPi": rpi, "RPi.GPIO": gpio}), \
                        contextlib.redirect_stderr(err):
                    code = measure.main(["edges", "--hand", "minute", "--steps", "10"])
            finally:
                lock.close()
        self.assertEqual(code, 2)
        self.assertIn("lock", err.getvalue())

    def test_measure_forgets_the_saved_reference(self):
        settings = make_settings()
        gpio = make_gpio(settings, minute_pos=1000.0, hour_pos=1000.0)
        rpi = types.ModuleType("RPi")
        rpi.GPIO = gpio
        with tempfile.TemporaryDirectory() as tmp:
            sdir = os.path.join(tmp, "state")
            clockio.save_marks(sdir, {"minute": 0, "hour": 4})
            env = {"MJW_RIG_DIR": tmp, "MJW_CLOCK_RUN_DIR": os.path.join(tmp, "run"),
                   "MJW_CLOCK_STATE_DIR": sdir, "MJW_CLOCK_LOCK": os.path.join(tmp, "mjw-clock.lock")}
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, env), mock.patch.dict(sys.modules, {"RPi": rpi, "RPi.GPIO": gpio}), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = measure.main(["edges", "--hand", "minute", "--steps", "10"])
            self.assertEqual(code, 0, err.getvalue())
            self.assertFalse(os.path.exists(os.path.join(sdir, clockio.MARKS_FILE)))
        self.assertIn("set-reference", out.getvalue() + err.getvalue())
        self.assertIn('"steps": 10', out.getvalue())
        self.assertTrue(gpio.cleaned)

    def test_main_refuses_on_pc_without_rig(self):
        env = dict(os.environ)
        env.pop("MJW_RIG_DIR", None)
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch("platform.machine", return_value="x86_64"):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code = measure.main(["edges", "--hand", "hour", "--steps", "10"])
        self.assertEqual(code, 2)
        self.assertIn("rig.py", err.getvalue())


if __name__ == "__main__":
    unittest.main()
