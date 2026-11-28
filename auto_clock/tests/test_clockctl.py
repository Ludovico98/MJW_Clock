"""clockctl.py: the maintenance tool used over SSH."""
import io
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

import clockctl
import clockio


class ClockctlTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.rdir = os.path.join(self._tmp.name, "run")
        os.makedirs(self.rdir)
        env = mock.patch.dict(os.environ, {"MJW_CLOCK_RUN_DIR": self.rdir})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self._tmp.cleanup)

    def write_status(self, age=0.0, **fields):
        status = {"state": "running", "message": "", "updated": time.time() - age, "shown": "03:15",
                  "local_time": "15:15:02", "gap_warn_steps": 200,
                  "last_check": {"minute": {"time": time.time() - 60, "gap_steps": 12}, "hour": None}}
        status.update(fields)
        clockio.write_status(self.rdir, status)

    def run_ctl(self, *argv, **kwargs):
        out = io.StringIO()
        code = clockctl.main(list(argv), out=out, **kwargs)
        return code, out.getvalue()

    def test_status_prints_fields(self):
        self.write_status()
        code, text = self.run_ctl("status")
        self.assertEqual(code, 0)
        for line in ("state: running", "message: ", "hands: 03:15", "pi time: 15:15:02",
                     "last check minute: 12 steps", "last check hour: none yet", "updated: 0 s ago"):
            self.assertIn(line, text)

    def test_status_stale_exit_1(self):
        self.write_status(age=30)
        old = time.time() - 30
        os.utime(os.path.join(self.rdir, clockio.STATUS_FILE), (old, old))
        code, text = self.run_ctl("status")
        self.assertEqual(code, 1)
        self.assertIn("clock service not running", text)
        os.remove(os.path.join(self.rdir, clockio.STATUS_FILE))
        code, text = self.run_ctl("status")
        self.assertEqual(code, 1)
        self.assertIn("clock service not running", text)

    def test_status_on_another_clock_uses_the_file_time(self):
        for age in (13 * 3600, -13 * 3600):  # the PC rig's simulated clock, 13 h behind or ahead
            with self.subTest(age=age):
                self.write_status(age=age)
                code, text = self.run_ctl("status")
                self.assertEqual(code, 0, text)
                self.assertIn("state: running", text)
                code, text = self.run_ctl("stop", wait_s=0.2)
                self.assertEqual(code, 0, text)
                clockio.take_command(self.rdir)

    def test_future_status_with_old_file_is_not_running(self):
        self.write_status(age=-13 * 3600)
        old = time.time() - 60
        os.utime(os.path.join(self.rdir, clockio.STATUS_FILE), (old, old))
        code, text = self.run_ctl("status")
        self.assertEqual(code, 1)
        self.assertIn("clock service not running", text)

    def test_command_when_not_running_exit_1(self):
        code, text = self.run_ctl("stop", wait_s=0.2)
        self.assertEqual(code, 1)
        self.assertIn("clock service not running (%s)" % self.rdir, text)
        self.assertFalse(os.path.exists(os.path.join(self.rdir, clockio.COMMAND_FILE)))
        with mock.patch.dict(os.environ, {"MJW_CLOCK_RUN_DIR": os.path.join(self.rdir, "gone")}):
            code, _ = self.run_ctl("resync", wait_s=0.2)
        self.assertEqual(code, 1)

    def test_command_picked_up(self):
        self.write_status()
        path = os.path.join(self.rdir, clockio.COMMAND_FILE)

        def service():
            time.sleep(0.3)
            os.remove(path)

        worker = threading.Thread(target=service)
        worker.start()
        try:
            code, text = self.run_ctl("resync", wait_s=5.0)
        finally:
            worker.join()
        self.assertEqual(code, 0)
        self.assertIn("sent: resync; picked up by the service", text)

    def test_command_not_picked_up(self):
        self.write_status()
        code, text = self.run_ctl("stop", wait_s=0.5)
        self.assertEqual(code, 0)
        self.assertIn("sent: stop; not picked up yet", text)
        cmd, reason = clockio.take_command(self.rdir)
        self.assertEqual((cmd["cmd"], reason), ("stop", None))

    def test_set_reference_validation_exit_2(self):
        self.write_status(state="needs reference")
        for argv in (["set-reference"], ["set-reference", "--hour", "0"], ["set-reference", "--hour", "13"],
                     ["set-reference", "--minute", "60"], ["set-reference", "--minute", "-1"]):
            with self.subTest(argv=argv):
                code, _ = self.run_ctl(*argv, wait_s=0.2)
                self.assertEqual(code, 2)
                self.assertFalse(os.path.exists(os.path.join(self.rdir, clockio.COMMAND_FILE)))

    def test_set_reference_refused_unless_needs_reference(self):
        self.write_status(state="running")
        code, text = self.run_ctl("set-reference", "--hour", "3", wait_s=0.2)
        self.assertEqual(code, 3)
        self.assertFalse(os.path.exists(os.path.join(self.rdir, clockio.COMMAND_FILE)))
        self.assertIn("needs reference", text)
        self.assertIn("marks.json", text)

    def test_set_reference_writes_fields(self):
        self.write_status(state="needs reference")
        code, _ = self.run_ctl("set-reference", "--hour", "3", wait_s=0.2)
        self.assertEqual(code, 0)
        data = clockio.read_json(os.path.join(self.rdir, clockio.COMMAND_FILE))
        self.assertEqual((data["cmd"], data["hour"]), ("set-reference", 3))
        self.assertNotIn("minute", data)


if __name__ == "__main__":
    unittest.main()
