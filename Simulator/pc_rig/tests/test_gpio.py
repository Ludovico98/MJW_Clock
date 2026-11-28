"""Tests for the fake RPi.GPIO and the process context (slots, logs, frames)."""
import importlib
import io
import math
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import warnings
from unittest import mock

import rigcore
import simtime
from tests.support import make_session

FAKES_DIR = os.path.join(rigcore.RIG_DIR, "fakes")


def wait_for(condition, seconds=3.0):
    """True once condition() holds, polling in real time."""
    give_up = time.monotonic() + seconds
    while time.monotonic() < give_up:
        if condition():
            return True
        simtime.real_sleep(0.002)
    return condition()


def forget_rpi():
    for name in ("RPi", "RPi.GPIO"):
        sys.modules.pop(name, None)


class GpioTest(unittest.TestCase):

    def setUp(self):
        self.s = make_session(self, speed=1000.0)
        self.slot = self.s.claim_slot(os.getpid(), "test.py", "/x/test.py")
        self.log = rigcore.ProcLog(self.s.log_path(self.slot), "test.py")
        self.addCleanup(self.log.close)
        self.ctx = rigcore.CONTEXT = rigcore.ProcessContext(self.s, self.slot, self.log)
        self.addCleanup(setattr, rigcore, "CONTEXT", None)
        simtime.install(self.s)
        self.addCleanup(simtime.uninstall)
        sys.path.insert(0, FAKES_DIR)
        self.addCleanup(sys.path.remove, FAKES_DIR)
        forget_rpi()
        self.addCleanup(forget_rpi)
        self.GPIO = importlib.import_module("RPi.GPIO")
        self.addCleanup(self.shutdown_gpio)
        self.tail = rigcore.LogTail(self.s.session_dir)
        self.hw = self.s.hw

    def shutdown_gpio(self):
        rigcore.CONTEXT = self.ctx  # a test may have taken it away
        self.GPIO.cleanup()
        self.assertIsNone(self.GPIO._thread)
        self.assertFalse([t for t in threading.enumerate() if t.name == "rig-gpio-callbacks"])

    def gpio_log(self):
        return [e["s"] for e in self.tail.poll() if e["k"] == "gpio"]

    def other_process_drives(self, name):
        """Claim a second slot that owns the STEP, DIR and ENA pins of a motor; returns (slot, spec)."""
        other = self.s.claim_slot(4242, "other.py", "/x/other.py")
        m = self.hw.motors[name]
        for pin in (m.step, m.dir, m.ena):
            self.s.set_pin_mode(pin, rigcore.PIN_OUT, other)
        self.s.write_pin(m.dir, m.forward_level, other)
        self.s.write_pin(m.ena, m.enable_level, other)
        return other, m

    def pulse(self, other, m):
        self.s.write_pin(m.step, 1, other)
        self.s.write_pin(m.step, 0, other)

    def test_fake_is_imported_not_the_real_one(self):
        self.assertEqual(self.GPIO.VERSION, "0.7.1-mjw-rig")
        self.assertTrue(os.path.abspath(self.GPIO.__file__).startswith(FAKES_DIR + os.sep))
        self.assertTrue(os.path.abspath(sys.modules["RPi"].__file__).startswith(FAKES_DIR + os.sep))

    def test_constants_match_rpi_gpio(self):
        g = self.GPIO
        self.assertEqual((g.BOARD, g.BCM, g.OUT, g.IN, g.HIGH, g.LOW), (10, 11, 0, 1, 1, 0))
        self.assertEqual((g.PUD_OFF, g.PUD_DOWN, g.PUD_UP, g.RISING, g.FALLING, g.BOTH, g.UNKNOWN),
                         (20, 21, 22, 31, 32, 33, -1))

    def test_import_outside_rig_raises(self):
        rigcore.CONTEXT = None
        forget_rpi()
        with self.assertRaises(RuntimeError) as caught:
            importlib.import_module("RPi.GPIO")
        self.assertIn("rig.py", str(caught.exception))

    def test_setup_before_setmode_raises(self):
        with self.assertRaisesRegex(RuntimeError, "Please set pin numbering mode"):
            self.GPIO.setup(31, self.GPIO.OUT)

    def test_output_on_non_output_raises(self):
        g = self.GPIO
        g.setmode(g.BOARD)
        with self.assertRaisesRegex(RuntimeError, "has not been set up as an OUTPUT"):
            g.output(31, g.HIGH)
        g.setup(32, g.IN)
        with self.assertRaisesRegex(RuntimeError, "has not been set up as an OUTPUT"):
            g.output(32, g.HIGH)

    def test_invalid_channel_raises(self):
        g = self.GPIO
        g.setmode(g.BOARD)
        with self.assertRaisesRegex(ValueError, "invalid"):
            g.setup(1, g.OUT)

    def test_bcm_numbering_maps_to_board(self):
        g = self.GPIO
        g.setmode(g.BCM)
        g.setup(6, g.OUT)
        self.assertEqual(self.s.pin_state(self.hw.motors["min"].step)[0], rigcore.PIN_OUT)
        g.setup(12, g.IN)
        self.assertEqual(g.input(12), 0)  # minute disc starts on its mark: switch LOW
        self.assertEqual(g.gpio_function(12), g.IN)

    def test_levels_are_shared_with_the_session(self):
        g = self.GPIO
        g.setmode(g.BOARD)
        ena = self.hw.motors["min"].ena
        g.setup(ena, g.OUT)
        g.output(ena, g.HIGH)
        self.assertEqual(self.s.pin_state(ena)[1:], (1, self.slot))
        self.assertEqual(g.input(ena), 1)
        self.assertTrue(any("ENA" in line.upper() or "enaMin" in line for line in self.gpio_log()))

    def test_homing_loop_stops_on_mark(self):
        g, m = self.GPIO, self.hw.motors["min"]
        g.setmode(g.BOARD)
        g.setwarnings(False)
        for pin in (m.step, m.dir, m.ena):
            g.setup(pin, g.OUT)
        g.setup(m.switch, g.IN)
        g.output(m.dir, m.forward_level)
        g.output(m.ena, m.enable_level)
        self.s.set_motor_pos("min", 1000)
        while g.input(m.switch) == g.HIGH:  # clock9 startupMin / minuteFast
            g.output(m.step, g.HIGH)
            time.sleep(0.001)
            g.output(m.step, g.LOW)
            time.sleep(0.001)
        self.assertEqual(g.input(m.switch), g.LOW)
        self.assertEqual(self.s.motor("min")["pos"], math.ceil(m.steps_per_turn))

    def test_cleanup_makes_other_writes_ineffective(self):
        g, m = self.GPIO, self.hw.motors["min"]
        g.setmode(g.BOARD)
        g.setup(m.step, g.OUT)
        other = self.s.claim_slot(4242, "other.py", "/x/other.py")
        self.s.set_pin_mode(m.step, rigcore.PIN_UNSET, other)  # the other script's cleanup()
        g.output(m.step, g.HIGH)
        self.assertEqual(self.s.pin_state(m.step)[:2], (rigcore.PIN_UNSET, 0))
        self.assertTrue(any("ignored" in line for line in self.gpio_log()))

    def test_cleanup_releases_pins_and_mode(self):
        g, m = self.GPIO, self.hw.motors["min"]
        g.setmode(g.BOARD)
        g.setup(m.ena, g.OUT)
        g.cleanup()
        self.assertEqual(self.s.pin_state(m.ena)[0], rigcore.PIN_UNSET)
        self.assertIsNone(g.getmode())
        with self.assertRaisesRegex(RuntimeError, "Please set pin numbering mode"):
            g.setup(m.ena, g.OUT)

    def test_falling_edge_runs_callback_once_with_bounce(self):
        g, m = self.GPIO, self.hw.motors["min"]
        other, spec = self.other_process_drives("min")
        calls = []
        g.setmode(g.BOARD)
        g.setup(m.switch, g.IN)
        g.add_event_detect(m.switch, g.FALLING, callback=calls.append, bouncetime=36000)

        def enter_mark():  # back out of the mark, then forward into it again
            self.s.write_pin(spec.dir, 1 - spec.forward_level, other)
            self.pulse(other, spec)
            self.s.write_pin(spec.dir, spec.forward_level, other)
            self.pulse(other, spec)

        enter_mark()
        self.assertTrue(wait_for(lambda: calls))
        enter_mark()
        self.assertEqual(self.s.edges(m.switch)[0], 2)
        simtime.real_sleep(0.1)
        self.assertEqual(calls, [m.switch])
        self.s.set_time(self.s.vnow() + 40)  # past the bounce time
        enter_mark()
        self.assertTrue(wait_for(lambda: len(calls) == 2))
        self.assertEqual(calls, [m.switch, m.switch])
        self.assertTrue(g.event_detected(m.switch))
        self.assertFalse(g.event_detected(m.switch))

    def test_bounce_time_expires_after_time_is_set_back(self):
        g, m = self.GPIO, self.hw.motors["min"]
        calls = []
        event = g._Event(m.switch, g.FALLING, 36000, (0, 0))
        event.callbacks.append(calls.append)
        g._fire(self.ctx, m.switch, event)
        self.assertEqual(calls, [m.switch])
        self.s.set_time(self.s.vnow() - 3600)  # "Set Pi time" an hour back
        g._fire(self.ctx, m.switch, event)
        self.assertEqual(calls, [m.switch, m.switch])
        g._fire(self.ctx, m.switch, event)  # the bounce time counts again from the new time
        self.assertEqual(calls, [m.switch, m.switch])

    def test_callback_thread_stops_with_last_event(self):
        g, m = self.GPIO, self.hw.motors["min"]
        g.setmode(g.BOARD)
        g.setup(m.switch, g.IN)
        g.setup(self.hw.motors["hr"].switch, g.IN)
        g.add_event_detect(m.switch, g.FALLING)
        g.add_event_detect(self.hw.motors["hr"].switch, g.FALLING)
        self.assertEqual(sum(t.name == "rig-gpio-callbacks" for t in threading.enumerate()), 1)
        g.remove_event_detect(m.switch)
        self.assertIsNotNone(g._thread)
        g.remove_event_detect(self.hw.motors["hr"].switch)
        self.assertIsNone(g._thread)
        self.assertFalse([t for t in threading.enumerate() if t.name == "rig-gpio-callbacks"])

    def test_callback_exception_is_printed_not_fatal(self):
        g, m = self.GPIO, self.hw.motors["min"]
        other, spec = self.other_process_drives("min")
        calls = []

        def boom(channel):
            calls.append(channel)
            raise ValueError("callback blew up")

        g.setmode(g.BOARD)
        g.setup(m.switch, g.IN)
        g.add_event_detect(m.switch, g.FALLING, callback=boom)
        with mock.patch.object(sys, "stderr", io.StringIO()) as err:
            for _ in range(2):
                self.s.write_pin(spec.dir, 1 - spec.forward_level, other)
                self.pulse(other, spec)
                self.s.write_pin(spec.dir, spec.forward_level, other)
                self.pulse(other, spec)
                simtime.real_sleep(0.05)
            self.assertTrue(wait_for(lambda: len(calls) == 2))
            simtime.real_sleep(0.02)
            printed = err.getvalue()
        self.assertIn("callback blew up", printed)
        self.assertIn("Traceback", printed)

    def test_channel_in_use_warning(self):
        g, m = self.GPIO, self.hw.motors["min"]
        other = self.s.claim_slot(4242, "other.py", "/x/other.py")
        self.s.set_pin_mode(m.step, rigcore.PIN_OUT, other)
        g.setmode(g.BOARD)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            g.setup(m.step, g.OUT)
        self.assertEqual([w.category for w in caught], [RuntimeWarning])
        self.assertIn("already in use", str(caught[0].message))
        self.s.set_pin_mode(m.step, rigcore.PIN_OUT, other)
        g.setwarnings(False)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            g.setup(m.step, g.OUT)
        self.assertEqual(caught, [])

    def test_no_warning_when_other_process_has_exited(self):
        g, m = self.GPIO, self.hw.motors["min"]
        other = self.s.claim_slot(4242, "other.py", "/x/other.py")
        self.s.set_pin_mode(m.step, rigcore.PIN_OUT, other)
        self.s.finish_slot(other, 0)
        g.setmode(g.BOARD)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            g.setup(m.step, g.OUT)
        self.assertEqual(caught, [])

    def test_frames_point_at_project_file(self):
        root = tempfile.mkdtemp(prefix="rigcore-project-")
        self.addCleanup(shutil.rmtree, root)
        filename = os.path.join(root, "script.py")
        namespace = {"GPIO": self.GPIO}
        code = compile("def probe():\n    GPIO.getmode()\n\nprobe()\n", filename, "exec")
        with mock.patch.object(rigcore, "PROJECT_ROOT", root):
            exec(code, namespace)
        frames = self.s.slots()[0]["main"]
        self.assertEqual(frames[0], (filename, 2, "probe"))
        self.assertEqual(frames[1], (filename, 4, "<module>"))
        self.assertEqual(self.s.slots()[0]["cb"], [])

    def test_frames_skip_rig_and_non_project_files(self):
        self.GPIO.getmode()  # called from this test file, which is in the rig folder
        self.assertEqual(self.s.slots()[0]["main"], [])

    def test_callback_thread_reports_kind_1(self):
        g, m = self.GPIO, self.hw.motors["min"]
        other, spec = self.other_process_drives("min")
        root = tempfile.mkdtemp(prefix="rigcore-project-")
        self.addCleanup(shutil.rmtree, root)
        filename = os.path.join(root, "script.py")
        namespace = {"GPIO": g}
        exec(compile("def on_edge(channel):\n    GPIO.getmode()\n", filename, "exec"), namespace)
        with mock.patch.object(rigcore, "PROJECT_ROOT", root):
            g.setmode(g.BOARD)
            g.setup(m.switch, g.IN)
            g.add_event_detect(m.switch, g.FALLING, callback=namespace["on_edge"])
            self.s.write_pin(spec.dir, 1 - spec.forward_level, other)
            self.pulse(other, spec)
            self.s.write_pin(spec.dir, spec.forward_level, other)
            self.pulse(other, spec)
            self.assertTrue(wait_for(lambda: self.s.slots()[0]["cb"]))
        entry = self.s.slots()[0]
        self.assertEqual(entry["cb"][0], (filename, 2, "on_edge"))
        self.assertGreater(entry["cb_r"], 0)
        self.assertEqual(entry["main"], [])


