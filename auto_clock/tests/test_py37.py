"""auto_clock must run on Python 3.7 (the Pi may still have it) as well as on a newer PC Python."""
import ast
import importlib.util
import os
import re
import unittest

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RIG_TEST = os.path.join(os.path.dirname(APP_DIR), "Simulator", "pc_rig", "tests", "test_py37.py")


def _rig_patterns():
    """The rig's regex lists, loaded by path: our own test package is also called "tests"."""
    spec = importlib.util.spec_from_file_location("rig_test_py37", RIG_TEST)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.NEWER_THAN_37, module.FORBIDDEN


NEWER_THAN_37, FORBIDDEN = _rig_patterns()


def app_sources():
    for root, dirs, files in os.walk(APP_DIR):
        dirs[:] = [d for d in dirs if d not in ("state", "__pycache__")]
        for name in sorted(files):
            if name.endswith(".py"):
                yield os.path.join(root, name)


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


class Python37Test(unittest.TestCase):
    def test_sources_parse_as_python37(self):
        paths = list(app_sources())
        self.assertTrue(paths)
        for path in paths:
            with self.subTest(path=path):
                ast.parse(read(path), filename=path, feature_version=(3, 7))

    def test_no_stdlib_names_newer_than_python37(self):
        self._scan(NEWER_THAN_37)

    def test_no_os_kill_with_signal_zero(self):
        self._scan(FORBIDDEN)

    def _scan(self, patterns):
        me = os.path.abspath(__file__)
        for path in app_sources():
            if os.path.abspath(path) == me:
                continue
            text = read(path)
            for pat in patterns:
                with self.subTest(path=path, pattern=pat):
                    self.assertIsNone(re.search(pat, text), "found %s in %s" % (pat, path))


if __name__ == "__main__":
    unittest.main()
