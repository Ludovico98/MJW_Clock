"""GPIO driver: stepping, homing on the switch marks, edge detection."""
import os
import subprocess
import sys
import unittest

import clockd
from tests.fakehw import FakeClock, disc, make_gpio, make_settings

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Ticks(object):
    def __init__(self):
        self.count = 0

    def __call__(self):
        self.count += 1


class DriverTest(unittest.TestCase):
    def make(self, settings=None, **gpio_args):
        self.settings = settings or make_settings()
        self.gpio = make_gpio(self.settings, **gpio_args)
        self.clock = FakeClock(0)
        self.edges = []
        self.driver = clockd.Driver(self.gpio, self.clock, self.settings, self.edges.append)
        self.driver.setup()
        return self.driver

    def test_import_does_not_load_rpi(self):
        out = subprocess.run([sys.executable, "-c", "import sys, clockd; print('RPi' in sys.modules)"],
                             cwd=APP_DIR, capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), "False")

    def test_setup_leaves_motors_disabled(self):
        self.make()
        for name in ("minute", "hour"):
            self.assertFalse(self.gpio.enabled(self.settings.hands[name].enable))

    def test_home_from_high_finds_next_edge(self):
        driver = self.make(minute_pos=1000.0)
        ticks = Ticks()
        was_low = driver.home("minute", ticks)
        d = disc(self.gpio, self.settings, "minute")
        self.assertFalse(was_low)
        self.assertLess(d.pos % 47087.1, 1)
        self.assertTrue(driver.hands["minute"].switch_low())
        self.assertIsNone(driver.hands["minute"].pos)
        # a tick after every step except the one that finds the edge: the caller records the
        # mark before any command can land
        self.assertEqual(ticks.count, d.forward_steps + d.backward_steps - 1)
        self.assertEqual(d.backward_steps, 0)
        self.assertFalse(self.gpio.enabled(self.settings.hands["hour"].enable))

    def test_home_from_low_backs_off_first(self):
        driver = self.make(hour_pos=50.0)
        was_low = driver.home("hour", Ticks())
        d = disc(self.gpio, self.settings, "hour")
        self.assertTrue(was_low)
        self.assertGreater(d.backward_steps, 0)
        self.assertLess(d.pos % (45641.8 / 12), 1)
        self.assertTrue(driver.hands["hour"].switch_low())

    def test_home_switch_not_found(self):
        driver = self.make(hour_width=0)
        with self.assertRaises(clockd.HomingError) as ctx:
            driver.home("hour", Ticks())
        self.assertIn("hour switch not found", str(ctx.exception))

    def test_home_switch_stuck(self):
        driver = self.make(hour_width=5000)  # wider than the 3803-step spacing: always closed
        with self.assertRaises(clockd.HomingError) as ctx:
            driver.home("hour", Ticks())
        self.assertIn("hour switch stuck", str(ctx.exception))
        self.assertEqual(disc(self.gpio, self.settings, "hour").backward_steps,
                         self.settings.hands["hour"].release_limit_steps)

    def test_edges_only_forward_and_pos_wraps(self):
        driver = self.make(minute_pos=2000.0, hour_pos=400.0)  # hour disc just past mark 0
        driver.enable("minute", True)
        driver.enable("hour", True)
        minute = driver.hands["minute"]
        minute.pos = 47087.1 - 1
        driver.step(["minute"])
        self.assertAlmostEqual(minute.pos % 47087.1, 0.0)
        driver.step(["hour"], forward=False)  # back onto the mark: not an edge
        self.assertTrue(driver.hands["hour"].switch_low())
        self.assertEqual(self.edges, [])
        driver.step(["hour"])  # forward off the mark again
        driver.step(["hour"], forward=False)
        self.assertEqual(self.edges, [])
        driver.step(["hour"])
        driver.step(["hour"])  # still off the mark, then a full spacing forward: one edge
        for _ in range(4000):
            driver.step(["hour"])
        self.assertEqual([h.hs.name for h in self.edges], ["hour"])

    def test_step_returns_forward_edges(self):
        driver = self.make(hour_pos=-1.0)  # one step before mark 0
        driver.enable("hour", True)
        self.assertEqual(driver.step(["hour"]), ["hour"])
        self.assertEqual(driver.step(["hour"]), [])

    def test_run_steps_fast_moves_both(self):
        driver = self.make(minute_pos=1000.0, hour_pos=1000.0)
        driver.enable("minute", True)
        driver.enable("hour", True)
        ticks = Ticks()
        driver.run_steps({"minute": 500, "hour": 20}, ticks)
        self.assertEqual(disc(self.gpio, self.settings, "minute").forward_steps, 500)
        self.assertEqual(disc(self.gpio, self.settings, "hour").forward_steps, 20)
        self.assertEqual(ticks.count, 500)
        self.assertAlmostEqual(self.clock.time(), 500 * 2 * self.settings.fast_delay)

    def test_run_steps_tracking_spread_over_seconds(self):
        driver = self.make(minute_pos=1000.0, hour_pos=1000.0)
        driver.enable("minute", True)
        driver.enable("hour", True)
        driver.run_steps({"minute": 13, "hour": 1}, Ticks(), seconds=1.0)
        self.assertGreaterEqual(self.clock.time(), 0.95)
        self.assertLessEqual(self.clock.time(), 1.1)
        self.assertEqual(disc(self.gpio, self.settings, "minute").forward_steps, 13)
        self.assertEqual(disc(self.gpio, self.settings, "hour").forward_steps, 1)

    def test_run_steps_nothing_to_do(self):
        driver = self.make()
        driver.run_steps({"minute": 0}, Ticks())
        driver.run_steps({}, Ticks(), seconds=1.0)
        self.assertEqual(self.clock.time(), 0.0)

    def test_cleanup_disables_and_cleans(self):
        driver = self.make()
        driver.enable("minute", True)
        driver.enable("hour", True)
        driver.cleanup()
        self.assertTrue(self.gpio.cleaned)
        for name in ("minute", "hour"):
            self.assertFalse(self.gpio.enabled(self.settings.hands[name].enable))
        driver.cleanup()  # a second cleanup on a cleaned-up GPIO does not raise


if __name__ == "__main__":
    unittest.main()
