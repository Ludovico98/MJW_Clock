"""The service state machine against a fake disc and a simulated clock."""
import calendar
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import clockd
import clockio
from clocklogic import MINUTES_PER_TURN
from tests.fakehw import FakeClock, disc, make_gpio, make_settings

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SETTINGS = make_settings()
MIN_TURN = SETTINGS.hands["minute"].steps_per_turn
HR_TURN = SETTINGS.hands["hour"].steps_per_turn
HR_SPACING = HR_TURN / 12.0


def utc(y, mo, d, h=0, mi=0, s=0):
    return calendar.timegm((y, mo, d, h, mi, s, 0, 0, 0))


def wrap(diff, full):
    return (diff + full / 2.0) % full - full / 2.0


class Harness(object):
    """A Clockd on fake hardware. The minute disc starts just before its mark by default, so
    homing it is quick."""

    def __init__(self, start, until, settings=None, marks=None, synced=None,
                 localtime_fn=time.gmtime, **gpio_args):
        self._tmp = tempfile.TemporaryDirectory()
        self.rdir = os.path.join(self._tmp.name, "run")
        self.sdir = os.path.join(self._tmp.name, "state")
        os.makedirs(self.rdir)
        self.settings = settings or make_settings()
        self.clock = FakeClock(start, localtime_fn=localtime_fn, until=until)
        gpio_args.setdefault("minute_pos", MIN_TURN - 100)
        self.gpio = make_gpio(self.settings, **gpio_args)
        if marks is not None:
            clockio.save_marks(self.sdir, marks)
        self.logs = []
        self.statuses = []
        self.service = clockd.Clockd(self.settings, self.gpio, self.clock, self.rdir, self.sdir,
                                     synced or (lambda: True), log=self._log)

    def _log(self, message):
        self.logs.append((self.clock.time(), message))

    def run(self):
        real = clockio.write_status

        def record(rdir, status):
            self.statuses.append(dict(status))
            real(rdir, status)

        with mock.patch.object(clockio, "write_status", side_effect=record):
            try:
                self.service.run()
            except FakeClock.Done:
                pass

    def close(self):
        self._tmp.cleanup()

    def disc(self, name):
        return disc(self.gpio, self.settings, name)

    def reading(self, name):
        d = self.disc(name)
        return (d.pos % d.steps_per_turn) / d.steps_per_turn * MINUTES_PER_TURN[name]

    def expected(self, name):
        tm = self.clock.localtime()
        minutes = tm.tm_min + tm.tm_sec / 60.0
        return minutes if name == "minute" else (tm.tm_hour % 12) * 60 + minutes

    def error(self, name):
        """Minutes between where the real hand points and the local time."""
        return wrap(self.reading(name) - self.expected(name), MINUTES_PER_TURN[name])

    def motors_off(self):
        return not any(self.gpio.enabled(self.settings.hands[n].enable) for n in ("minute", "hour"))

    def when(self, cond, fn, every=1.0):
        """Run fn() once, at the first poll (every `every` simulated seconds) where cond() holds."""
        def hook():
            if cond():
                fn()
            else:
                self.clock.at(self.clock.time() + every, hook)
        self.clock.at(self.clock.time() + every, hook)

    def send(self, cmd, **fields):
        clockio.send_command(self.rdir, cmd, **fields)

    def log_text(self):
        return "\n".join(m for _, m in self.logs)

    def homing_times(self):
        return [t for t, m in self.logs if m.startswith("homing")]


