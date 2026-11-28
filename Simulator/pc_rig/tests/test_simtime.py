"""Tests for simtime: Python's time module following the session's simulated clock."""
import threading
import time
import unittest

import simtime
from tests.support import START_V, make_session


class SimTimeTest(unittest.TestCase):

    def setUp(self):
        self.real_time_function = time.time
        self.real_sleep_function = time.sleep
        self.real_strftime_function = time.strftime
        self.s = make_session(self, speed=1000)
        self.addCleanup(simtime.uninstall)  # runs before the session is closed

    def start_thread(self, target):
        thread = threading.Thread(target=target)
        thread.daemon = True
        thread.start()
        self.addCleanup(thread.join, 5)
        return thread

    def test_strftime_reads_simulated_clock(self):
        simtime.install(self.s)
        self.assertEqual(time.strftime("%H:%M"), "11:58")

    def test_time_functions_follow_session(self):
        simtime.install(self.s)
        self.assertAlmostEqual(time.time(), START_V, delta=5)
        self.assertAlmostEqual(time.time_ns() / 1e9, START_V, delta=5)
        self.assertEqual(time.localtime().tm_hour, 11)
        self.assertEqual(time.strftime("%H:%M:%S", time.localtime(START_V)), "11:58:30")
        self.assertIn("11:58:", time.ctime())
        self.assertIn("11:58:", time.asctime(time.localtime()))
        self.assertEqual(time.gmtime().tm_year, 2026)

    def test_from_time_import_sleep_after_install_is_patched(self):
        simtime.install(self.s)
        from time import sleep
        self.assertIs(sleep, time.sleep)
        self.assertIsNot(sleep, self.real_sleep_function)

    def test_sleep_waits_simulated_seconds(self):
        simtime.install(self.s)
        v_before, r_before = self.s.vnow(), time.perf_counter()
        time.sleep(30)
        self.assertAlmostEqual(self.s.vnow() - v_before, 30, delta=2)
        self.assertLess(time.perf_counter() - r_before, 1.0)

    def test_many_small_sleeps_keep_schedule(self):
        simtime.install(self.s)
        v_before = self.s.vnow()
        for _ in range(200):
            time.sleep(0.07074)
        self.assertAlmostEqual(self.s.vnow() - v_before, 14.148, delta=0.3)

    def test_overloaded_thread_reports_lost_time(self):
        lost = []
        self.s.set_speed(20000)
        simtime.install(self.s, on_lost=lost.append)
        for _ in range(2000):
            time.sleep(0.001)
        self.assertGreater(sum(lost), 0)

    def test_long_real_gap_is_idle_not_lost(self):
        lost = []
        self.s.set_speed(10)
        simtime.install(self.s, on_lost=lost.append)
        time.sleep(0.01)
        simtime.real_sleep(0.5)  # 5 simulated seconds, 0.5 real seconds outside sleep()
        time.sleep(0.01)
        self.assertEqual(lost, [])

    def test_short_real_stall_at_high_speed_is_lost(self):
        lost = []
        self.s.set_speed(1200)
        simtime.install(self.s, on_lost=lost.append)
        time.sleep(0.01)
        simtime.real_sleep(0.005)  # about 6 simulated seconds, but only 5 ms real
        time.sleep(0.01)
        self.assertEqual(len(lost), 1)
        self.assertGreater(lost[0], simtime.IDLE_V)

    def test_on_call_runs_on_every_patched_call(self):
        calls = []
        simtime.install(self.s, on_call=lambda: calls.append(1))
        time.strftime("%H")
        time.time()
        time.sleep(0)
        self.assertEqual(len(calls), 3)

    def test_pause_blocks_sleep(self):
        simtime.install(self.s)
        self.s.set_speed(0)
        thread = self.start_thread(lambda: time.sleep(1))
        thread.join(0.2)
        self.assertTrue(thread.is_alive())
        self.s.set_speed(1000)
        thread.join(5)
        self.assertFalse(thread.is_alive())

    def test_time_jump_keeps_remaining_sleep(self):
        self.s.set_speed(100)
        simtime.install(self.s)
        thread = self.start_thread(lambda: time.sleep(10))
        simtime.real_sleep(0.03)
        self.s.set_time(self.s.vnow() - 3600)
        thread.join(0.3)
        self.assertFalse(thread.is_alive())

    def test_sleep_keeps_real_contract_for_bad_input(self):
        simtime.install(self.s)
        with self.assertRaisesRegex(ValueError, "sleep length must be non-negative"):
            time.sleep(-1)
        time.sleep(0)

    def test_monotonic_and_perf_counter_stay_real(self):
        monotonic, perf_counter = time.monotonic, time.perf_counter
        simtime.install(self.s)
        self.assertIs(time.monotonic, monotonic)
        self.assertIs(time.perf_counter, perf_counter)

    def test_uninstall_restores_real_time(self):
        simtime.install(self.s)
        simtime.uninstall()
        self.assertIs(time.time, self.real_time_function)
        self.assertIs(time.sleep, self.real_sleep_function)
        self.assertIs(time.strftime, self.real_strftime_function)
        simtime.uninstall()  # twice is harmless


if __name__ == "__main__":
    unittest.main()
