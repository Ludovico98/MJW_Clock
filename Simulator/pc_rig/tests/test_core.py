"""Tests for rigcore: hardware file, simulated clock, pins, motors, switch marks, shared lock."""
import mmap
import os
import struct
import subprocess
import sys
import threading
import time
import unittest

import rigcore
from tests.support import HANDS_NOON, START_V, make_session

# Runs in a child process: opens the session, reports ready, waits for "go",
# then sends 2000 step pulses to the minute motor as process slot <slot>.
STEPPER = r"""
import os, sys, time
rig_dir, session_dir, slot = sys.argv[1], sys.argv[2], int(sys.argv[3])
sys.path.insert(0, rig_dir)
import rigcore
s = rigcore.Session.open(session_dir)
step = s.hw.motors["min"].step
open(os.path.join(session_dir, "ready-%d" % slot), "w").close()
give_up = time.time() + 30
while not os.path.exists(os.path.join(session_dir, "go")) and time.time() < give_up:
    time.sleep(0.001)
for _ in range(2000):
    s.write_pin(step, 1, slot)
    s.write_pin(step, 0, slot)
s.close()
"""

# Runs in a child process: opens the session, says "ready", and on "go" prints its rnow().
CLOCK_READER = r"""
import sys
sys.path.insert(0, sys.argv[1])
import rigcore
s = rigcore.Session.open(sys.argv[2])
sys.stdout.write("ready\n")
sys.stdout.flush()
sys.stdin.readline()
sys.stdout.write(repr(s.rnow()) + "\n")
sys.stdout.flush()
s.close()
"""


