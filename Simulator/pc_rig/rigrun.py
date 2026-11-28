"""Run a Pi script unmodified against the rig:  python rigrun.py <script> [args...]

Needs MJW_RIG_DIR (the session folder). The script gets a process slot and a log,
the simulated clock (simtime), the fake RPi.GPIO and, through a patched
subprocess.Popen, the same for any "python3 x.py" child it starts.

Python 3.7+ standard library only.
"""
import os
import runpy
import subprocess
import sys
import threading
import time
import traceback
import _thread

import rigcore
import simtime

RIG_DIR = os.path.dirname(os.path.abspath(__file__))
RIGRUN_PATH = os.path.join(RIG_DIR, "rigrun.py")
FAKES_DIR = os.path.join(RIG_DIR, "fakes")
ENV_SESSION = "MJW_RIG_DIR"
HEARTBEAT_S = 0.25  # real seconds between heartbeats
INTERRUPT_S = 1.0  # real seconds between KeyboardInterrupts while a stop is requested
ALIVE_FILE = "alive"  # in the session folder; the running rig touches it about once a second
ALIVE_STALE_S = 10.0  # real seconds without a touch (or the file gone): the rig died, stop the script

# State files that scripts keep next to themselves. Under the rig they would land in the script's
# own folder (the owner's working copy) holding simulated hand positions, so the file name is
# pointed into the session folder, shared by all processes of the session:
# module name -> (module-level attribute that holds the file name, file name in the session folder).
# A module without that attribute is left alone.
REDIRECTS = {"clock_state": ("_STATE_FILENAME", "clock_state.json")}

_PYTHON_NAMES = ("python3", "python", "python3.exe", "python.exe")


def _is_python(arg):
    return isinstance(arg, str) and arg.replace("\\", "/").rsplit("/", 1)[-1].lower() in _PYTHON_NAMES


def rewrite_command(args):
    """["python3", "x.py", ...] -> [sys.executable, RIGRUN_PATH, "x.py", ...]; anything else unchanged."""
    if isinstance(args, (list, tuple)) and len(args) >= 2 and _is_python(args[0]) \
            and isinstance(args[1], str) and args[1].lower().endswith(".py"):
        return [sys.executable, RIGRUN_PATH] + list(args[1:])
    return args


_RealPopen = subprocess.Popen


class _RigPopen(_RealPopen):
    def __init__(self, args, *a, **kw):
        _RealPopen.__init__(self, rewrite_command(args), *a, **kw)


class _LogStream(object):
    """Passes writes to the real stream and copies complete lines to the process log."""

    def __init__(self, real, kind, log, session):
        self._real, self._kind, self._log, self._session = real, kind, log, session
        self._buf = ""
        self._lock = threading.Lock()

    def write(self, text):
        n = self._real.write(text)
        if isinstance(text, str):
            with self._lock:
                self._buf += text
                *lines, self._buf = self._buf.split("\n")
                for line in lines:
                    self._emit(line.rstrip("\r"))
        return n

    def writelines(self, lines):
        for line in lines:
            self.write(line)

    def _emit(self, line):
        try:
            self._log.write(self._kind, line, self._session.vnow())
        except Exception:
            pass

    def close_log(self):
        """Log a last line that had no newline."""
        with self._lock:
            if self._buf:
                self._emit(self._buf)
                self._buf = ""

    def __getattr__(self, name):
        return getattr(self._real, name)


class _RedirectLoader(object):
    """Wraps a module's loader: after the module has run, point its state file into the session."""

    def __init__(self, loader, attr, path):
        self._loader, self._attr, self._path = loader, attr, path

    def create_module(self, spec):
        create = getattr(self._loader, "create_module", None)
        return create(spec) if create is not None else None

    def exec_module(self, module):
        self._loader.exec_module(module)
        if hasattr(module, self._attr):
            setattr(module, self._attr, self._path)  # os.path.join(folder, absolute) is absolute

    def __getattr__(self, name):  # get_source, get_filename, ... for tracebacks and inspect
        return getattr(self._loader, name)


class _RedirectFinder(object):
    """A sys.meta_path finder for the REDIRECTS modules: finds them as usual, wraps the loader."""

    def __init__(self, session_dir):
        self._session_dir = session_dir

    def find_spec(self, fullname, path=None, target=None):
        if fullname not in REDIRECTS:
            return None
        spec = None
        for finder in sys.meta_path:
            find = getattr(finder, "find_spec", None)
            if finder is self or find is None:
                continue
            spec = find(fullname, path, target)
            if spec is not None:
                break
        if spec is None or spec.loader is None or not hasattr(spec.loader, "exec_module"):
            return spec
        attr, filename = REDIRECTS[fullname]
        spec.loader = _RedirectLoader(spec.loader, attr, os.path.join(self._session_dir, filename))
        return spec


