"""measure.py: edge analysis, and its refusals before any GPIO is loaded."""
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import clockio
import measure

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
