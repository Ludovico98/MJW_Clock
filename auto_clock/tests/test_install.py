"""install.sh in test mode (MJW_INSTALL_ROOT): files land in a temporary tree, nothing runs."""
import os
import re
import subprocess
import tempfile
import unittest

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTALL = os.path.join(APP_DIR, "install.sh")
SPEC = os.path.join(os.path.dirname(APP_DIR), "docs", "superpowers", "specs", "2026-11-28-auto-clock-design.md")
OLD_ICON = "[Desktop Entry]\nName=MJW Clock Control\nExec=/home/pi/MJW_Clock/Ludo Test Script/launch_clock_ui.sh\n"


class InstallTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = self._tmp.name
        self.home = os.path.join(self.root, "home", "pi")
        os.makedirs(os.path.join(self.home, "Desktop"))

    def fake_pgrep(self, lines):
        """A pgrep stand-in that reports these processes (none: exit 1, like pgrep)."""
        path = os.path.join(self.root, "fake-pgrep")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\n")
            for line in lines:
                fh.write("echo '%s'\n" % line)
            fh.write("exit %d\n" % (0 if lines else 1))
        os.chmod(path, 0o755)
        return path

    def install(self, root=True, running=()):
        env = dict(os.environ)
        env.pop("SUDO_USER", None)
        env.pop("MJW_INSTALL_ROOT", None)
        if root:
            env["MJW_INSTALL_ROOT"] = self.root
        env["MJW_INSTALL_HOME"] = self.home
        env["MJW_INSTALL_PGREP"] = self.fake_pgrep(list(running))
        result = subprocess.run(["bash", INSTALL], env=env, capture_output=True, text=True, timeout=60,
                                stdin=subprocess.DEVNULL)
        return result

    def read(self, *parts):
        with open(os.path.join(*parts), encoding="utf-8") as fh:
            return fh.read()

    def test_install_writes_unit_with_paths(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        unit = self.read(self.root, "etc", "systemd", "system", "mjw-clock.service")
        self.assertIn("ExecStart=/usr/bin/python3 %s/clockd.py" % APP_DIR, unit)
        self.assertIn("WorkingDirectory=%s" % APP_DIR, unit)
        self.assertIn("RuntimeDirectory=mjw-clock", unit)
        self.assertIn("User=pi", unit)
        self.assertIn("skipped: systemctl", result.stdout)

    def test_install_writes_panel_entries(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for path in (os.path.join(self.home, ".config", "autostart", "mjw-clock-panel.desktop"),
                     os.path.join(self.home, "Desktop", "MJW_Clock.desktop")):
            with self.subTest(path=path):
                self.assertTrue(os.access(path, os.X_OK))
                self.assertIn("Exec=python3 %s/panel.py" % APP_DIR, self.read(path))

    def test_old_icon_moved_not_deleted(self):
        old = os.path.join(self.home, "Desktop", "MJW_Clock_Control.desktop")
        with open(old, "w", encoding="utf-8") as fh:
            fh.write(OLD_ICON)
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(os.path.exists(old))
        moved = os.path.join(self.home, "MJW_Clock_old_icon", "MJW_Clock_Control.desktop")
        self.assertEqual(self.read(moved), OLD_ICON)
        self.assertIn("MJW_Clock_old_icon", result.stdout)

    def test_reports_old_autostart(self):
        os.makedirs(os.path.join(self.root, "etc"))
        rc = os.path.join(self.root, "etc", "rc.local")
        line = "python3 /home/pi/MJW_Clock/Functioning scripts/clock9.py &"
        content = "#!/bin/sh -e\n%s\nexit 0\n" % line
        with open(rc, "w", encoding="utf-8") as fh:
            fh.write(content)
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = result.stdout.split("== possible old clock autostart (not changed) ==", 1)
        self.assertEqual(len(report), 2, result.stdout)
        self.assertIn(line, report[1])
        self.assertNotIn("none found", report[1])
        self.assertEqual(self.read(rc), content)

    def test_refuses_while_old_program_runs(self):
        line = "4242 python3 /home/pi/MJW_Clock/Functioning scripts/clock9.py"
        result = self.install(running=[line])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("still running", result.stdout + result.stderr)
        self.assertIn(line, result.stdout + result.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.root, "etc", "systemd", "system", "mjw-clock.service")))

    def test_reports_more_autostart_places(self):
        places = {
            os.path.join(self.root, "etc", "xdg", "autostart", "old.desktop"):
                "Exec=python3 /home/pi/MJW_Clock/Functioning scripts/skiphour.py\n",
            os.path.join(self.root, "etc", "cron.d", "clock"):
                "@reboot pi python3 /home/pi/MJW_Clock/Ludo Test Script/sethour.py 12\n",
            os.path.join(self.root, "etc", "xdg", "lxsession", "LXDE-pi", "autostart"):
                "@python3 /home/pi/MJW_Clock/Ludo Test Script/setmin.py 0\n",
            os.path.join(self.home, ".bashrc"): "python3 ~/MJW_Clock/Functioning\\ scripts/clock9.py &\n",
            os.path.join(self.home, ".profile"): "python3 ~/MJW_Clock/Ludo\\ Test\\ Script/UserInterface.py &\n",
        }
        for path, text in places.items():
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = result.stdout.split("== possible old clock autostart (not changed) ==", 1)[1]
        for path, text in places.items():
            with self.subTest(path=path):
                self.assertIn(path, report)
                self.assertIn(text.strip(), report)

    def test_reports_none_found(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = result.stdout.split("== possible old clock autostart (not changed) ==", 1)[1]
        self.assertIn("none found", report)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "running as root")
    def test_refuses_without_sudo(self):
        result = self.install(root=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("run with sudo", result.stdout + result.stderr)

    def test_unit_matches_spec(self):
        spec = self.read(SPEC)
        after = spec.split("**`mjw-clock.service`:**", 1)[1]
        block = re.search(r"```[^\n]*\n(.*?)```", after, re.S).group(1)
        self.assertEqual(self.read(APP_DIR, "mjw-clock.service").strip(), block.strip())

    def test_install_script_syntax(self):
        result = subprocess.run(["bash", "-n", INSTALL], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
