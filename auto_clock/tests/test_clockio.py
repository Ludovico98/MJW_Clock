"""Shared helpers: folders, JSON files, status and commands, marks, lock, settings, sync, guard."""
import json
import os
import subprocess
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import clockio


def _settings_data():
    with open(clockio.SETTINGS_PATH, encoding="utf-8") as fh:
        return json.load(fh)


class FolderTest(unittest.TestCase):
    def test_dirs_from_env_and_defaults(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("MJW_CLOCK_RUN_DIR", None)
            os.environ.pop("MJW_CLOCK_STATE_DIR", None)
            self.assertEqual(clockio.run_dir(), "/run/mjw-clock")
            self.assertEqual(clockio.state_dir(), os.path.join(clockio.HERE, "state"))
            os.environ["MJW_CLOCK_RUN_DIR"] = "/tmp/a"
            os.environ["MJW_CLOCK_STATE_DIR"] = "/tmp/b"
            self.assertEqual(clockio.run_dir(), "/tmp/a")
            self.assertEqual(clockio.state_dir(), "/tmp/b")


class JsonFileTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_write_json_atomic_leaves_no_tmp(self):
        path = os.path.join(self.dir, "x.json")
        clockio.write_json_atomic(path, {"a": 1})
        self.assertEqual(os.listdir(self.dir), ["x.json"])
        clockio.write_json_atomic(path, {"a": 2}, durable=True)
        self.assertEqual(os.listdir(self.dir), ["x.json"])
        self.assertEqual(clockio.read_json(path), {"a": 2})

    def test_read_json_missing_and_broken_give_none(self):
        self.assertIsNone(clockio.read_json(os.path.join(self.dir, "missing.json")))
        path = os.path.join(self.dir, "broken.json")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write('{"a": ')
        self.assertIsNone(clockio.read_json(path))

    def test_status_roundtrip_and_age(self):
        clockio.write_status(self.dir, {"state": "running", "updated": 100})
        status = clockio.read_status(self.dir)
        self.assertEqual(status["state"], "running")
        self.assertEqual(clockio.status_age(status, 112), 12.0)
        self.assertIsNone(clockio.status_age(None, 112))
        self.assertIsNone(clockio.status_age({"updated": "x"}, 112))
        self.assertIsNone(clockio.status_age({"updated": True}, 112))
        self.assertIsNone(clockio.read_status(os.path.join(self.dir, "nowhere")))


class FreshStatusTest(unittest.TestCase):
    def test_fresh_status_by_field_or_file_time(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(clockio.fresh_status(d, time.time()), (None, None))
            now = time.time()
            clockio.write_status(d, {"state": "running", "updated": now - 2})
            status, age = clockio.fresh_status(d, now)
            self.assertEqual(status["state"], "running")
            self.assertLess(age, 3)
            # a service on the rig's simulated clock, 13 h ahead: the file time decides
            clockio.write_status(d, {"state": "running", "updated": now + 13 * 3600})
            status, age = clockio.fresh_status(d, time.time())
            self.assertIsNotNone(status)
            self.assertLess(age, 3)
            # both old: not running
            clockio.write_status(d, {"state": "running", "updated": now - 30})
            path = os.path.join(d, clockio.STATUS_FILE)
            os.utime(path, (now - 30, now - 30))
            status, age = clockio.fresh_status(d, now)
            self.assertEqual(status["state"], "running")
            self.assertIsNone(age)


class CommandTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = self._tmp.name
        self.path = os.path.join(self.dir, clockio.COMMAND_FILE)

    def tearDown(self):
        self._tmp.cleanup()

    def _write_raw(self, text):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def test_send_command_needs_existing_dir(self):
        with self.assertRaises(OSError):
            clockio.send_command(os.path.join(self.dir, "gone"), "stop")
        with self.assertRaises(ValueError):
            clockio.send_command(self.dir, "dance")

    def test_take_command_valid_and_deletes(self):
        self.assertEqual(clockio.take_command(self.dir), (None, None))
        clockio.send_command(self.dir, "set-reference", hour=3)
        cmd, reason = clockio.take_command(self.dir)
        self.assertIsNone(reason)
        self.assertEqual((cmd["cmd"], cmd["hour"]), ("set-reference", 3))
        self.assertIn("sent", cmd)
        self.assertEqual(os.listdir(self.dir), [])
        for name in ("resync", "stop", "start"):
            clockio.send_command(self.dir, name)
            cmd, reason = clockio.take_command(self.dir)
            self.assertEqual((cmd["cmd"], reason), (name, None))

    def test_take_command_rejects_and_deletes(self):
        bad = ['{"cmd": ', "[]", '{"cmd": "dance"}', '{"cmd": "set-reference"}',
               '{"cmd": "set-reference", "hour": 0}', '{"cmd": "set-reference", "hour": 13}',
               '{"cmd": "set-reference", "hour": "3"}', '{"cmd": "set-reference", "hour": true}',
               '{"cmd": "set-reference", "minute": 60}']
        for text in bad:
            with self.subTest(text=text):
                self._write_raw(text)
                cmd, reason = clockio.take_command(self.dir)
                self.assertIsNone(cmd)
                self.assertTrue(reason)
                self.assertEqual(os.listdir(self.dir), [])


class MarksTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = os.path.join(self._tmp.name, "state")
        self.settings = clockio.load_settings()

    def tearDown(self):
        self._tmp.cleanup()

    def _write_raw(self, text):
        os.makedirs(self.dir, exist_ok=True)
        with open(os.path.join(self.dir, clockio.MARKS_FILE), "w", encoding="utf-8") as fh:
            fh.write(text)

    def test_load_marks_rejects_bad_values(self):
        self.assertEqual(clockio.load_marks(self.dir, self.settings), {"minute": None, "hour": None})
        self._write_raw('{"minute": 0, "hour": 12}')
        self.assertEqual(clockio.load_marks(self.dir, self.settings), {"minute": 0, "hour": None})
        self._write_raw('{"minute": 0, "hour": "3"}')
        self.assertIsNone(clockio.load_marks(self.dir, self.settings)["hour"])
        self._write_raw('{"minute": 0, "hour": -1}')
        self.assertIsNone(clockio.load_marks(self.dir, self.settings)["hour"])
        self._write_raw('{"minute": 0, "hour": true}')
        self.assertIsNone(clockio.load_marks(self.dir, self.settings)["hour"])
        self._write_raw('{"minute": 0, "ho')
        self.assertEqual(clockio.load_marks(self.dir, self.settings), {"minute": None, "hour": None})
        clockio.save_marks(self.dir, {"minute": 0, "hour": 4})
        self.assertEqual(clockio.load_marks(self.dir, self.settings), {"minute": 0, "hour": 4})
        saved = clockio.read_json(os.path.join(self.dir, clockio.MARKS_FILE))
        self.assertIn("saved", saved)


class LockTest(unittest.TestCase):
    def test_lock_second_acquire_raises(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "mjw-clock.lock")
            first = clockio.acquire_lock(path)
            try:
                with self.assertRaises(clockio.AlreadyRunning):
                    clockio.acquire_lock(path)
            finally:
                first.close()
            again = clockio.acquire_lock(path)  # free again once the holder closes it
            again.close()

    def test_lock_path_is_fixed_not_in_the_run_folder(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("MJW_CLOCK_LOCK", None)
            os.environ["MJW_CLOCK_RUN_DIR"] = "/tmp/somewhere-else"
            self.assertEqual(clockio.lock_path(), "/run/lock/mjw-clock.lock")
            os.environ["MJW_CLOCK_LOCK"] = "/tmp/rig-session/clock/lock"
            self.assertEqual(clockio.lock_path(), "/tmp/rig-session/clock/lock")


class SettingsTest(unittest.TestCase):
    def test_load_settings_valid_file(self):
        s = clockio.load_settings()
        self.assertEqual(s.hands["hour"].marks_per_turn, 12)
        self.assertEqual(s.hands["minute"].name, "minute")
        self.assertEqual(s.hands["minute"].steps_per_turn, 47087.1)
        self.assertEqual((s.hands["hour"].step, s.hands["hour"].switch), (37, 22))
        self.assertEqual(s.enable_level, "LOW")

    def test_load_settings_errors(self):
        def broken(change):
            data = _settings_data()
            change(data)
            return json.dumps(data)

        cases = {
            "no hands": broken(lambda d: d.pop("hands")),
            "turn 0": broken(lambda d: d["hands"]["hour"].update(steps_per_turn=0)),
            "marks 0": broken(lambda d: d["hands"]["minute"].update(marks_per_turn=0)),
            "level": broken(lambda d: d.update(enable_level="low")),
            "pin": broken(lambda d: d["hands"]["hour"].update(step="37")),
            "fast 0": broken(lambda d: d.update(fast_delay=0)),
            "json": '{"time_zone": ',
        }
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "settings.json")
            for label, text in cases.items():
                with self.subTest(case=label):
                    with open(path, "w", encoding="utf-8") as fh:
                        fh.write(text)
                    with self.assertRaises(ValueError) as ctx:
                        clockio.load_settings(path)
                    self.assertTrue(str(ctx.exception).startswith("settings.json:"), str(ctx.exception))
            with self.assertRaises(ValueError) as ctx:
                clockio.load_settings(os.path.join(d, "missing.json"))
            self.assertTrue(str(ctx.exception).startswith("settings.json:"))


class TimeSyncTest(unittest.TestCase):
    def _run(self, replies):
        calls = []

        def run(cmd, **kwargs):
            calls.append(cmd)
            reply = replies[len(calls) - 1]
            if isinstance(reply, BaseException):
                raise reply
            return SimpleNamespace(returncode=reply[0], stdout=reply[1])

        return run, calls

    def test_time_synced_paths(self):
        run, calls = self._run([(0, "yes\n")])
        self.assertTrue(clockio.time_synced(False, env={}, run=run))
        self.assertEqual(calls[0], ["timedatectl", "show", "-p", "NTPSynchronized", "--value"])
        run, _ = self._run([(0, "no\n")])
        self.assertFalse(clockio.time_synced(False, env={}, run=run))
        run, calls = self._run([(1, ""), (0, "  Local time: x\n  System clock synchronized: yes\n")])
        self.assertTrue(clockio.time_synced(False, env={}, run=run))
        self.assertEqual(calls[1], ["timedatectl", "status"])
        run, _ = self._run([(1, ""), (0, "  System clock synchronized: no\n")])
        self.assertFalse(clockio.time_synced(False, env={}, run=run))
        run, _ = self._run([OSError("no timedatectl")])
        self.assertFalse(clockio.time_synced(False, env={}, run=run))
        run, _ = self._run([subprocess.TimeoutExpired("timedatectl", 10)])
        self.assertFalse(clockio.time_synced(False, env={}, run=run))
        run, calls = self._run([])
        self.assertTrue(clockio.time_synced(False, env={"MJW_CLOCK_TIME_SYNC": "assume"}, run=run))
        self.assertFalse(clockio.time_synced(True, env={"MJW_CLOCK_TIME_SYNC": "never"}, run=run))
        self.assertTrue(clockio.time_synced(True, env={}, run=run))
        self.assertEqual(calls, [])


class GuardTest(unittest.TestCase):
    def test_guard_refuses_non_arm_without_rig(self):
        message = clockio.gpio_guard(env={}, machine="x86_64")
        self.assertIn("rig.py", message)
        self.assertIsNone(clockio.gpio_guard(env={"MJW_RIG_DIR": "/x"}, machine="x86_64"))
        self.assertIsNone(clockio.gpio_guard(env={}, machine="armv7l"))
        self.assertIsNone(clockio.gpio_guard(env={}, machine="aarch64"))
        self.assertIsNone(clockio.gpio_guard(env={}, machine="AArch64"))


if __name__ == "__main__":
    unittest.main()
