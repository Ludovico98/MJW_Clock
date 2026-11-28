"""Pure position logic: targets, the step-or-wait rule, marks, daylight saving."""
import calendar
import os
import time
import unittest
from types import SimpleNamespace

import clocklogic as cl


def _hand(name, turn, marks, offset=0):
    return cl.HandSettings(
        name=name, step=1, dir=2, enable=3, switch=4,
        steps_per_turn=turn, marks_per_turn=marks, home_offset_steps=offset,
        wait_limit_minutes=5 if name == "minute" else 65, release_limit_steps=1000)


def _tm(h, m, s):
    return SimpleNamespace(tm_hour=h, tm_min=m, tm_sec=s)


def _target(hand, h, m, s):
    return cl.target_pos(hand, cl.hand_fraction(hand.name, _tm(h, m, s)))


class TargetTest(unittest.TestCase):
    def test_targets_at_known_times(self):
        minute = _hand("minute", 3600, 1)
        self.assertEqual(_target(minute, 0, 15, 0), 900.0)
        self.assertEqual(_target(minute, 0, 59, 59), 3599.0)
        hour = _hand("hour", 43200, 12)
        self.assertEqual(_target(hour, 15, 30, 0), 12600.0)
        self.assertEqual(_target(hour, 12, 0, 0), 0.0)

    def test_target_wraps_and_offset(self):
        minute = _hand("minute", 3600, 1, offset=100)
        self.assertEqual(_target(minute, 0, 59, 59), (100 + 3599) % 3600)
        self.assertEqual(_target(minute, 0, 59, 59), 99.0)
        odd = _hand("minute", 47087.1, 1)
        for second in range(3600):
            t = _target(odd, 7, second // 60, second % 60)
            self.assertGreaterEqual(t, 0)
            self.assertLess(t, 47087.1)


class DecideTest(unittest.TestCase):
    def test_decide_step_wait_none(self):
        minute = _hand("minute", 3600, 1)
        d = cl.decide(minute, 900, 960)
        self.assertEqual((d.action, d.steps), ("step", 60))
        d = cl.decide(minute, 960, 900)
        self.assertEqual(d.action, "wait")
        self.assertAlmostEqual(d.ahead_minutes, 1.0)
        self.assertEqual(cl.decide(minute, 900, 900).action, "none")

    def test_decide_wait_limit_edges(self):
        hour = _hand("hour", 43200, 12)  # 60 steps per hour-hand minute
        self.assertEqual(cl.decide(hour, 10000 + 65 * 60, 10000).action, "wait")
        d = cl.decide(hour, 10000 + 65 * 60 + 60, 10000)
        self.assertEqual((d.action, d.steps), ("step", 43200 - 3960))

    def test_decide_long_way_when_far_ahead(self):
        hour = _hand("hour", 43200, 12)
        d = cl.decide(hour, 20000 + 7200, 20000)
        self.assertEqual((d.action, d.steps), ("step", 43200 - 7200))

    def test_needs_fast(self):
        minute = _hand("minute", 3600, 1)  # one step per second
        self.assertEqual(cl.steps_per_second(minute), 1.0)
        self.assertFalse(cl.needs_fast(minute, 5, 5))
        self.assertTrue(cl.needs_fast(minute, 6, 5))


class MarkTest(unittest.TestCase):
    def test_nearest_mark_and_gap(self):
        hour = _hand("hour", 43200, 12)
        self.assertEqual(cl.mark_spacing(hour), 3600.0)
        j, gap = cl.nearest_mark(hour, 3610)
        self.assertEqual(j, 1)
        self.assertAlmostEqual(gap, 10.0)
        j, gap = cl.nearest_mark(hour, 43190)
        self.assertEqual(j, 0)
        self.assertAlmostEqual(gap, -10.0)

    def test_mark_at_start(self):
        hour = _hand("hour", 43200, 12)
        self.assertEqual(cl.mark_at_start(hour, True, 4), 4)
        self.assertEqual(cl.mark_at_start(hour, False, 4), 5)
        self.assertEqual(cl.mark_at_start(hour, False, 11), 0)
        self.assertIsNone(cl.mark_at_start(hour, False, None))
        self.assertIsNone(cl.mark_at_start(hour, True, None))
        minute = _hand("minute", 3600, 1)
        self.assertEqual(cl.mark_at_start(minute, True, None), 0)
        self.assertEqual(cl.mark_at_start(minute, False, None), 0)
        self.assertEqual(cl.mark_at_start(minute, False, 0), 0)

    def test_reference_mark(self):
        hour = _hand("hour", 43200, 12)
        self.assertEqual(cl.reference_mark(hour, 12), 0)
        self.assertEqual(cl.reference_mark(hour, 3), 3)
        self.assertEqual(cl.reference_mark(hour, 11), 11)

    def test_shown_time(self):
        minute = _hand("minute", 3600, 1)
        hour = _hand("hour", 43200, 12)
        self.assertEqual(cl.shown_time(minute, 900, hour, 3600 * 3 + 900), "03:15")
        self.assertEqual(cl.shown_time(minute, 0, hour, 0), "12:00")


class SpreadTest(unittest.TestCase):
    def test_spread(self):
        slices = cl.spread({"minute": 13, "hour": 1})
        self.assertEqual(len(slices), 13)
        self.assertEqual(sum(s.count("minute") for s in slices), 13)
        self.assertEqual(sum(s.count("hour") for s in slices), 1)
        self.assertEqual(cl.spread({}), [])
        self.assertEqual(cl.spread({"minute": 0}), [])


@unittest.skipUnless(hasattr(time, "tzset"), "time.tzset is not available")
class DaylightSavingTest(unittest.TestCase):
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

    def _hour_target(self, hand, utc):
        tm = time.localtime(calendar.timegm(utc + (0, 0, 0)))
        return cl.target_pos(hand, cl.hand_fraction("hour", tm)), tm

    def test_dst_spring_forward_and_fall_back(self):
        hour = _hand("hour", 43200, 12)
        before, tm1 = self._hour_target(hour, (2027, 3, 28, 0, 59, 0))
        after, tm2 = self._hour_target(hour, (2027, 3, 28, 1, 0, 0))
        self.assertEqual((tm1.tm_hour, tm1.tm_min, tm2.tm_hour, tm2.tm_min), (0, 59, 2, 0))
        d = cl.decide(hour, before, after)
        self.assertEqual((d.action, d.steps), ("step", 61 * 60))

        before, tm1 = self._hour_target(hour, (2027, 10, 31, 0, 59, 0))
        after, tm2 = self._hour_target(hour, (2027, 10, 31, 1, 0, 0))
        self.assertEqual((tm1.tm_hour, tm1.tm_min, tm2.tm_hour, tm2.tm_min), (1, 59, 1, 0))
        d = cl.decide(hour, before, after)
        self.assertEqual(d.action, "wait")
        self.assertAlmostEqual(d.ahead_minutes, 59.0, delta=0.01)


if __name__ == "__main__":
    unittest.main()