class _AliveWatch(object):
    """Notices that the rig has died: its alive file has not changed for ALIVE_STALE_S real seconds
    (monotonic, so a change of the PC's clock does not count), or is gone after having existed."""

    def __init__(self, path):
        self._path = path
        self._mtime = None  # last mtime seen
        self._changed = None  # time.monotonic() when it last changed

    def gone(self):
        """None while the rig looks alive (or never had an alive file), else why it looks dead."""
        try:
            mtime = os.stat(self._path).st_mtime
        except OSError:
            return "its alive file is gone" if self._mtime is not None else None
        now = time.monotonic()
        if mtime != self._mtime:
            self._mtime, self._changed = mtime, now
        elif now - self._changed > ALIVE_STALE_S:
            return "its alive file is %.0f s old" % (now - self._changed)
        return None


def _heartbeat_loop(session, slot, done, log, watch):
    last_interrupt = None
    rig_gone = False
    while not done.wait(HEARTBEAT_S):
        try:
            session.heartbeat(slot)
            if not rig_gone:
                why = watch.gone()
                if why:  # nobody else will stop this script now: stop it like the rig would
                    rig_gone = True
                    log.write("rig", "the rig has stopped (%s): stopping this script" % why, session.vnow())
                    session.request_stop(slot)
            if session.stop_requested(slot):
                now = session.rnow()
                if last_interrupt is None or now - last_interrupt >= INTERRUPT_S:
                    last_interrupt = now
                    _thread.interrupt_main()
        except Exception as exc:
            try:
                log.write("rig", "heartbeat stopped: %s: %s" % (type(exc).__name__, exc), session.vnow())
            except Exception:
                pass
            return


def _run_steps(steps):
    """Run every cleanup step, even when a late interrupt_main raises KeyboardInterrupt in one
    (each step gets up to 3 tries)."""
    for step in steps:
        for _ in range(3):
            try:
                step()
                break
            except KeyboardInterrupt:
                continue


def _set_streams(out, err):
    sys.stdout, sys.stderr = out, err


def _flush(*streams):
    for stream in streams:
        try:
            stream.flush()
        except Exception:
            pass


def main(argv):
    if len(argv) < 2:
        sys.stderr.write("usage: rigrun.py <script> [args...]\n")
        return 2
    session_dir = os.environ.get(ENV_SESSION)
    if not session_dir:
        sys.stderr.write("rigrun.py: %s is not set\n" % ENV_SESSION)
        return 2
    script = os.path.abspath(argv[1])
    session = rigcore.Session.open(session_dir)
    name = os.path.basename(script)
    slot = session.claim_slot(os.getpid(), name, script)
    log = rigcore.ProcLog(session.log_path(slot), name)
    ctx = rigcore.CONTEXT = rigcore.ProcessContext(session, slot, log)
    simtime.install(session, on_lost=lambda seconds: session.add_lost(slot, seconds),
                    on_call=ctx.report_frames)
    subprocess.Popen = _RigPopen
    # A Python child that is not rewritten (python3 -u x.py, python3.12 x.py, python -c ...) finds the
    # fake RPi.GPIO first, which fails at once outside rigrun: it never reaches a real GPIO library.
    os.environ["PYTHONPATH"] = os.pathsep.join([FAKES_DIR] + [
        p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p])
    sys.meta_path.insert(0, _RedirectFinder(session.session_dir))
    real_out, real_err = sys.stdout, sys.stderr
    sys.stdout = out = _LogStream(real_out, "out", log, session)
    sys.stderr = err = _LogStream(real_err, "err", log, session)
    done = threading.Event()
    watch = _AliveWatch(os.path.join(session.session_dir, ALIVE_FILE))
    watch.gone()  # notes the alive file now, so that losing it before the first heartbeat counts
    beat = threading.Thread(target=_heartbeat_loop, args=(session, slot, done, log, watch),
                            name="rig-heartbeat", daemon=True)
    beat.start()
    sys.argv = [script] + list(argv[2:])
    sys.path[:] = [os.path.dirname(script), FAKES_DIR] + [
        p for p in sys.path if os.path.normcase(os.path.abspath(p or ".")) != os.path.normcase(RIG_DIR)]
    code = 0
    try:
        runpy.run_path(script, run_name="__main__")
    except SystemExit as exc:
        if exc.code is None:
            code = 0
        elif isinstance(exc.code, int):
            code = exc.code
        else:
            sys.stderr.write("%s\n" % (exc.code,))
            code = 1
    except KeyboardInterrupt:
        if session.stop_requested(slot):
            code = 0
        else:
            traceback.print_exc()
            code = 130
    except BaseException:
        traceback.print_exc()
        code = 1
    finally:
        done.set()
        _run_steps([lambda: beat.join(2), out.close_log, err.close_log,
                    lambda: _set_streams(real_out, real_err), lambda: _flush(real_out, real_err),
                    lambda: session.finish_slot(slot, code), log.close, session.close])
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv))