class SlotTest(unittest.TestCase):

    def setUp(self):
        self.s = make_session(self)

    def test_claim_and_list(self):
        a = self.s.claim_slot(100, "a.py", "/p/a.py")
        b = self.s.claim_slot(200, "b.py", "/p/b.py")
        self.assertEqual((a, b), (0, 1))
        entries = self.s.slots()
        self.assertEqual([e["name"] for e in entries], ["a.py", "b.py"])
        self.assertEqual(entries[1]["pid"], 200)
        self.assertEqual(entries[1]["path"], "/p/b.py")
        self.assertEqual(entries[0]["state"], rigcore.SLOT_RUNNING)
        self.assertEqual(entries[0]["main"], [])
        self.assertGreater(entries[0]["started_r"], 0)

    def test_finish_stop_lost_heartbeat(self):
        a = self.s.claim_slot(100, "a.py", "/p/a.py")
        first = self.s.slots()[0]["heartbeat_r"]
        simtime.real_sleep(0.01)
        self.s.heartbeat(a)
        self.assertGreater(self.s.slots()[0]["heartbeat_r"], first)
        self.assertFalse(self.s.stop_requested(a))
        self.s.request_stop(a)
        self.assertTrue(self.s.stop_requested(a))
        self.s.add_lost(a, 0.25)
        self.s.add_lost(a, 0.5)
        self.assertAlmostEqual(self.s.slots()[0]["lost"], 0.75)
        self.s.finish_slot(a, 3)
        entry = self.s.slots()[0]
        self.assertEqual((entry["state"], entry["exit"]), (rigcore.SLOT_EXITED, 3))

    def test_exited_slot_is_reused_only_when_none_is_free(self):
        for n in range(rigcore.NUM_SLOTS):
            self.assertEqual(self.s.claim_slot(n, "p%d" % n, "/p"), n)
        with self.assertRaises(RuntimeError):
            self.s.claim_slot(99, "x", "/p")
        self.s.finish_slot(5, 0)
        self.assertEqual(self.s.claim_slot(99, "x", "/p"), 5)
        self.assertEqual(self.s.slots()[5]["name"], "x")
        self.assertEqual(self.s.slots()[5]["exit"], 0)

    def test_frames_are_stored_and_truncated(self):
        a = self.s.claim_slot(100, "a.py", "/p/a.py")
        long_file = "/" + "d" * 300
        self.s.set_frames(a, 0, [("/p/a.py", 7, "main"), (long_file, 9, "f" * 80)])
        self.s.set_frames(a, 1, [("/p/a.py", 12, "cb")])
        entry = self.s.slots()[0]
        self.assertEqual(entry["main"][0], ("/p/a.py", 7, "main"))
        self.assertEqual(entry["main"][1], (long_file[:rigcore.FRAME_FILE_LEN], 9, "f" * rigcore.FRAME_FUNC_LEN))
        self.assertEqual(entry["cb"], [("/p/a.py", 12, "cb")])
        self.s.set_frames(a, 0, [])
        self.assertEqual(self.s.slots()[0]["main"], [])
        with self.assertRaises(ValueError):
            self.s.set_frames(a, 2, [])

    def test_log_and_tail(self):
        a = self.s.claim_slot(100, "a.py", "/p/a.py")
        b = self.s.claim_slot(200, "b.py", "/p/b.py")
        log_a = rigcore.ProcLog(self.s.log_path(a), "a.py")
        log_b = rigcore.ProcLog(self.s.log_path(b), "b.py")
        self.addCleanup(log_a.close)
        self.addCleanup(log_b.close)
        tail = rigcore.LogTail(self.s.session_dir)
        self.assertEqual(tail.poll(), [])
        log_a.write("out", "hello", 10.0)
        log_b.write("gpio", "setup", 11.0)
        entries = tail.poll()
        self.assertEqual([(e["id"], e["t"], e["k"], e["s"], e["p"]) for e in entries],
                         [(1, 10.0, "out", "hello", "a.py"), (2, 11.0, "gpio", "setup", "b.py")])
        log_a.write("err", u"café", 12.0)
        with open(self.s.log_path(a), "ab") as f:
            f.write(b'{"t": 13.0, "k": "out"')  # half-written line
        more = tail.poll()
        self.assertEqual([(e["id"], e["s"]) for e in more], [(3, u"café")])
        with open(self.s.log_path(a), "ab") as f:
            f.write(b', "s": "done", "p": "a.py"}\n')
        self.assertEqual([(e["id"], e["s"]) for e in tail.poll()], [(4, "done")])
        self.assertEqual(tail.poll(), [])


if __name__ == "__main__":
    unittest.main()