class ServiceTest(unittest.TestCase):
    def harness(self, *args, **kwargs):
        h = Harness(*args, **kwargs)
        self.addCleanup(h.close)
        return h

    def assertOnTime(self, h, minute_tol=0.2, hour_tol=1.0):
        self.assertLess(abs(h.error("minute")), minute_tol, "minute hand off by %.2f min" % h.error("minute"))
        self.assertLess(abs(h.error("hour")), hour_tol, "hour hand off by %.2f min" % h.error("hour"))

    def test_cold_start_reaches_time(self):
        start = utc(2027, 6, 1, 15, 20, 0)
        h = self.harness(start, start + 300, marks={"minute": 0, "hour": 2},
                         minute_pos=1000.0, hour_pos=2.5 * HR_SPACING)
        h.run()
        self.assertEqual(h.service.state, clockd.RUNNING)
        self.assertOnTime(h)
        status = clockio.read_status(h.rdir)
        self.assertEqual(status["state"], clockd.RUNNING)
        self.assertIn(status["shown"], ("03:24", "03:25"))
        self.assertEqual(status["pid"], os.getpid())

    def test_cold_start_hour_hand_ahead_goes_long_way(self):
        start = utc(2027, 6, 1, 15, 20, 0)  # the hour disc homes to the 4 o'clock mark: 40 min ahead
        h = self.harness(start, start + 300, marks={"minute": 0, "hour": 3}, hour_pos=3.5 * HR_SPACING)
        h.run()
        self.assertEqual(h.service.state, clockd.RUNNING)
        self.assertOnTime(h)
        self.assertGreater(h.disc("hour").forward_steps, 10 * 60 * HR_TURN / 720)

    def test_start_with_short_real_hour_turn_settles(self):
        # The real hour disc is 0.3% shorter than settings.json says (the numbers are not measured
        # yet). Each mark then comes a little early; start-up must not keep going round.
        start = utc(2027, 6, 1, 15, 20)
        real_turn = HR_TURN * (1 - 0.003)
        h = self.harness(start, start + 1800, marks={"minute": 0, "hour": 3},
                         hour_pos=3.5 * real_turn / 12, hour_turn=real_turn)
        h.run()
        self.assertEqual(h.service.state, clockd.RUNNING)
        self.assertLess(h.disc("hour").forward_steps / real_turn, 1.5)  # at most one trip the long way
        self.assertLess(abs(h.error("hour")), 1.0)

    def test_start_hour_hand_just_ahead_waits_instead_of_a_full_turn(self):
        start = utc(2027, 6, 1, 15, 59)  # the hour disc homes to the 4 o'clock mark: 1 min ahead
        h = self.harness(start, start + 300, marks={"minute": 0, "hour": 3}, hour_pos=3.5 * HR_SPACING)
        h.run()
        self.assertEqual(h.service.state, clockd.RUNNING)
        self.assertLess(h.disc("hour").forward_steps, 0.2 * HR_TURN)
        self.assertOnTime(h)

    def _resync_during_homing(self, hour_pos, trigger):
        """Re-sync pressed at the exact step where trigger() holds, picked up by the next tick."""
        start = utc(2027, 6, 1, 15, 40)
        h = self.harness(start, start + 600, marks={"minute": 0, "hour": 2}, hour_pos=hour_pos)
        svc = h.service
        real_step = svc.driver.step
        fired = []

        def step(names, forward=True, hold=None):
            edges = real_step(names, forward, hold)
            if not fired and trigger(svc, names, forward, edges):
                fired.append(h.clock.time())
                h.send("resync")
                svc._last_tick = None  # the once-a-second tick comes round right now
            return edges

        svc.driver.step = step
        h.run()
        self.assertTrue(fired)
        return h

    def test_resync_at_the_homing_edge_keeps_the_right_hour(self):
        h = self._resync_during_homing(
            2.5 * HR_SPACING,  # between the 2 and 3 o'clock marks: homing finds the 3
            lambda svc, names, forward, edges: "hour" in edges and svc.driver.hands["hour"].pos is None)
        self.assertEqual(h.service.state, clockd.RUNNING)
        self.assertOnTime(h)
        self.assertEqual(clockio.load_marks(h.sdir, h.settings)["hour"], 3)

    def test_resync_right_after_backing_off_keeps_the_right_hour(self):
        h = self._resync_during_homing(
            2 * HR_SPACING + 50,  # inside the 2 o'clock mark: homing backs off first
            lambda svc, names, forward, edges: names == ["hour"] and not forward
            and not svc.driver.hands["hour"].prev_low)
        self.assertEqual(h.service.state, clockd.RUNNING)
        self.assertOnTime(h)

    def test_needs_reference_then_set_reference(self):
        start = utc(2027, 6, 1, 15, 20, 0)
        h = self.harness(start, start + 400, hour_pos=2.5 * HR_SPACING)
        seen = {}

        def parked():
            seen["off"] = h.motors_off()
            d = h.disc("hour")
            seen["hour"] = int(round(d.pos / (d.steps_per_turn / 12.0))) % 12 or 12
            h.send("set-reference", hour=seen["hour"])

        h.when(lambda: h.service.state == clockd.NEEDS_REF, parked)
        h.run()
        self.assertTrue(seen["off"])
        self.assertEqual(seen["hour"], 3)
        self.assertEqual(h.service.state, clockd.RUNNING)
        self.assertOnTime(h)
        self.assertEqual(clockio.load_marks(h.sdir, h.settings), {"minute": 0, "hour": 3})

    def test_bad_marks_file_means_needs_reference(self):
        start = utc(2027, 6, 1, 15, 20, 0)
        h = self.harness(start, start + 200, hour_pos=2.5 * HR_SPACING)
        os.makedirs(h.sdir)
        with open(os.path.join(h.sdir, clockio.MARKS_FILE), "w", encoding="utf-8") as fh:
            fh.write('{"hour": "x"}')
        h.run()
        self.assertEqual(h.service.state, clockd.NEEDS_REF)
        self.assertTrue(h.motors_off())

    def test_set_reference_refused_while_running(self):
        start = utc(2027, 6, 1, 15, 20, 0)
        h = self.harness(start, start + 300, marks={"minute": 0, "hour": 2}, hour_pos=2.5 * HR_SPACING)
        h.when(lambda: h.service.state == clockd.RUNNING, lambda: h.send("set-reference", hour=3))
        h.run()
        self.assertIn("refused", h.log_text())
        self.assertEqual(h.service.state, clockd.RUNNING)
        self.assertOnTime(h)

    def test_waits_for_time_sync(self):
        start = utc(2027, 6, 1, 15, 0, 0)
        box = {}
        h = self.harness(start, start + 300, marks={"minute": 0, "hour": 2}, hour_pos=2.5 * HR_SPACING,
                         synced=lambda: box["h"].clock.time() >= start + 25)
        box["h"] = h
        seen = {}

        def at_20():
            seen["state"] = clockio.read_status(h.rdir)["state"]
            seen["moved"] = sum(d.forward_steps + d.backward_steps for d in h.gpio.discs)

        h.clock.at(start + 20, at_20)
        h.run()
        self.assertEqual(seen["state"], clockd.SYNC)
        self.assertEqual(seen["moved"], 0)
        self.assertEqual(h.service.state, clockd.RUNNING)
        self.assertOnTime(h)

    def test_never_synced_never_moves(self):
        start = utc(2027, 6, 1, 15, 0, 0)
        h = self.harness(start, start + 120, marks={"minute": 0, "hour": 2}, hour_pos=2.5 * HR_SPACING,
                         synced=lambda: False)
        h.run()
        self.assertEqual(h.service.state, clockd.SYNC)
        self.assertEqual(sum(d.forward_steps + d.backward_steps for d in h.gpio.discs), 0)
        self.assertEqual((h.disc("minute").pos, h.disc("hour").pos), (MIN_TURN - 100, 2.5 * HR_SPACING))
        self.assertTrue(h.motors_off())

    def _slipping_minute_disc(self, slip):
        start = utc(2027, 6, 1, 15, 20, 0)
        h = self.harness(start, utc(2027, 6, 1, 16, 10, 0), marks={"minute": 0, "hour": 2},
                         hour_pos=2.5 * HR_SPACING, minute_turn=MIN_TURN + slip)
        h.run()
        return h

    def test_switch_check_corrects_gap(self):
        h = self._slipping_minute_disc(150)
        gap = h.service.driver.hands["minute"].last_check["gap_steps"]
        self.assertTrue(140 <= abs(gap) <= 160, gap)
        self.assertLess(abs(h.error("minute")), 0.3)
        self.assertEqual(h.service.state, clockd.RUNNING)
        self.assertNotIn("warning", h.log_text())

    def test_large_gap_logs_warning(self):
        h = self._slipping_minute_disc(400)
        self.assertIn("warning: minute switch check", h.log_text())
        self.assertLess(abs(h.error("minute")), 0.3)

    def test_stop_and_start(self):
        start = utc(2027, 6, 1, 15, 0, 0)
        h = self.harness(start, start + 600, marks={"minute": 0, "hour": 2}, hour_pos=2.5 * HR_SPACING)
        seen = {}

        def stop():
            h.send("stop")
            h.clock.at(h.clock.time() + 5, stopped)

        def stopped():
            seen["state"] = h.service.state
            seen["off"] = h.motors_off()
            seen["pos"] = (h.disc("minute").pos, h.disc("hour").pos)
            h.clock.at(h.clock.time() + 60, still)

        def still():
            seen["still"] = (h.disc("minute").pos, h.disc("hour").pos) == seen["pos"]
            seen["start_t"] = h.clock.time()
            h.send("start")

        h.when(lambda: h.service.state == clockd.RUNNING, stop)
        h.run()
        self.assertEqual(seen["state"], clockd.STOPPED)
        self.assertTrue(seen["off"])
        self.assertTrue(seen["still"])
        times = h.homing_times()
        self.assertEqual(len(times), 2)
        self.assertGreaterEqual(times[1], seen["start_t"])
        self.assertEqual(h.service.state, clockd.RUNNING)
        self.assertOnTime(h)

    def test_status_fresh_and_stop_honoured_during_long_move(self):
        start = utc(2027, 6, 1, 2, 50, 0)  # the hour disc homes to 4:00: 70 min ahead, the long way
        h = self.harness(start, start + 40, marks={"minute": 0, "hour": 3}, hour_pos=3.5 * HR_SPACING)
        seen = {}

        def stop():
            seen["state"] = h.service.state
            seen["t"] = h.clock.time()
            h.send("stop")

        h.clock.at(start + 15, stop)
        h.run()
        self.assertEqual(seen["state"], clockd.MOVING)
        moving = [s["updated"] for s in h.statuses if s["state"] == clockd.MOVING]
        self.assertGreater(len(moving), 5)
        self.assertLessEqual(max(b - a for a, b in zip(moving, moving[1:])), 1.5)
        first_stopped = min(s["updated"] for s in h.statuses if s["state"] == clockd.STOPPED)
        self.assertLessEqual(first_stopped - seen["t"], 1.5)
        self.assertEqual(h.service.state, clockd.STOPPED)
        self.assertTrue(h.motors_off())

    def test_homing_error_retries(self):
        start = utc(2027, 6, 1, 15, 0, 0)
        settings = make_settings(retry_seconds=30)
        h = self.harness(start, start + 260, settings=settings, marks={"minute": 0, "hour": 2},
                         hour_width=0)
        seen = {}

        def resync():
            seen["t"] = h.clock.time()
            h.send("resync")

        def second_error():
            return h.service.state == clockd.ERROR and len(h.homing_times()) == 2

        h.when(second_error, resync)
        h.run()
        errors = [s["message"] for s in h.statuses if s["state"] == clockd.ERROR]
        self.assertTrue(errors)
        self.assertIn("hour switch not found", errors[0])
        times = h.homing_times()
        self.assertEqual(len(times), 3, h.log_text())
        error_at = [t for t, m in h.logs if m.startswith("error:")]
        self.assertAlmostEqual(times[1] - error_at[0], 30, delta=1.5)  # the 5-minute retry (30 s here)
        self.assertLess(times[2] - seen["t"], 2.0)  # a resync retries at once
        self.assertTrue(h.motors_off() or h.service.state == clockd.HOMING)

    def test_time_jump_back_two_hours_fast_forwards(self):
        start = utc(2027, 6, 1, 15, 0, 0)
        h = self.harness(start, start + 400, marks={"minute": 0, "hour": 2}, hour_pos=2.5 * HR_SPACING)
        seen = {}

        def jump():
            seen["t"] = h.clock.time()
            seen["hour_steps"] = h.disc("hour").forward_steps
            h.clock.shift(-7200)
            h.clock.at(h.clock.time() + 120, check)

        def check():
            seen["error"] = h.error("hour")
            seen["travel"] = h.disc("hour").forward_steps - seen["hour_steps"]
            seen["states"] = [s["state"] for s in h.statuses if s["updated"] < seen["t"] - 7000]
            h.clock.until = h.clock.time()

        h.when(lambda: h.service.state == clockd.RUNNING and h.clock.time() > start + 20, jump)
        h.run()
        self.assertLess(abs(seen["error"]), 1.0)
        self.assertGreater(seen["travel"], 9 * 60 * HR_TURN / 720)
        self.assertGreater(len(seen["states"]), 60)  # status still written after the clock went back
        self.assertNotIn(clockd.DST, seen["states"])

    def test_main_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            stub = os.path.join(tmp, "stub")  # never the real RPi.GPIO, even if a check failed
            os.makedirs(os.path.join(stub, "RPi"))
            with open(os.path.join(stub, "RPi", "__init__.py"), "w", encoding="utf-8") as fh:
                fh.write("raise SystemExit(99)  # reached the GPIO import\n")

            def run_main(env_extra, args):
                env = dict(os.environ)
                env.pop("MJW_RIG_DIR", None)
                env.update(env_extra)
                env["PYTHONPATH"] = stub
                code = "import sys, clockd; sys.exit(clockd.main(%r))" % (args,)
                return subprocess.run([sys.executable, "-c", code], cwd=APP_DIR, env=env,
                                      capture_output=True, text=True, timeout=60)

            rdir, sdir = os.path.join(tmp, "run"), os.path.join(tmp, "state")
            lock_path = os.path.join(tmp, "mjw-clock.lock")
            dirs = {"MJW_CLOCK_RUN_DIR": rdir, "MJW_CLOCK_STATE_DIR": sdir, "MJW_CLOCK_LOCK": lock_path}
            if not platform.machine().lower().startswith(("arm", "aarch64")):
                out = run_main(dirs, [])
                self.assertEqual(out.returncode, 2, out.stderr)
                self.assertIn("rig.py", out.stderr)

            bad = os.path.join(tmp, "bad.json")
            with open(bad, "w", encoding="utf-8") as fh:
                fh.write('{"time_zone": ')
            rig = dict(dirs, MJW_RIG_DIR=tmp)
            out = run_main(rig, ["--settings", bad])
            self.assertEqual(out.returncode, 2, out.stderr)
            self.assertIn("settings.json:", out.stderr)
            status = clockio.read_status(rdir)
            self.assertEqual(status["state"], clockd.ERROR)
            self.assertIn("settings.json:", status["message"])

            good = os.path.join(tmp, "good.json")
            with open(clockio.SETTINGS_PATH, encoding="utf-8") as src, open(good, "w", encoding="utf-8") as dst:
                json.dump(json.load(src), dst)
            lock = clockio.acquire_lock(lock_path)
            try:
                out = run_main(rig, ["--settings", good])
                self.assertEqual(out.returncode, 3, out.stderr)
                self.assertIn("already running", out.stderr)
                # a foreground run with another run folder is still locked out
                other = dict(rig, MJW_CLOCK_RUN_DIR=os.path.join(tmp, "other-run"))
                out = run_main(other, ["--settings", good])
                self.assertEqual(out.returncode, 3, out.stderr)
            finally:
                lock.close()


