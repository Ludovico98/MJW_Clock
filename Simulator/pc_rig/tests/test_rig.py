"""Tests for rig.py: parsing, speed limiter, supervisor, HTTP server, command line."""
import contextlib
import datetime
import http.client
import io
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest

import rig
import rigcore
import rigrun
from unittest import mock

from tests.support import make_session
from tests.test_gpio import wait_for

CLOCK9 = os.path.join(rigcore.PROJECT_ROOT, "Functioning scripts", "clock9.py")
OUTSIDE_FILE = "C:/Windows/win.ini" if os.name == "nt" else "/etc/passwd"


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class ParsingTest(unittest.TestCase):

    def test_hands_to_minutes(self):
        self.assertEqual(rig.hands_to_minutes("9:37"), 577.0)
        self.assertEqual(rig.hands_to_minutes("21:37"), 577.0)
        self.assertEqual(rig.hands_to_minutes("12:00"), 0.0)

    def test_parse_time(self):
        self.assertEqual(rig.parse_time("11:58"), (11, 58, 0))
        self.assertEqual(rig.parse_time(" 7:05:09 "), (7, 5, 9))
        for bad in ("", "25:00", "11", "11:60", "a:b", "1:2:3:4", "11:58:61"):
            with self.assertRaises(ValueError, msg=bad):
                rig.parse_time(bad)

    def test_start_epoch(self):
        day = datetime.date(2026, 11, 27)
        want = time.mktime((2026, 11, 27, 11, 59, 30, 0, 0, -1))
        self.assertEqual(rig.start_epoch("11:59:30", today=day), want)
        self.assertIsInstance(rig.start_epoch("11:59"), float)


class LimiterTest(unittest.TestCase):

    def test_limiter_slows_down_and_recovers(self):
        s = make_session(self, speed=60.0)
        slot = s.claim_slot(os.getpid(), "x", "x")
        lim = rig.SpeedLimiter(s, 60.0)
        self.assertEqual(s.requested_speed(), 60.0)
        t = 100.0
        lim.update(t)
        for _ in range(2):  # losing 20% of simulated time
            t += 0.6
            s.add_lost(slot, s.clock()[2] * 0.6 * 0.2)
            lim.update(t)
        self.assertLess(s.clock()[2], 60.0 * 0.7 + 1e-9)
        self.assertEqual(lim.requested, 60.0)
        low = s.clock()[2]
        for _ in range(20):  # keeping up again
            t += 0.6
            lim.update(t)
        self.assertEqual(s.clock()[2], 60.0)
        self.assertGreater(60.0, low)

    def test_limiter_leaves_a_pause_and_small_losses_alone(self):
        s = make_session(self, speed=60.0)
        slot = s.claim_slot(os.getpid(), "x", "x")
        lim = rig.SpeedLimiter(s, 60.0)
        lim.update(10.0)
        s.add_lost(slot, 0.1)  # 0.1 of 36 simulated seconds: under 2%
        lim.update(10.6)
        self.assertEqual(s.clock()[2], 60.0)
        s.set_speed(0)
        s.add_lost(slot, 50.0)
        lim.update(11.3)
        lim.update(12.0)
        self.assertEqual(s.clock()[2], 0.0)


