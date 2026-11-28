"""End to end: the real auto_clock/clockd.py under the rig, at high simulated speed.

Each test runs the service in its own session and watches its status.json and the simulated
discs. MJW_E2E=0 skips them (they take about a minute together)."""
import calendar
import copy
import json
import os
import subprocess
import sys
import time
import unittest
from unittest import mock

import rig
from tests.support import TEST_HARDWARE, make_session

CLOCKD = os.path.join(rig.PROJECT_ROOT, "auto_clock", "clockd.py")
CLOCKCTL = os.path.join(rig.PROJECT_ROOT, "auto_clock", "clockctl.py")
DIALS = {"min": 60.0, "hr": 720.0}
E2E = os.environ.get("MJW_E2E", "1") == "1"


def utc(y, mo, d, h=0, mi=0, s=0):
    return calendar.timegm((y, mo, d, h, mi, s, 0, 0, 0))


@unittest.skipUnless(E2E, "MJW_E2E=0")
@unittest.skipUnless(hasattr(time, "tzset"), "needs time.tzset to compare with Europe/London time")
class AutoClockEndToEndTest(unittest.TestCase):
    def setUp(self):
        self._old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "Europe/London"  # clockd applies the same zone from settings.json
        time.tzset()

    def tearDown(self):
        if self._old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self._old_tz
        time.tzset()

    # Helpers ----------------------------------------------------------------------------------
    def start(self, start_v, speed=300.0, seed=True, env=None, **hardware_changes):
        self.start_v = start_v
        self.s = make_session(self, speed=speed, hands_minutes=0.0, start_v=start_v, **hardware_changes)
        self.sup = rig.Supervisor(self.s, quiet=True)
        self.addCleanup(self.sup.stop_all, 5.0)
        self.run_dir, self.state_dir = rig.clock_dirs(self.s.session_dir)
        if seed:
            rig.seed_clock_reference(self.s, self.state_dir)
        self.seen = []
        return self.launch(env)

    def launch(self, env=None):
        with mock.patch.dict(os.environ, env or {}):
            return self.sup.launch(CLOCKD)

    def status(self):
        try:
            with open(os.path.join(self.run_dir, "status.json"), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def wait_for(self, cond, timeout=90.0):
        give_up = time.monotonic() + timeout
        while time.monotonic() < give_up:
            st = self.status()
            if st and (not self.seen or self.seen[-1] != st.get("state")):
                self.seen.append(st.get("state"))
            if cond(st):
                return st
            time.sleep(0.02)
        self.fail("timed out; states seen %s; last status %r" % (self.seen, self.status()))

    def wait_state(self, *states, **kwargs):
        pid = kwargs.pop("pid", None)
        return self.wait_for(lambda st: st is not None and st.get("state") in states
                             and (pid is None or st.get("pid") == pid), **kwargs)

    def wait_sim(self, until_v, timeout=90.0):
        return self.wait_for(lambda st: self.s.vnow() >= until_v, timeout)

    def hand_error(self, rig_name):
        """Minutes between where the simulated hand points and the simulated local time."""
        spec = self.s.hw.motors[rig_name]
        pos = self.s.motor(rig_name)["pos"]
        reading = (pos % spec.steps_per_turn) / spec.steps_per_turn * DIALS[rig_name]
        tm = time.localtime(self.s.vnow())
        minutes = tm.tm_min + tm.tm_sec / 60.0
        expected = minutes if rig_name == "min" else (tm.tm_hour % 12) * 60 + minutes
        full = DIALS[rig_name]
        return (reading - expected + full / 2) % full - full / 2

    def assertOnTime(self):
        for name in ("min", "hr"):
            self.assertLess(abs(self.hand_error(name)), 1.0, "%s hand off by %.2f min (states %s)"
                            % (name, self.hand_error(name), self.seen))

    # Scenarios (spec section 12) --------------------------------------------------------------
    def test_cold_start_reaches_time(self):
        start = utc(2027, 6, 1, 14, 20)  # 15:20 BST, hands at 12:00
        self.start(start)
        self.wait_state("running")
        self.wait_sim(self.s.vnow() + 30)
        self.assertOnTime()
        self.assertNotIn("needs reference", self.seen)

    def test_restart_recovers(self):
        proc = self.start(utc(2027, 6, 1, 14, 20))
        self.wait_state("running", pid=proc.pid)
        slot = [i["slot"] for i in self.s.slots() if i["pid"] == proc.pid][0]
        self.assertTrue(self.sup.stop(slot, grace=10.0))
        self.assertEqual(proc.wait(10), 0)
        again = self.launch()
        self.wait_state("running", pid=again.pid)
        self.wait_sim(self.s.vnow() + 30)
        self.assertOnTime()
        self.assertNotIn("needs reference", self.seen)

    def test_no_reference_then_set_reference(self):
        self.start(utc(2027, 6, 1, 14, 20), seed=False)
        self.wait_state("needs reference")
        spec = self.s.hw.motors["hr"]
        parked = int(round(self.s.motor("hr")["pos"] / (spec.steps_per_turn / spec.marks))) % 12 or 12
        env = dict(os.environ, MJW_CLOCK_RUN_DIR=self.run_dir)
        env.pop("MJW_RIG_DIR", None)
        out = subprocess.run([sys.executable, CLOCKCTL, "set-reference", "--hour", str(parked)], env=env,
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.wait_state("running")
        self.wait_sim(self.s.vnow() + 30)
        self.assertOnTime()

    def test_never_synced(self):
        start = utc(2027, 6, 1, 14, 20)
        self.start(start, env={"MJW_CLOCK_TIME_SYNC": "never"})
        self.wait_state("waiting for time sync")
        self.wait_sim(start + 60)
        self.assertEqual(self.status()["state"], "waiting for time sync")
        self.assertEqual((self.s.motor("min")["total"], self.s.motor("hr")["total"]), (0, 0))

    def test_jammed_hour_switch(self):
        motors = copy.deepcopy(TEST_HARDWARE["motors"])
        motors["hr"]["mark_width"] = 0  # the hour switch never closes
        self.start(utc(2027, 6, 1, 14, 20), motors=motors)
        st = self.wait_state("error")
        self.assertIn("hour switch not found", st["message"])

    def test_second_clockd_exits_3(self):
        first = self.start(utc(2027, 6, 1, 14, 20))
        self.wait_for(lambda st: st is not None and st.get("pid") == first.pid)
        second = self.launch()
        self.assertEqual(second.wait(10), 3)
        self.assertIsNone(first.poll())

    def test_dst_fall_back(self):
        start = utc(2027, 10, 31, 0, 50)  # 01:50 BST; the clocks go back at 02:00 BST (01:00 UTC)
        change = utc(2027, 10, 31, 1, 0)
        self.start(start, speed=60.0)  # a slow start-up, so it is running well before the change
        self.wait_state("running")
        self.assertLess(self.s.vnow(), change)
        self.s.set_speed(300.0)
        self.wait_sim(utc(2027, 10, 31, 2, 10))  # 02:10 GMT: an hour of waiting, then running again
        self.assertIn("waiting (DST)", self.seen)
        self.wait_state("running")
        self.assertOnTime()
        self.assertEqual(time.localtime(self.s.vnow()).tm_hour, 2)

    def test_dst_spring_forward(self):
        start = utc(2027, 3, 28, 0, 50)  # 00:50 GMT; the clocks go forward at 01:00 GMT
        change = utc(2027, 3, 28, 1, 0)
        self.start(start, speed=60.0)
        self.wait_state("running")
        self.assertLess(self.s.vnow(), change)
        self.s.set_speed(300.0)
        self.wait_sim(utc(2027, 3, 28, 1, 10))  # 02:10 BST
        self.wait_state("running")
        self.assertOnTime()
        self.assertEqual(time.localtime(self.s.vnow()).tm_hour, 2)

if __name__ == "__main__":
    unittest.main()
