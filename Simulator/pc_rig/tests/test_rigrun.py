"""Tests for rigrun.py: scripts run unmodified against the simulated clock."""
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

import rigcore
import rigrun
from tests.support import make_session
from tests.test_gpio import wait_for

FAKES_DIR = os.path.join(rigcore.RIG_DIR, "fakes")
CLOCK9 = os.path.join(rigcore.PROJECT_ROOT, "Functioning scripts", "clock9.py")


class RigRunTest(unittest.TestCase):

    def setUp(self):
        self.s = make_session(self, speed=1000.0)
        self.tail = rigcore.LogTail(self.s.session_dir)
        self.scripts = tempfile.mkdtemp(prefix="rigrun-scripts-")
        self.addCleanup(__import__("shutil").rmtree, self.scripts)
        self.procs = []
        self.addCleanup(self.kill_all)

    def kill_all(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait()
            for f in (p.stdout, p.stderr):
                if f:
                    f.close()

    def write(self, name, body):
        path = os.path.join(self.scripts, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(textwrap.dedent(body))
        return path

    def start(self, script):
        env = dict(os.environ, MJW_RIG_DIR=self.s.session_dir)
        p = subprocess.Popen([sys.executable, rigrun.RIGRUN_PATH, script], env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        self.procs.append(p)
        return p

    def run_script(self, script, timeout=30):
        p = self.start(script)
        try:
            out, err = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            p.kill()
            out, err = p.communicate()
            self.fail("script timed out\n%s\n%s" % (out, err))
        return p.returncode, out, err

    def slot_info(self, n=0):
        return [x for x in self.s.slots() if x["slot"] == n][0]

    def log(self):
        return self.tail.poll()

    def test_rewrite_command(self):
        self.assertEqual(rigrun.rewrite_command(["python3", "a.py", "1"])[1:], [rigrun.RIGRUN_PATH, "a.py", "1"])
        self.assertEqual(rigrun.rewrite_command(["python3", "a.py"])[0], sys.executable)
        for exe in ("python", "python3.exe", "python.exe", "/usr/bin/python3", "C:\\Py\\python.exe"):
            self.assertEqual(rigrun.rewrite_command([exe, "a.py"])[1:], [rigrun.RIGRUN_PATH, "a.py"], exe)
        self.assertEqual(rigrun.rewrite_command(["git", "status"]), ["git", "status"])
        self.assertEqual(rigrun.rewrite_command(["python3", "-c", "x"]), ["python3", "-c", "x"])
        self.assertEqual(rigrun.rewrite_command(["python3"]), ["python3"])

    def test_script_output_reaches_log_and_slot_exits_zero(self):
        script = self.write("hello.py", """
            import sys
            print("hello rig")
            print("to err", file=sys.stderr)
            sys.stdout.write("partial")
            """)
        code, out, err = self.run_script(script)
        self.assertEqual(code, 0)
        self.assertEqual(out, "hello rig\npartial")
        self.assertEqual(err, "to err\n")
        entries = self.log()
        self.assertIn(("out", "hello rig"), [(e["k"], e["s"]) for e in entries])
        self.assertIn(("err", "to err"), [(e["k"], e["s"]) for e in entries])
        self.assertIn(("out", "partial"), [(e["k"], e["s"]) for e in entries])
        self.assertTrue(all(e["p"] == "hello.py" for e in entries))
        info = self.slot_info()
        self.assertEqual((info["name"], info["state"], info["exit"]), ("hello.py", rigcore.SLOT_EXITED, 0))

    def test_crash_is_logged_with_exit_code(self):
        code, out, err = self.run_script(self.write("boom.py", "raise RuntimeError('kaboom')\n"))
        self.assertEqual(code, 1)
        self.assertIn("Traceback", err)
        self.assertTrue([e for e in self.log() if e["k"] == "err" and "Traceback" in e["s"]])
        self.assertEqual(self.slot_info()["exit"], 1)

    def test_system_exit_code_is_kept(self):
        code, _, _ = self.run_script(self.write("exit3.py", "import sys\nsys.exit(3)\n"))
        self.assertEqual(code, 3)
        self.assertEqual(self.slot_info()["exit"], 3)

    def test_script_folder_is_importable(self):
        self.write("helper_mod.py", "VALUE = 41\n")
        script = self.write("main.py", """
            import sys
            from time import sleep
            import RPi.GPIO as GPIO
            import helper_mod
            print(helper_mod.VALUE + 1)
            print(GPIO.VERSION)
            print(GPIO.__file__)
            print(sys.argv[1:])
            """)
        code, out, err = self.run_script(script)
        self.assertEqual(code, 0, err)
        lines = out.splitlines()
        self.assertEqual(lines[0], "42")
        self.assertEqual(lines[1], "0.7.1-mjw-rig")
        self.assertTrue(os.path.abspath(lines[2]).startswith(FAKES_DIR + os.sep), lines[2])
        self.assertEqual(lines[3], "[]")

    def test_arguments_reach_the_script(self):
        script = self.write("args.py", "import sys\nprint(sys.argv)\n")
        env = dict(os.environ, MJW_RIG_DIR=self.s.session_dir)
        out = subprocess.run([sys.executable, rigrun.RIGRUN_PATH, script, "a", "--b"], env=env,
                             stdout=subprocess.PIPE, universal_newlines=True, timeout=30).stdout
        self.assertEqual(out.strip(), repr([script, "a", "--b"]))

    def test_child_started_with_python3_is_simulated(self):
        self.write("child.py", """
            import RPi.GPIO as GPIO
            import os, sys
            print(GPIO.VERSION)
            print(GPIO.__file__)
            print(os.environ.get("MJW_RIG_DIR"))
            GPIO.setmode(GPIO.BOARD)
            GPIO.setup(32, GPIO.IN)
            sys.exit(0 if GPIO.input(32) == GPIO.LOW else 7)
            """)
        script = self.write("parent.py", """
            import os, subprocess
            here = os.path.dirname(os.path.abspath(__file__))
            r = subprocess.run(["python3", os.path.join(here, "child.py")], stdout=subprocess.PIPE, universal_newlines=True)
            print(r.stdout, end="")
            raise SystemExit(r.returncode)
            """)
        code, out, err = self.run_script(script)
        self.assertEqual(code, 0, out + err)
        lines = out.splitlines()
        self.assertEqual(lines[0], "0.7.1-mjw-rig")
        self.assertTrue(os.path.abspath(lines[1]).startswith(FAKES_DIR + os.sep), lines[1])
        self.assertEqual(lines[2], self.s.session_dir)
        self.assertEqual(len([x for x in self.s.slots()]), 2)

    def test_stop_request_raises_keyboardinterrupt(self):
        script = self.write("loop.py", """
            from time import sleep
            print("started", flush=True)
            try:
                while True:
                    sleep(1)
            except KeyboardInterrupt:
                print("stopped")
            """)
        p = self.start(script)
        self.assertTrue(wait_for(lambda: self.slots_running(), 10))
        self.assertTrue(wait_for(lambda: any(e["s"] == "started" for e in self.log()), 10))
        self.s.request_stop(0)
        out, _ = p.communicate(timeout=20)
        self.assertEqual(p.returncode, 0)
        self.assertIn("stopped", out)
        self.assertEqual(self.slot_info()["state"], rigcore.SLOT_EXITED)

    def test_alive_watch_notices_a_stale_or_removed_alive_file(self):
        path = os.path.join(self.s.session_dir, rigrun.ALIVE_FILE)
        watch = rigrun._AliveWatch(path)
        self.assertIsNone(watch.gone())  # no alive file yet (a script started without rig.py)
        open(path, "w").close()
        clock = [1000.0]
        with mock.patch("rigrun.time.monotonic", lambda: clock[0]):
            self.assertIsNone(watch.gone())
            clock[0] += rigrun.ALIVE_STALE_S - 1
            self.assertIsNone(watch.gone())
            os.utime(path, (12345.0, 12345.0))  # touched (any change counts, even to an old time)
            clock[0] += 5
            self.assertIsNone(watch.gone())
            clock[0] += rigrun.ALIVE_STALE_S + 1
            self.assertIn("old", watch.gone())
            os.utime(path, None)
            self.assertIsNone(watch.gone())
        os.remove(path)
        self.assertIn("gone", watch.gone())

    def test_alive_file_removed_stops_the_script(self):
        alive = os.path.join(self.s.session_dir, rigrun.ALIVE_FILE)
        open(alive, "w").close()
        script = self.write("loop.py", """
            from time import sleep
            print("started", flush=True)
            try:
                while True:
                    sleep(1)
            except KeyboardInterrupt:
                print("stopped")
            """)
        p = self.start(script)
        self.assertTrue(wait_for(lambda: any(e["s"] == "started" for e in self.log()), 10))
        os.remove(alive)  # as if the rig were gone
        out, err = p.communicate(timeout=20)
        self.assertEqual(p.returncode, 0, err)
        self.assertIn("stopped", out)
        self.assertEqual(self.slot_info()["state"], rigcore.SLOT_EXITED)
        self.assertTrue([e for e in self.log() if e["k"] == "rig" and "alive file is gone" in e["s"]])

    def test_slot_is_finished_even_if_cleanup_is_interrupted(self):
        script = self.write("late_interrupt.py", """
            import sys
            def boom():
                raise KeyboardInterrupt
            sys.stdout.close_log = boom  # rigrun's cleanup is interrupted, like a late interrupt_main
            """)
        self.run_script(script)
        info = self.slot_info()
        self.assertEqual((info["state"], info["exit"]), (rigcore.SLOT_EXITED, 0))

    def test_heartbeat_failure_is_logged_once(self):
        script = self.write("broken_beat.py", """
            import rigcore, simtime
            def boom(slot):
                raise RuntimeError("heartbeat broke")
            rigcore.CONTEXT.session.heartbeat = boom
            simtime.real_sleep(1.0)
            """)
        code, out, err = self.run_script(script)
        self.assertEqual(code, 0, err)
        rig_lines = [e["s"] for e in self.log() if e["k"] == "rig"]
        self.assertEqual(len(rig_lines), 1, rig_lines)
        self.assertIn("heartbeat broke", rig_lines[0])

    def test_state_file_next_to_module_goes_to_session_folder(self):
        self.write("clock_state.py", """
            import json, os
            _STATE_FILENAME = "clock_state.json"
            class ClockState(object):
                def __init__(self, path=None):
                    self.path = path or os.path.join(os.path.dirname(__file__), _STATE_FILENAME)
                def save(self):
                    with open(self.path, "w") as f:
                        json.dump({"ok": 1}, f)
            """)
        script = self.write("panel.py", """
            import os
            from clock_state import ClockState
            import clock_state
            ClockState().save()
            print(os.path.basename(os.path.dirname(clock_state.__file__)))
            """)
        code, out, err = self.run_script(script)
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), os.path.basename(self.scripts))  # the real module was loaded
        self.assertTrue(os.path.isfile(os.path.join(self.s.session_dir, "clock_state.json")))
        self.assertFalse(os.path.exists(os.path.join(self.scripts, "clock_state.json")))

    def test_redirect_leaves_a_module_without_the_attribute_alone(self):
        self.write("clock_state.py", "VALUE = 5\n")
        script = self.write("user.py", "import clock_state\nprint(clock_state.VALUE)\n")
        code, out, err = self.run_script(script)
        self.assertEqual((code, out.strip()), (0, "5"), err)

    def test_python_child_that_is_not_rewritten_gets_the_failing_fake(self):
        script = self.write("raw_child.py", """
            import subprocess, sys
            r = subprocess.run([sys.executable, "-c", "import RPi.GPIO"], stderr=subprocess.PIPE,
                               universal_newlines=True)
            print(r.returncode)
            print(r.stderr)
            """)
        code, out, err = self.run_script(script)
        self.assertEqual(code, 0, err)
        self.assertNotEqual(out.splitlines()[0], "0")
        self.assertIn("RuntimeError", out)
        self.assertIn("rig.py", out)

    def slots_running(self):
        return [x for x in self.s.slots() if x["state"] == rigcore.SLOT_RUNNING]

    def test_clock9_starts_at_noon_and_cleans_up_on_stop(self):
        s = make_session(self, speed=300.0)
        s.set_time(__import__("tests.support", fromlist=["x"]).START_V + 80)  # 11:59:50
        self.s = s
        self.tail = rigcore.LogTail(s.session_dir)
        p = self.start(CLOCK9)
        self.assertTrue(wait_for(lambda: s.motor("min")["total"] > 0, 10), "minute motor never stepped")
        self.s.request_stop(0)
        out, err = p.communicate(timeout=20)
        self.assertIn(p.returncode, (0,), err)
        for pin in (s.hw.motors["min"].ena, s.hw.motors["hr"].ena):
            mode, level, _ = s.pin_state(pin)
            self.assertTrue(mode == rigcore.PIN_IN or level == 1, (pin, mode, level))


if __name__ == "__main__":
    unittest.main()