class ServerTestCase(unittest.TestCase):

    def setUp(self):
        self.s = make_session(self, speed=60.0)
        self.sup = rig.Supervisor(self.s, quiet=True)
        self.addCleanup(self.sup.stop_all, 1.0)
        self.lim = rig.SpeedLimiter(self.s, 60.0)
        self.server, self.port = rig.make_server(self.s, self.sup, self.lim, port=free_port())
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()

        def close():
            self.server.shutdown()
            thread.join(5)
            self.server.server_close()
        self.addCleanup(close)

    def request(self, method, path, body=None, token=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            h = dict(headers or {})
            if token:
                h["X-Rig-Token"] = token
            data = None
            if body is not None:
                data = json.dumps(body)
                h["Content-Type"] = "application/json"
            conn.request(method, path, body=data, headers=h)
            resp = conn.getresponse()
            return resp.status, resp.read()
        finally:
            conn.close()

    def get_json(self, path):
        status, data = self.request("GET", path)
        self.assertEqual(status, 200, data)
        return json.loads(data.decode("utf-8"))

    def control(self, body, token=True):
        return self.request("POST", "/api/control", body, token=self.server.token if token else None)


class ServerTest(ServerTestCase):

    def test_state_endpoint_shape(self):
        st = self.get_json("/api/state")
        for key in ("v", "speed", "requested", "paused", "now_r", "motors", "procs", "labels"):
            self.assertIn(key, st)
        self.assertEqual(st["speed"], 60.0)
        self.assertEqual(st["requested"], 60.0)
        self.assertFalse(st["paused"])
        self.assertEqual(sorted(st["motors"]), ["hr", "min"])
        m = st["motors"]["min"]
        self.assertEqual(sorted(m), sorted(
            ["pos", "total", "dir", "enabled", "switch_low", "steps_per_turn", "marks", "mark_width",
             "last_step_age", "writer"]))
        self.assertEqual(m["pos"], 0)
        self.assertTrue(m["switch_low"])
        self.assertFalse(m["enabled"])
        self.assertIsNone(m["last_step_age"])
        self.assertEqual(st["motors"]["hr"]["marks"], 12)
        self.assertEqual(st["labels"]["31"], "stepMin")
        self.assertEqual(st["procs"], [])

    def test_state_enabled_follows_ena_pin_and_procs_have_ages(self):
        slot = self.s.claim_slot(os.getpid(), "x.py", "/x.py")
        self.s.set_pin_mode(29, rigcore.PIN_OUT, slot)
        self.s.write_pin(29, 0, slot)
        st = self.get_json("/api/state")
        self.assertTrue(st["motors"]["min"]["enabled"])
        self.assertFalse(st["motors"]["hr"]["enabled"])
        p = st["procs"][0]
        self.assertEqual(p["name"], "x.py")
        self.assertTrue(p["alive"])
        self.assertLess(p["heartbeat_age"], 2.0)
        self.assertIsNone(p["cb_age"])

    def test_state_writer_and_last_step_age(self):
        slot = self.s.claim_slot(os.getpid(), "x.py", "/x.py")
        for pin, level in ((29, 0), (31, 0), (31, 1)):
            self.s.set_pin_mode(pin, rigcore.PIN_OUT, slot)
            self.s.write_pin(pin, level, slot)
        self.s.write_pin(31, 0, slot)
        self.s.write_pin(31, 1, slot)
        m = self.get_json("/api/state")["motors"]["min"]
        self.assertGreaterEqual(m["total"], 1)
        self.assertEqual(m["writer"], slot)
        self.assertLess(m["last_step_age"], 5.0)

    def test_log_endpoint_returns_entries_after_id(self):
        slot = self.s.claim_slot(os.getpid(), "x.py", "/x.py")
        log = rigcore.ProcLog(self.s.log_path(slot), "x.py")
        self.addCleanup(log.close)
        for i in range(3):
            log.write("out", "line %d" % i, 1.0 + i)
        data = self.get_json("/api/log?after=0")
        self.assertEqual([e["s"] for e in data["entries"]], ["line 0", "line 1", "line 2"])
        last = data["last"]
        self.assertEqual(last, data["entries"][-1]["id"])
        log.write("err", "more", 9.0)
        data = self.get_json("/api/log?after=%d" % last)
        self.assertEqual([e["s"] for e in data["entries"]], ["more"])
        self.assertEqual(self.get_json("/api/log?after=junk")["entries"][0]["s"], "line 0")

    def test_index_serves_page_with_token_or_a_clear_404(self):
        status, body = self.request("GET", "/")
        page = os.path.join(rig.WEB_DIR, "live.html")
        if os.path.exists(page):
            self.assertEqual(status, 200)
            self.assertNotIn(b"{{TOKEN}}", body)
        else:
            self.assertEqual(status, 404)
            self.assertIn(b"live.html", body)
        self.assertEqual(self.request("GET", "/nope")[0], 404)

    def test_source_outside_project_is_refused(self):
        self.assertEqual(self.request("GET", "/api/source?path=" + OUTSIDE_FILE.replace("/", "%2F"))[0], 403)
        self.assertEqual(self.request("GET", "/api/source?path=..%2F..%2Fetc%2Fpasswd.py")[0], 403)
        self.assertEqual(self.request("GET", "/api/source?path=Simulator%2Fpc_rig%2F..%2F..%2FREADME.md")[0], 403)
        self.assertEqual(self.request("GET", "/api/source")[0], 403)

    def test_source_network_and_drive_paths_are_refused_without_touching_the_disk(self):
        bad = ("//evil/share/x.py", "\\\\evil\\share\\x.py", "\\\\?\\UNC\\evil\\x.py",
               "C:/x.py", "C:x.py", "Z:\\x.py", "/Functioning scripts/clock9.py:x.py")
        for path in bad:
            with mock.patch("os.path.realpath", side_effect=AssertionError("realpath(%r)" % path)) as rp, \
                    mock.patch("os.path.exists", side_effect=AssertionError("exists")), \
                    mock.patch("os.stat", side_effect=AssertionError("stat")):
                self.assertFalse(rig._inside_project(path), path)
            self.assertFalse(rp.called, path)
            self.assertEqual(self.request("GET", "/api/source?path=" + rig.urllib.parse.quote(path))[0], 403, path)
        outside = os.path.join(os.path.dirname(rigcore.PROJECT_ROOT), "x.py")
        with mock.patch("os.path.realpath", side_effect=AssertionError("realpath")) as rp:
            self.assertFalse(rig._inside_project(outside))
        self.assertFalse(rp.called)

    def test_source_symlink_out_of_project_is_refused(self):
        link = os.path.join(rigcore.PROJECT_ROOT, "Simulator", "pc_rig", "run", "link-test.py")
        os.makedirs(os.path.dirname(link), exist_ok=True)
        try:
            os.symlink(OUTSIDE_FILE, link)
        except (OSError, NotImplementedError):
            self.skipTest("cannot make symlinks here")
        self.addCleanup(os.remove, link)
        self.assertEqual(self.request("GET", "/api/source?path=Simulator%2Fpc_rig%2Frun%2Flink-test.py")[0], 403)

    def test_source_inside_project_is_served(self):
        for path in ("Functioning%20scripts%2Fclock9.py", CLOCK9.replace("/", "%2F").replace(" ", "%20")):
            status, body = self.request("GET", "/api/source?path=" + path)
            self.assertEqual(status, 200)
            self.assertIn(b"def main", body)
        self.assertEqual(self.request("GET", "/api/source?path=Functioning%20scripts%2Fgone.py")[0], 404)

    def test_control_needs_token(self):
        self.assertEqual(self.control({"action": "slip", "motor": "min"}, token=False)[0], 403)
        self.assertEqual(self.request("POST", "/api/control", {"action": "pause"}, token="wrong")[0], 403)
        self.assertEqual(self.s.clock()[2], 60.0)
        self.assertEqual(self.control({"action": "slip", "motor": "min"})[0], 200)

    def test_control_refuses_foreign_origin_and_host(self):
        for headers in ({"Origin": "http://evil.example"}, {"Host": "evil.example:%d" % self.port},
                        {"Origin": "null"}):
            status, _ = self.request("POST", "/api/control", {"action": "pause"},
                                     token=self.server.token, headers=headers)
            self.assertEqual(status, 403, headers)
        status, _ = self.request("POST", "/api/control", {"action": "pause"}, token=self.server.token,
                                 headers={"Origin": "http://localhost:%d" % self.port})
        self.assertEqual(status, 200)
        self.assertEqual(self.request("GET", "/api/state", headers={"Host": "evil.example"})[0], 403)

    def test_control_speed_pause_resume(self):
        self.assertEqual(self.control({"action": "speed", "speed": 300})[0], 200)
        st = self.get_json("/api/state")
        self.assertEqual((st["speed"], st["requested"]), (300.0, 300.0))
        self.assertEqual(self.lim.requested, 300.0)
        self.control({"action": "pause"})
        st = self.get_json("/api/state")
        self.assertTrue(st["paused"])
        self.assertEqual(st["speed"], 0.0)
        self.control({"action": "resume"})
        st = self.get_json("/api/state")
        self.assertFalse(st["paused"])
        self.assertEqual(st["speed"], 300.0)
        for bad in ({"action": "speed", "speed": -1}, {"action": "speed", "speed": "fast"},
                    {"action": "speed", "speed": float("inf")}, {"action": "speed"}):
            self.assertEqual(self.control(bad)[0], 400, bad)

    def test_control_set_time_and_hands(self):
        self.assertEqual(self.control({"action": "set_time", "time": "09:15:00"})[0], 200)
        v = datetime.datetime.fromtimestamp(self.s.vnow())
        self.assertEqual((v.hour, v.minute), (9, 15))
        self.assertEqual(self.control({"action": "set_hands", "hands": "3:00"})[0], 200)
        st = self.get_json("/api/state")
        self.assertEqual(st["motors"]["min"]["pos"], 0)
        self.assertAlmostEqual(st["motors"]["hr"]["pos"], 45641.8 / 4, delta=1)
        self.assertEqual(self.control({"action": "set_time", "time": "99:99"})[0], 400)
        self.assertEqual(self.control({"action": "set_hands", "hands": "x"})[0], 400)

    def test_control_slip_moves_disc_off_its_mark(self):
        self.assertTrue(self.s.switch_low("min"))
        self.control({"action": "slip", "motor": "min"})
        self.assertFalse(self.s.switch_low("min"))
        self.assertLess(self.s.motor("min")["pos"], 0)
        # deep inside a mark: back to 20 steps before its start
        self.s.set_motor_pos("hr", 45641.8 / 12 * 3 + 300)
        self.assertTrue(self.s.switch_low("hr"))
        self.control({"action": "slip", "motor": "hr"})
        self.assertFalse(self.s.switch_low("hr"))
        self.assertEqual(self.s.motor("hr")["pos"], 11411 - 20)  # ceil(3 * 3803.48...) - 20
        self.assertEqual(self.control({"action": "slip", "motor": "xx"})[0], 400)

    def test_control_rejects_unknown_things(self):
        self.assertEqual(self.control({"action": "explode"})[0], 400)
        self.assertEqual(self.control({"action": "run", "script": "/bin/sh"})[0], 400)
        self.assertEqual(self.control({"action": "run"})[0], 400)
        self.assertEqual(self.control({"action": "stop", "slot": "a"})[0], 400)
        self.assertEqual(self.request("POST", "/api/control", None, token=self.server.token)[0], 400)

    def test_control_run_and_stop(self):
        # "run" takes SCRIPTS keys; use a stand-in table entry for a harmless script
        folder = tempfile.mkdtemp(prefix="rig-run-")
        self.addCleanup(shutil.rmtree, folder)
        path = os.path.join(folder, "idle.py")
        with open(path, "w") as f:
            f.write("import time\nwhile True:\n    time.sleep(0.05)\n")
        saved = dict(rig.SCRIPTS)
        rig.SCRIPTS["idle"] = path
        self.addCleanup(lambda: (rig.SCRIPTS.clear(), rig.SCRIPTS.update(saved)))
        self.assertEqual(self.control({"action": "run", "script": "idle"})[0], 200)
        self.assertTrue(wait_for(lambda: self.s.slots(), 10))
        slot = self.s.slots()[0]["slot"]
        self.assertEqual(self.control({"action": "stop", "slot": slot})[0], 200)
        self.assertTrue(wait_for(lambda: self.s.slots()[0]["state"] == rigcore.SLOT_EXITED, 10))
        self.assertEqual(self.control({"action": "stop_all"})[0], 200)


class PortTest(unittest.TestCase):

    def test_server_skips_busy_port(self):
        s = make_session(self)
        sup = rig.Supervisor(s, quiet=True)
        lim = rig.SpeedLimiter(s, 1.0)
        base = free_port()
        occupant = socket.socket()
        self.addCleanup(occupant.close)
        occupant.bind(("127.0.0.1", base))
        occupant.listen(1)
        server, port = rig.make_server(s, sup, lim, port=base)
        self.addCleanup(server.server_close)
        self.assertNotEqual(port, base)
        self.assertGreater(port, base)
        self.assertEqual(server.server_address[0], "127.0.0.1")


class SupervisorTest(unittest.TestCase):

    def setUp(self):
        self.s = make_session(self, speed=1000.0)
        self.sup = rig.Supervisor(self.s, quiet=True)
        self.addCleanup(self.sup.stop_all, 1.0)
        self.folder = tempfile.mkdtemp(prefix="rig-sup-")
        self.addCleanup(shutil.rmtree, self.folder)

    def write(self, name, body):
        path = os.path.join(self.folder, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(textwrap.dedent(body))
        return path

    def slot_of(self, proc):
        found = [x for x in self.s.slots() if x["pid"] == proc.pid]
        return found[0] if found else None

    def test_stop_all_kills_stubborn_script(self):
        path = self.write("stubborn.py", """
            import time
            while True:
                try:
                    time.sleep(0.05)
                except KeyboardInterrupt:
                    pass
            """)
        proc = self.sup.launch(path)
        self.assertTrue(wait_for(lambda: self.slot_of(proc), 15))
        began = time.monotonic()
        self.sup.stop_all(grace=1.0)
        self.assertTrue(wait_for(lambda: proc.poll() is not None, 5))
        self.assertGreaterEqual(time.monotonic() - began, 0.9)  # it was given its grace first
        self.sup.tick()
        self.assertEqual(self.slot_of(proc)["state"], rigcore.SLOT_EXITED)
        self.assertNotEqual(self.slot_of(proc)["exit"], 0)

    def test_stop_lets_a_script_end_cleanly(self):
        path = self.write("polite.py", """
            import time
            try:
                while True:
                    time.sleep(0.05)
            except KeyboardInterrupt:
                print("cleanup done")
            """)
        proc = self.sup.launch(path)
        self.assertTrue(wait_for(lambda: self.slot_of(proc), 15))
        began = time.monotonic()
        self.sup.stop(self.slot_of(proc)["slot"], grace=10.0)
        self.assertLess(time.monotonic() - began, 8.0)
        self.assertEqual(proc.poll(), 0)
        info = self.slot_of(proc)
        self.assertEqual((info["state"], info["exit"]), (rigcore.SLOT_EXITED, 0))

    def test_tick_marks_a_crashed_process_as_exited(self):
        path = self.write("crash.py", """
            import os, time
            time.sleep(0.2)
            os._exit(7)
            """)
        proc = self.sup.launch(path)
        self.assertTrue(wait_for(lambda: self.slot_of(proc), 15))
        self.assertTrue(wait_for(lambda: proc.poll() is not None, 10))
        self.sup.tick()
        info = self.slot_of(proc)
        self.assertEqual((info["state"], info["exit"]), (rigcore.SLOT_EXITED, 7))

    def test_stop_signals_a_bare_pid_only_while_its_heartbeat_is_fresh(self):
        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(sleeper.wait)
        self.addCleanup(sleeper.kill)
        slot = self.s.claim_slot(sleeper.pid, "sleeper", "sleeper")
        self.sup.FRESH_S = 0.5
        time.sleep(0.7)  # heartbeat is now stale: never signalled
        self.sup.stop(slot, grace=0.3)
        self.assertIsNone(sleeper.poll())
        self.s.heartbeat(slot)  # fresh: signalled after the grace
        self.sup.stop(slot, grace=0.2)
        self.assertTrue(wait_for(lambda: sleeper.poll() is not None, 5))

    def _live_bare_child(self):
        """A process that claims a slot and heartbeats every 0.25 s, ignoring stop requests;
        not started by the supervisor (like a script the control panel started)."""
        code = textwrap.dedent("""
            import sys, time
            sys.path.insert(0, %r)
            import rigcore
            s = rigcore.Session.open(%r)
            slot = s.claim_slot(__import__("os").getpid(), "bare", "bare")
            print(slot, flush=True)
            while True:
                s.heartbeat(slot)
                time.sleep(0.25)
            """) % (rigcore.RIG_DIR, self.s.session_dir)
        child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE,
                                 universal_newlines=True)
        self.addCleanup(child.wait)
        self.addCleanup(child.stdout.close)
        self.addCleanup(child.kill)
        return child, int(child.stdout.readline())

    def test_stop_kills_a_live_bare_pid_with_default_grace(self):
        child, slot = self._live_bare_child()
        self.assertTrue(self.sup.stop(slot))
        self.assertTrue(wait_for(lambda: child.poll() is not None, 5))

    def test_stop_all_kills_a_live_bare_pid_with_default_grace(self):
        child, slot = self._live_bare_child()
        self.sup.stop_all()
        self.assertTrue(wait_for(lambda: child.poll() is not None, 5))

    def test_stop_all_kills_a_stubborn_grandchild(self):
        self.write("child.py", """
            import time
            while True:
                try:
                    time.sleep(0.05)
                except KeyboardInterrupt:
                    pass
            """)
        parent = self.write("parent.py", """
            import subprocess, time
            subprocess.Popen(["python3", "child.py"])
            while True:
                try:
                    time.sleep(0.05)
                except KeyboardInterrupt:
                    pass
            """)
        proc = self.sup.launch(parent)
        self.assertTrue(wait_for(lambda: len(self.s.slots()) == 2, 20))
        pids = [i["pid"] for i in self.s.slots()]
        self.sup.stop_all()
        self.assertTrue(wait_for(lambda: proc.poll() is not None, 5))

        def dead(pid):
            try:
                with open("/proc/%d/stat" % pid) as f:
                    return f.read().split(")")[-1].split()[0] == "Z"
            except OSError:
                return True
        if os.name != "nt":
            self.assertTrue(wait_for(lambda: all(dead(p) for p in pids), 5))
        self.assertTrue(all(i["state"] == rigcore.SLOT_EXITED for i in self.s.slots()))

    def test_tick_finishes_a_process_that_exits_during_tick(self):
        class Exiting(object):  # running at the first poll(), gone at the next one
            pid, returncode = 999999, 4

            def __init__(self):
                self.polls = 0

            def poll(self):
                self.polls += 1
                return None if self.polls == 1 else self.returncode
        slot = self.s.claim_slot(Exiting.pid, "x", "x")
        self.sup._procs.append(Exiting())
        self.sup.tick()
        self.sup.tick()
        info = [i for i in self.s.slots() if i["slot"] == slot][0]
        self.assertEqual((info["state"], info["exit"]), (rigcore.SLOT_EXITED, 4))

    def test_launch_inherits_output_unless_quiet(self):
        path = self.write("x.py", "")
        for quiet, want in ((False, None), (True, subprocess.DEVNULL)):
            with mock.patch("subprocess.Popen") as popen:
                rig.Supervisor(self.s, quiet=quiet).launch(path)
            self.assertEqual(popen.call_args[1].get("stdout"), want, quiet)
            self.assertIsNone(popen.call_args[1].get("stderr"))

    def test_stop_unknown_slot_is_harmless(self):
        self.assertFalse(self.sup.stop(5, grace=0.1))


class CleanupTest(unittest.TestCase):

    def test_old_sessions_are_deleted_but_live_ones_kept(self):
        run = tempfile.mkdtemp(prefix="rig-run-")
        self.addCleanup(shutil.rmtree, run)
        hw = rigcore.Hardware.default()
        old = rigcore.Session.create(os.path.join(run, "20200101-000000"), hw, 0, 1, 0)
        live = rigcore.Session.create(os.path.join(run, "20200102-000000"), hw, 0, 1, 0)
        live.claim_slot(os.getpid(), "x", "x")
        newer = rigcore.Session.create(os.path.join(run, "20990101-000000"), hw, 0, 1, 0)
        for s in (old, live, newer):
            self.addCleanup(s.close)
        os.makedirs(os.path.join(run, "20200103-000000"))  # junk folder
        os.makedirs(os.path.join(run, "20990102-000000"))  # younger than ours: not ours to delete
        rig.clean_old_sessions(run, "20990101-000000", stale_s=0.0)
        left = sorted(os.listdir(run))
        self.assertEqual(left, ["20200102-000000", "20990101-000000", "20990102-000000"])


class CleanupNamesTest(unittest.TestCase):

    def test_only_session_folders_are_deleted_and_names_compare_as_numbers(self):
        run = tempfile.mkdtemp(prefix="rig-run-")
        self.addCleanup(shutil.rmtree, run)
        for name in ("notes", "20200101-000000-old", "2020-01-01", "20990101-000000-2", "20990101-000000",
                     "20990101-000000-11"):
            os.makedirs(os.path.join(run, name))
        rig.clean_old_sessions(run, "20990101-000000-10", stale_s=0.0)
        self.assertEqual(sorted(os.listdir(run)),
                         ["2020-01-01", "20200101-000000-old", "20990101-000000-11", "notes"])


class MainTest(unittest.TestCase):

    def test_main_without_customtkinter_prints_help_and_starts_nothing(self):
        run = tempfile.mkdtemp(prefix="rig-run-")
        self.addCleanup(shutil.rmtree, run)
        out = io.StringIO()
        saved = sys.modules.get("customtkinter", False)
        sys.modules["customtkinter"] = None  # makes "import customtkinter" fail
        here = os.getcwd()
        os.chdir(run)  # the check must not depend on the folder the rig is started from

        def no_launch(sup, script, args=()):
            raise AssertionError("launched %s" % script)  # never start the real panel (a window)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), \
                    mock.patch.object(rig.Supervisor, "launch", no_launch):
                code = rig.main(["--no-browser", "--run-dir", run])
        finally:
            os.chdir(here)
            if saved is False:
                sys.modules.pop("customtkinter", None)
            else:
                sys.modules["customtkinter"] = saved
        self.assertNotEqual(code, 0)
        self.assertIn("pip install customtkinter", out.getvalue())
        self.assertEqual(os.listdir(run), [])

    def run_main_capturing_launch(self, argv):
        """rig.main(argv) in this process; the first launch is recorded and stops the rig."""
        run = tempfile.mkdtemp(prefix="rig-run-")
        self.addCleanup(shutil.rmtree, run)
        launched = []
        names = [n for n in ("SIGTERM", "SIGHUP") if hasattr(signal, n)]
        saved = {n: signal.getsignal(getattr(signal, n)) for n in names}
        self.addCleanup(lambda: [signal.signal(getattr(signal, n), h) for n, h in saved.items()])

        def fake_launch(sup, script, args=()):
            launched.append((script, list(args), {n: signal.getsignal(getattr(signal, n)) for n in names}))
            raise KeyboardInterrupt
        out = io.StringIO()
        with mock.patch.object(rig.Supervisor, "launch", fake_launch), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = rig.main(list(argv) + ["--no-browser", "--port", str(free_port()), "--run-dir", run])
        return code, launched, out.getvalue(), run

    def test_main_resolves_short_script_names(self):
        code, launched, out, _ = self.run_main_capturing_launch(["clock9", "--extra"])
        self.assertEqual(code, 0, out)
        self.assertEqual(len(launched), 1)
        self.assertEqual(os.path.normcase(launched[0][0]), os.path.normcase(CLOCK9))
        self.assertEqual(launched[0][1], ["--extra"])

    def test_main_stops_on_sighup_like_sigterm(self):
        if not hasattr(signal, "SIGHUP"):
            self.skipTest("no SIGHUP on this system")
        _, launched, _, _ = self.run_main_capturing_launch(["clock9"])
        handlers = launched[0][2]
        self.assertTrue(callable(handlers["SIGHUP"]))
        self.assertIs(handlers["SIGHUP"], handlers["SIGTERM"])

    def test_main_with_missing_script_exits_nonzero_and_starts_nothing(self):
        code, launched, out, run = self.run_main_capturing_launch(["nope.py"])
        self.assertNotEqual(code, 0)
        self.assertEqual(launched, [])
        self.assertIn("nope.py", out)
        self.assertEqual(os.listdir(run), [])

    def test_killed_rig_leaves_no_script_running(self):
        if os.name == "nt" or not os.path.isdir("/proc"):
            self.skipTest("needs SIGKILL and /proc (Linux)")
        run = tempfile.mkdtemp(prefix="rig-run-")
        self.addCleanup(shutil.rmtree, run)
        scripts = tempfile.mkdtemp(prefix="rig-scripts-")
        self.addCleanup(shutil.rmtree, scripts)
        script = os.path.join(scripts, "busy.py")
        with open(script, "w") as f:
            f.write(textwrap.dedent("""
                import time
                print("started", flush=True)
                try:
                    while True:
                        time.sleep(0.05)
                except KeyboardInterrupt:
                    print("stopped by KeyboardInterrupt")
                """))
        port = free_port()
        proc = subprocess.Popen([sys.executable, os.path.join(rigcore.RIG_DIR, "rig.py"), script,
                                 "--no-browser", "--port", str(port), "--run-dir", run],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(proc.wait)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())

        def child_pids():
            try:
                sess = rigcore.Session.open(os.path.join(run, os.listdir(run)[0]))
            except Exception:
                return []
            try:
                return [i["pid"] for i in sess.slots() if i["state"] == rigcore.SLOT_RUNNING]
            finally:
                sess.close()
        self.assertTrue(wait_for(child_pids, 20))
        pids = child_pids()

        def dead(pid):
            try:
                with open("/proc/%d/stat" % pid) as f:
                    return f.read().split(")")[-1].split()[0] == "Z"
            except OSError:
                return True
        self.addCleanup(lambda: [os.kill(p, signal.SIGKILL) for p in pids if not dead(p)])
        proc.kill()  # SIGKILL: no finally, no stop_all
        proc.wait()
        self.assertTrue(wait_for(lambda: all(dead(p) for p in pids), rigrun.ALIVE_STALE_S + 10),
                        "rigrun child still running after the rig was killed")
        session_dir = os.path.join(run, os.listdir(run)[0])
        sess = rigcore.Session.open(session_dir)
        self.addCleanup(sess.close)
        self.assertEqual([(i["state"], i["exit"]) for i in sess.slots()], [(rigcore.SLOT_EXITED, 0)])
        said = [e["s"] for e in rigcore.LogTail(session_dir).poll()]
        self.assertIn("stopped by KeyboardInterrupt", said)

    def test_main_runs_a_script_and_exits_zero_on_interrupt(self):
        run = tempfile.mkdtemp(prefix="rig-run-")
        self.addCleanup(shutil.rmtree, run)
        scripts = tempfile.mkdtemp(prefix="rig-scripts-")
        self.addCleanup(shutil.rmtree, scripts)
        script = os.path.join(scripts, "idle.py")
        with open(script, "w") as f:
            f.write("import time\nwhile True:\n    time.sleep(0.05)\n")
        port = free_port()
        cmd = [sys.executable, os.path.join(rigcore.RIG_DIR, "rig.py"), script, "--start", "11:59:30",
               "--speed", "30", "--no-browser", "--port", str(port), "--run-dir", run]
        kwargs = {}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                universal_newlines=True, **kwargs)

        def finish():
            if proc.poll() is None:
                proc.kill()
            proc.communicate()
        self.addCleanup(finish)

        def state():
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            try:
                conn.request("GET", "/api/state")
                return json.loads(conn.getresponse().read().decode("utf-8"))
            except (OSError, ValueError):
                return None
            finally:
                conn.close()
        self.assertTrue(wait_for(lambda: (state() or {}).get("procs"), 20))
        st = state()
        self.assertEqual(st["requested"], 30.0)
        if os.name == "nt":
            self.skipTest("no SIGINT delivery to a child on Windows")
        proc.send_signal(signal.SIGINT)
        try:
            proc.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            self.fail("rig did not exit on SIGINT")
        self.assertEqual(proc.returncode, 0)
        sess = rigcore.Session.open(os.path.join(run, os.listdir(run)[0]))
        self.addCleanup(sess.close)
        self.assertTrue(all(x["state"] == rigcore.SLOT_EXITED for x in sess.slots()))