@unittest.skipUnless(hasattr(time, "tzset"), "time.tzset is not available")
class DaylightSavingServiceTest(unittest.TestCase):
    def setUp(self):
        self._old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "Europe/London"
        time.tzset()

    def tearDown(self):
        if self._old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self._old_tz
        time.tzset()

    def harness(self, *args, **kwargs):
        h = Harness(*args, localtime_fn=time.localtime, **kwargs)
        self.addCleanup(h.close)
        return h

    def test_dst_fall_back_waits_then_runs(self):
        # 01:50 BST; the hour disc homes to the 2 o'clock mark
        h = self.harness(utc(2027, 10, 31, 0, 50), utc(2027, 10, 31, 2, 10),
                         marks={"minute": 0, "hour": 1}, hour_pos=1.5 * HR_SPACING)
        h.run()
        states = [s["state"] for s in h.statuses]
        self.assertIn(clockd.DST, states)
        dst_times = [s["updated"] for s in h.statuses if s["state"] == clockd.DST]
        self.assertGreaterEqual(min(dst_times), utc(2027, 10, 31, 1, 0))  # only after the change
        self.assertEqual(h.service.state, clockd.RUNNING)
        self.assertLess(abs(h.error("hour")), 1.0)
        self.assertLess(abs(h.error("minute")), 0.2)
        tm = h.clock.localtime()
        self.assertEqual((tm.tm_hour, tm.tm_min), (2, 10))

    def test_dst_spring_forward_catches_up(self):
        # 00:50 GMT; the hour disc homes to the 1 o'clock mark
        h = self.harness(utc(2027, 3, 28, 0, 50), utc(2027, 3, 28, 1, 10),
                         marks={"minute": 0, "hour": 0}, hour_pos=0.5 * HR_SPACING)
        h.run()
        self.assertEqual(h.service.state, clockd.RUNNING)
        tm = h.clock.localtime()
        self.assertEqual((tm.tm_hour, tm.tm_min), (2, 10))
        self.assertLess(abs(h.error("hour")), 1.0)
        self.assertLess(abs(h.error("minute")), 0.2)


if __name__ == "__main__":
    unittest.main()
