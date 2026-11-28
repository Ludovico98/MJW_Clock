"""The rig must run on Python 3.7 (the Pi may have it) as well as on a newer PC Python."""
import ast
import os
import re
import unittest

RIG_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Names that exist only from Python 3.8 or later. feature_version cannot see them.
NEWER_THAN_37 = [
    r"functools\.cached_property", r"math\.prod\b", r"math\.isqrt", r"math\.dist\b",
    r"shlex\.join", r"importlib\.metadata", r"typing\.Literal", r"typing\.Protocol",
    r"typing\.Final", r"typing\.TypedDict", r"\.removeprefix\(", r"\.removesuffix\(",
    r"\bzoneinfo\b", r"\bgraphlib\b", r"asyncio\.to_thread", r"os\.waitstatus_to_exitcode",
    r"from typing import [^\n]*\b(Literal|Protocol|Final|TypedDict)\b",
]
# Never allowed: os.kill(pid, 0) is not a harmless check on Windows (it can kill the process).
FORBIDDEN = [r"os\.kill\([^)]*,\s*0\s*\)"]


def rig_sources():
    for root, dirs, files in os.walk(RIG_DIR):
        dirs[:] = [d for d in dirs if d not in ("run", "__pycache__")]
        for name in sorted(files):
            if name.endswith(".py"):
                yield os.path.join(root, name)


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


class Python37Test(unittest.TestCase):
    def test_rig_sources_parse_as_python37(self):
        paths = list(rig_sources())
        self.assertTrue(paths)
        for path in paths:
            with self.subTest(path=path):
                ast.parse(read(path), filename=path, feature_version=(3, 7))

    def test_no_stdlib_names_newer_than_python37(self):
        self._scan(NEWER_THAN_37, skip_self=True)

    def test_no_os_kill_with_signal_zero(self):
        self._scan(FORBIDDEN, skip_self=True)

    def _scan(self, patterns, skip_self):
        me = os.path.abspath(__file__)
        for path in rig_sources():
            if skip_self and os.path.abspath(path) == me:
                continue
            text = read(path)
            for pat in patterns:
                with self.subTest(path=path, pattern=pat):
                    self.assertIsNone(re.search(pat, text), "found %s in %s" % (pat, path))


if __name__ == "__main__":
    unittest.main()