if __name__ == "__main__":
    unittest.main()


class AutoClockRigTest(unittest.TestCase):
    """The rig's support for auto_clock: script names, environment, seeded reference, CLI."""

    def test_clock_scripts_known(self):
        self.assertEqual(rig._script_key("clockd"), "clockd")
        self.assertEqual(rig._script_key("autopanel"), "autopanel")
        self.assertEqual(rig._script_key(os.path.join(rig.PROJECT_ROOT, "auto_clock", "clockd.py")), "clockd")
        for key in ("clockd", "autopanel"):
            self.assertTrue(os.path.isfile(rig.resolve_script(rig.SCRIPTS[key])), key)
        help_text = rig.build_parser().format_help()
        for name in ("clockd", "autopanel", "auto"):
            self.assertIn(name, help_text)

    def test_clock_dirs(self):
        base = os.path.join("x", "session")
        self.assertEqual(rig.clock_dirs(base), (os.path.join(base, "clock", "run"),
                                                os.path.join(base, "clock", "state")))

    def test_launch_sets_clock_env(self):
        s = make_session(self, speed=100.0)
        sup = rig.Supervisor(s, quiet=True)
        self.addCleanup(sup.stop_all, 1.0)
        folder = tempfile.mkdtemp(prefix="rig-env-")
        self.addCleanup(shutil.rmtree, folder)
        script = os.path.join(folder, "env.py")
        with open(script, "w", encoding="utf-8") as f:
            f.write(textwrap.dedent("""
                import json, os, sys
                keys = ("MJW_CLOCK_RUN_DIR", "MJW_CLOCK_STATE_DIR", "MJW_CLOCK_TIME_SYNC", "MJW_CLOCK_LOCK")
                with open(sys.argv[1], "w") as out:
                    json.dump({k: os.environ.get(k) for k in keys}, out)
            """))
        run_dir, state_dir = rig.clock_dirs(s.session_dir)

        def launch(out, env):
            with mock.patch.dict(os.environ, env):
                if "MJW_CLOCK_TIME_SYNC" not in env:
                    os.environ.pop("MJW_CLOCK_TIME_SYNC", None)
                proc = sup.launch(script, [out])
            self.assertEqual(proc.wait(30), 0)
            with open(out, encoding="utf-8") as f:
                return json.load(f)

        seen = launch(os.path.join(folder, "a.json"), {})
        self.assertEqual(seen, {"MJW_CLOCK_RUN_DIR": run_dir, "MJW_CLOCK_STATE_DIR": state_dir,
                                "MJW_CLOCK_TIME_SYNC": "assume",
                                "MJW_CLOCK_LOCK": os.path.join(s.session_dir, "clock", "lock")})
        seen = launch(os.path.join(folder, "b.json"),
                      {"MJW_CLOCK_TIME_SYNC": "never", "MJW_CLOCK_RUN_DIR": "/elsewhere"})
        self.assertEqual(seen["MJW_CLOCK_TIME_SYNC"], "never")  # an exported value survives
        self.assertEqual(seen["MJW_CLOCK_RUN_DIR"], run_dir)  # the folders are always the session's

    def test_seed_clock_reference(self):
        s = make_session(self, hands_minutes=150.0)  # 2:30: the hour disc halfway between marks 2 and 3
        folder = tempfile.mkdtemp(prefix="rig-seed-")
        self.addCleanup(shutil.rmtree, folder)
        state_dir = os.path.join(folder, "state")
        marks = rig.seed_clock_reference(s, state_dir)
        self.assertEqual((marks["minute"], marks["hour"]), (0, 2))
        with open(os.path.join(state_dir, "marks.json"), encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual((saved["minute"], saved["hour"]), (0, 2))
        self.assertIn("saved", saved)

    def test_date_option(self):
        args, _ = rig.build_parser().parse_known_args(["--date", "2027-10-31"])
        self.assertEqual(args.date, "2027-10-31")
        args, _ = rig.build_parser().parse_known_args(["--no-clock-reference"])
        self.assertTrue(args.no_clock_reference)
        run = tempfile.mkdtemp(prefix="rig-run-")
        self.addCleanup(shutil.rmtree, run)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), \
                mock.patch.object(rig.Supervisor, "launch", side_effect=AssertionError("launched")):
            code = rig.main(["clockd", "--date", "2027-13-01", "--no-browser", "--run-dir", run])
        self.assertEqual(code, 2)
        self.assertIn("2027-13-01", out.getvalue())
        self.assertEqual(os.listdir(run), [])

    def test_auto_launches_clockd_then_panel_and_seeds(self):
        run = tempfile.mkdtemp(prefix="rig-run-")
        self.addCleanup(shutil.rmtree, run)
        names = [n for n in ("SIGTERM", "SIGHUP") if hasattr(signal, n)]
        saved = {n: signal.getsignal(getattr(signal, n)) for n in names}
        self.addCleanup(lambda: [signal.signal(getattr(signal, n), h) for n, h in saved.items()])
        launched = []

        def fake_launch(sup, script, args=()):
            launched.append((sup.session.session_dir, script))
            if len(launched) == 2:
                raise KeyboardInterrupt

        out = io.StringIO()
        with mock.patch.object(rig.Supervisor, "launch", fake_launch), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = rig.main(["auto", "--no-browser", "--port", str(free_port()), "--run-dir", run])
        self.assertEqual(code, 0, out.getvalue())
        self.assertEqual([os.path.basename(script) for _, script in launched], ["clockd.py", "panel.py"])
        session_dir = launched[0][0]
        run_dir, state_dir = rig.clock_dirs(session_dir)
        self.assertTrue(os.path.isfile(os.path.join(state_dir, "marks.json")))
        self.assertIn("clockctl: MJW_CLOCK_RUN_DIR=%s python3 auto_clock/clockctl.py status" % run_dir,
                      out.getvalue())

    def test_no_clock_reference_skips_seeding(self):
        run = tempfile.mkdtemp(prefix="rig-run-")
        self.addCleanup(shutil.rmtree, run)
        launched = []

        def fake_launch(sup, script, args=()):
            launched.append(sup.session.session_dir)
            raise KeyboardInterrupt

        names = [n for n in ("SIGTERM", "SIGHUP") if hasattr(signal, n)]
        saved = {n: signal.getsignal(getattr(signal, n)) for n in names}
        self.addCleanup(lambda: [signal.signal(getattr(signal, n), h) for n, h in saved.items()])
        out = io.StringIO()
        with mock.patch.object(rig.Supervisor, "launch", fake_launch), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = rig.main(["clockd", "--no-clock-reference", "--no-browser", "--port", str(free_port()),
                             "--run-dir", run])
        self.assertEqual(code, 0, out.getvalue())
        _, state_dir = rig.clock_dirs(launched[0])
        self.assertFalse(os.path.exists(os.path.join(state_dir, "marks.json")))