class CoreTest(unittest.TestCase):

    def make_session(self, speed=1.0, hands_minutes=HANDS_NOON, **hardware_changes):
        """A new session in a temp folder, on TEST_HARDWARE with any top-level keys changed."""
        return make_session(self, speed, hands_minutes, **hardware_changes)

    def drive(self, s, name, slot=0):
        """STEP, DIR and ENA become outputs, direction forward, driver enabled (as clock9 does)."""
        m = s.hw.motors[name]
        for pin in (m.step, m.dir, m.ena):
            s.set_pin_mode(pin, rigcore.PIN_OUT, slot)
        s.write_pin(m.dir, m.forward_level, slot)
        s.write_pin(m.ena, m.enable_level, slot)
        return m

    def pulse(self, s, m, slot=0):
        s.write_pin(m.step, 1, slot)
        s.write_pin(m.step, 0, slot)

    def state_view(self, s):
        """A second, independent mapping of the session's state file."""
        with open(os.path.join(s.session_dir, rigcore.STATE_FILE), "r+b") as f:
            mm = mmap.mmap(f.fileno(), 0)
        self.addCleanup(mm.close)
        return mm

    def test_default_hardware_matches_clock9(self):
        hw = rigcore.Hardware.default()  # the shipped hardware.json: pins and roles only
        self.assertEqual(hw.motors["min"].step, 31); self.assertEqual(hw.motors["hr"].switch, 22)
        self.assertEqual(hw.role(29), ("min", "ena"))
        clock9 = {31: ("min", "step"), 40: ("min", "dir"), 29: ("min", "ena"), 32: ("min", "switch"),
                  37: ("hr", "step"), 33: ("hr", "dir"), 35: ("hr", "ena"), 22: ("hr", "switch")}
        self.assertEqual({pin: hw.role(pin) for pin in hw.labels}, clock9)  # clock9.py lines 6-13
        self.assertIsNone(hw.role(1))

    def test_clock_runs_at_speed(self):
        s = self.make_session(speed=1000)
        t1 = time.perf_counter()
        v1 = s.vnow()
        time.sleep(0.05)
        v2 = s.vnow()
        t2 = time.perf_counter()
        self.assertAlmostEqual(v1, START_V, delta=15)
        self.assertAlmostEqual(v2 - v1, 1000 * (t2 - t1), delta=15)  # ~50 s for 50 ms real

    def test_set_speed_is_continuous(self):
        s = self.make_session(speed=10)
        time.sleep(0.2)  # 2 s simulated: keeping the old mapping would jump back 1.8 s
        before = s.vnow()
        s.set_speed(1)
        after = s.vnow()
        self.assertLess(abs(after - before), 0.5)
        self.assertEqual(s.clock()[2], 1)
        self.assertEqual(s.requested_speed(), 10)  # the requested speed is kept apart
        s.set_requested_speed(60)
        self.assertEqual((s.requested_speed(), s.clock()[2]), (60, 1))

    def test_set_time_jumps_and_counts(self):
        s = self.make_session(speed=1)
        v0 = s.clock()[0]
        s.set_time(v0 + 3600)
        self.assertAlmostEqual(s.vnow(), v0 + 3600, delta=1)
        self.assertAlmostEqual(s.jump_total(), 3600, delta=1)
        s.set_time(s.vnow() - 600)  # a jump back counts negative
        self.assertAlmostEqual(s.jump_total(), 3000, delta=1)

    def test_sequence_counter_starts_even_and_non_zero(self):
        # A reader's cached counter must never match a counter read as 0.
        s = self.make_session()
        mm = self.state_view(s)
        seq = struct.unpack_from("<Q", mm, rigcore.HDR_SEQ)[0]
        self.assertGreater(seq, 0)
        self.assertEqual(seq % 2, 0)
        s.set_speed(2)
        self.assertEqual(struct.unpack_from("<Q", mm, rigcore.HDR_SEQ)[0], seq + 2)

    def test_odd_counter_left_by_a_dead_writer_is_repaired(self):
        s = self.make_session(speed=1)
        s.vnow()
        mm = self.state_view(s)
        seq = struct.unpack_from("<Q", mm, rigcore.HDR_SEQ)[0]
        struct.pack_into("<Q", mm, rigcore.HDR_SEQ, seq + 1)  # a writer died mid-update
        self.assertAlmostEqual(s.vnow(), START_V, delta=1)  # no hang
        self.assertEqual(struct.unpack_from("<Q", mm, rigcore.HDR_SEQ)[0] % 2, 0)

    def test_child_process_reads_the_same_real_clock(self):
        s = self.make_session()
        p = subprocess.Popen([sys.executable, "-c", CLOCK_READER, rigcore.RIG_DIR, s.session_dir],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        watchdog = threading.Timer(30, p.kill)  # never hang the suite
        watchdog.start()
        try:
            ready = p.stdout.readline()
            before = s.rnow()
            p.stdin.write(b"go\n")
            p.stdin.flush()
            line = p.stdout.readline()
            after = s.rnow()
            err = p.communicate()[1]
        finally:
            watchdog.cancel()
            if p.returncode is None:
                p.kill()
                p.communicate()
        self.assertEqual((p.returncode, ready.strip()), (0, b"ready"), err.decode("utf-8", "replace"))
        child = float(line)
        self.assertGreaterEqual(child, before - 0.005)
        self.assertLessEqual(child, after + 0.005)

    def test_step_needs_output_enable_and_rising_edge(self):
        s = self.make_session()
        self.assertEqual(s.pin_state(7), (rigcore.PIN_UNSET, 0, -1))
        m = self.drive(s, "min")  # enaMin LOW, dirMin HIGH
        self.assertTrue(s.write_pin(m.step, 1, 0))  # stepMin LOW -> HIGH: one step
        self.assertEqual(s.motor("min")["pos"], 1)
        s.write_pin(m.step, 1, 0)  # HIGH -> HIGH: no step
        self.assertEqual(s.motor("min")["pos"], 1)
        s.write_pin(m.step, 0, 0)
        s.write_pin(m.ena, 1, 0)  # enaMin HIGH: driver off
        s.write_pin(m.step, 1, 0)
        self.assertEqual(s.motor("min")["pos"], 1)
        s.write_pin(m.step, 0, 0)
        s.write_pin(m.ena, 0, 0)  # back at the enable level...
        s.set_pin_mode(m.ena, rigcore.PIN_IN, 1)  # ...but ENA not driven counts as disabled
        self.pulse(s, m)
        self.assertEqual(s.motor("min")["pos"], 1)
        s.set_pin_mode(m.ena, rigcore.PIN_OUT, 0)
        s.write_pin(m.ena, 0, 0)
        s.set_pin_mode(m.step, rigcore.PIN_IN, 1)  # another script's cleanup() resets stepMin
        self.assertFalse(s.write_pin(m.step, 1, 0))
        self.assertEqual(s.motor("min")["pos"], 1)
        self.assertEqual(s.motor("min")["total"], 1)
        self.assertEqual(s.pin_state(m.step), (rigcore.PIN_IN, 0, 1))

    def test_overlapping_pulses_from_two_scripts_merge(self):
        # A pin has one level, as on the Pi: only its LOW -> HIGH changes step.
        s = self.make_session()
        m = self.drive(s, "min")
        s.write_pin(m.step, 1, 1)  # script in slot 1: LOW -> HIGH, one step
        s.write_pin(m.step, 1, 2)  # script in slot 2: already HIGH, no step
        s.write_pin(m.step, 0, 1)
        s.write_pin(m.step, 0, 2)
        self.assertEqual(s.motor("min")["pos"], 1)
        self.assertEqual(s.pin_state(m.step), (rigcore.PIN_OUT, 0, 2))

    def test_floating_enable_comes_from_hardware_file(self):
        s = self.make_session(floating_enable="enabled")  # a driver that runs while nobody drives ENA
        m = self.drive(s, "min")
        s.write_pin(m.ena, 1, 0)  # last driven HIGH (off)...
        s.set_pin_mode(m.ena, rigcore.PIN_IN, 1)  # ...but ENA not driven now: the driver runs
        self.pulse(s, m)
        self.assertEqual(s.motor("min")["pos"], 1)
        s.set_pin_mode(m.ena, rigcore.PIN_OUT, 0)
        s.write_pin(m.ena, 1, 0)  # driven HIGH it is still off
        self.pulse(s, m)
        self.assertEqual(s.motor("min")["pos"], 1)

    def test_direction_low_steps_backwards(self):
        s = self.make_session()
        m = self.drive(s, "min")
        s.write_pin(m.dir, 0, 0)  # dirMin LOW
        self.pulse(s, m)
        self.assertEqual(s.motor("min")["pos"], -1)
        self.assertEqual(s.motor("min")["dir"], -1)
        s.write_pin(m.dir, 1, 0)  # dirMin HIGH, but no step is taken...
        s.set_pin_mode(m.dir, rigcore.PIN_IN, 0)  # ...before DIR stops being driven
        self.pulse(s, m)  # the direction of the last step taken: backwards
        self.assertEqual(s.motor("min")["pos"], -2)

    def test_switch_low_inside_mark_only(self):
        s = self.make_session()
        s.set_motor_pos("min", 0)
        self.assertEqual(s.read_switch(32), 0)
        s.set_motor_pos("min", 600)
        self.assertEqual(s.read_switch(32), 1)
        s.set_motor_pos("min", 599)
        self.assertEqual(s.read_switch(32), 0)
        s.set_motor_pos("min", -1)  # just before the mark, one turn round
        self.assertEqual(s.read_switch(32), 1)
        self.assertIsNone(s.read_switch(31))  # stepMin is not a switch

    def test_hour_disc_has_twelve_marks(self):
        s = self.make_session()
        s.set_motor_pos("hr", 3900)  # inside the 1 o'clock mark, which starts at 3803.48
        self.assertTrue(s.switch_low("hr"))
        self.assertEqual(s.read_switch(22), 0)
        s.set_motor_pos("hr", 3700)  # between the 12 and 1 o'clock marks
        self.assertFalse(s.switch_low("hr"))
        self.assertEqual(s.read_switch(22), 1)

    def test_entering_mark_counts_falling_edge(self):
        s = self.make_session()
        m = self.drive(s, "min")
        self.assertEqual(s.edges(32), (0, 0, 0.0, 0.0))
        s.set_motor_pos("min", -1)
        self.pulse(s, m)  # -1 -> 0: onto the mark
        falling, rising, last_falling_v, _ = s.edges(32)
        self.assertEqual((falling, rising), (1, 0))
        self.assertAlmostEqual(last_falling_v, s.vnow(), delta=1)
        s.write_pin(m.dir, 0, 0)
        self.pulse(s, m)  # 0 -> -1: off the mark
        self.assertEqual(s.edges(32)[:2], (1, 1))
        self.assertEqual(s.edges(22), (0, 0, 0.0, 0.0))  # hour switch untouched
        self.assertEqual(s.edges(31), (0, 0, 0.0, 0.0))  # not a switch pin

    def test_two_processes_step_same_motor(self):
        s = self.make_session()
        self.drive(s, "min")
        folder = s.session_dir
        procs = []
        try:
            for slot in (1, 2):
                procs.append(subprocess.Popen(
                    [sys.executable, "-c", STEPPER, rigcore.RIG_DIR, folder, str(slot)],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE))
            ready = [os.path.join(folder, "ready-%d" % slot) for slot in (1, 2)]
            give_up = time.time() + 30
            while (not all(os.path.exists(p) for p in ready)
                   and all(p.poll() is None for p in procs) and time.time() < give_up):
                time.sleep(0.005)
            open(os.path.join(folder, "go"), "w").close()  # both start pulsing together
            errors = [p.communicate(timeout=60)[1] for p in procs]
        finally:
            for p in procs:
                if p.poll() is None:
                    p.kill()
                p.communicate()
        for p, err in zip(procs, errors):
            self.assertEqual(p.returncode, 0, err.decode("utf-8", "replace"))
        motor = s.motor("min")
        # Overlapping pulses merge on the shared pin, but each script's own LOW -> HIGH
        # changes leave at least 2000 steps; a lost update would show as pos != total.
        self.assertGreaterEqual(motor["pos"], 2000)
        self.assertLessEqual(motor["pos"], 4000)
        self.assertEqual(motor["pos"], motor["total"])

    def test_create_sets_hands(self):
        s = self.make_session(hands_minutes=577)  # 9:37
        self.assertEqual(s.motor("min")["pos"], 29038)  # ceil(37/60 of 47087.1)
        self.assertEqual(s.motor("hr")["pos"], 36577)  # ceil(577/720 of 45641.8)

    def test_hands_on_the_hour_land_on_marks(self):
        s = self.make_session(hands_minutes=60)  # 1:00; the 1 o'clock mark starts at 3803.48
        self.assertTrue(s.switch_low("hr"))
        s = self.make_session(hands_minutes=720)  # 12:00
        self.assertTrue(s.switch_low("min"))
        self.assertTrue(s.switch_low("hr"))

    def test_open_shares_hardware_and_state(self):
        s = self.make_session()
        self.assertTrue(os.path.isfile(os.path.join(s.session_dir, "hardware.json")))
        other = rigcore.Session.open(s.session_dir)
        self.addCleanup(other.close)
        self.assertEqual(other.hw.to_dict(), s.hw.to_dict())
        s.set_motor_pos("hr", 1234)
        self.assertEqual(other.motor("hr")["pos"], 1234)
        s.vnow()
        other.set_speed(5)
        self.assertEqual(s.clock()[2], 5)  # a cached mapping notices the other handle's change
        other.set_time(START_V + 7200)
        self.assertAlmostEqual(s.vnow(), START_V + 7200, delta=1)

    def test_non_finite_numbers_are_refused(self):
        s = self.make_session(speed=1)
        for bad in (float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(ValueError, msg=bad):
                s.set_speed(bad)
            with self.assertRaises(ValueError, msg=bad):
                s.set_requested_speed(bad)
            with self.assertRaises(ValueError, msg=bad):
                s.set_time(bad)
            with self.assertRaises(ValueError, msg=bad):
                s.set_motor_pos("min", bad)
        self.assertEqual((s.clock()[2], s.requested_speed()), (1.0, 1.0))
        s.set_time("%r" % (START_V + 60))  # converted once: text works like the number
        self.assertAlmostEqual(s.vnow(), START_V + 60, delta=1)
        folder = os.path.join(os.path.dirname(s.session_dir), "never-made")
        for args in ((START_V, 1, float("inf")), (START_V, float("nan"), 0), (float("inf"), 1, 0)):
            with self.assertRaises(ValueError, msg=args):
                rigcore.Session.create(folder, s.hw, *args)
            self.assertFalse(os.path.exists(folder))


if __name__ == "__main__":
    unittest.main()
