"""probe.sh: the read-only Pi survey. Safe to run on a PC: it changes nothing."""
import os
import subprocess
import tempfile
import unittest

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = os.path.join(APP_DIR, "probe.sh")


class ProbeTest(unittest.TestCase):
    def test_probe_syntax_and_run(self):
        syntax = subprocess.run(["bash", "-n", PROBE], capture_output=True, text=True, timeout=30)
        self.assertEqual(syntax.returncode, 0, syntax.stderr)
        with tempfile.TemporaryDirectory() as out_dir:
            result = subprocess.run(["bash", PROBE, out_dir], capture_output=True, text=True, timeout=120,
                                    stdin=subprocess.DEVNULL)
            self.assertEqual(result.returncode, 0, result.stderr)
            files = os.listdir(out_dir)
            self.assertEqual(len(files), 1)
            self.assertTrue(files[0].startswith("probe-") and files[0].endswith(".txt"))
            self.assertEqual(result.stdout.strip(), os.path.join(out_dir, files[0]))
            with open(os.path.join(out_dir, files[0]), encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        for heading in ("== git ==", "== autostart ==", "== time ==", "== system ==",
                        "== python packages ==", "== network ==", "== gpio access =="):
            self.assertIn(heading, text)
        self.assertIn("sudo crontab -l", text)

    def test_probe_uses_no_sudo_and_never_imports_gpio(self):
        with open(PROBE, encoding="utf-8") as fh:
            lines = [line for line in fh if not line.lstrip().startswith("#")]
        code = "".join(lines)
        self.assertNotIn("import RPi", code)
        self.assertNotRegex(code.replace("(run: sudo crontab -l)", ""), r"\bsudo\b")


if __name__ == "__main__":
    unittest.main()
