"""The PC test rig: start a session, run Pi scripts against it, serve the live page.

    python Simulator/pc_rig/rig.py                          # control panel + live page
    python Simulator/pc_rig/rig.py "Functioning scripts/clock9.py"
    python Simulator/pc_rig/rig.py --start 11:58 --speed 60 --hands 12:00
    python Simulator/pc_rig/rig.py --no-browser --port 8800
    python Simulator/pc_rig/rig.py auto                     # auto_clock: service + new panel
    python Simulator/pc_rig/rig.py clockd --date 2027-10-31 --start 0:50

Python 3.7+ standard library only.
"""
import argparse
import collections
import datetime
import hmac
import http.server
import json
import math
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser

import rigcore
import rigrun

RIG_DIR = rigcore.RIG_DIR
PROJECT_ROOT = rigcore.PROJECT_ROOT
WEB_DIR = os.path.join(RIG_DIR, "web")
RUN_DIR = os.path.join(RIG_DIR, "run")
DEFAULT_PORT = 8777
PORT_TRIES = 21  # the port asked for and the next 20
ALIVE_FILE = rigrun.ALIVE_FILE  # touched by the running rig: a second rig leaves its folder alone,
# and the scripts stop by themselves when the rig dies without stopping them (rigrun.ALIVE_STALE_S)
ALIVE_EVERY_S = 1.0  # real seconds between touches
SESSION_NAME = re.compile(r"^(\d{8})-(\d{6})(?:-(\d+))?$")  # what main() names a session folder
FRESH_S = 2.0  # a heartbeat younger than this (real seconds) means the process is running
MAX_BODY = 65536
MAX_SOURCE = 4 * 1024 * 1024
LOG_KEEP = 5000

SCRIPTS = {
    "panel": "Ludo Test Script/UserInterface.py",
    "clock9": "Functioning scripts/clock9.py",
    "skiphour": "Functioning scripts/skiphour.py",
    "clockd": "auto_clock/clockd.py",
    "autopanel": "auto_clock/panel.py",
}
AUTO = ("clockd", "autopanel")  # "rig.py auto": the automatic clock's service and its panel
PANELS = ("panel", "autopanel")  # need customtkinter

LIMIT_WINDOW_R = 0.5  # real seconds between speed decisions
LIMIT_HIGH = 0.02  # lost / simulated time above this: slow down
LIMIT_LOW = 0.002  # below this: speed up
LIMIT_DOWN, LIMIT_UP = 0.7, 1.25
MIN_SPEED = 1.0
MAX_SPEED = 100000.0
SLIP_STEPS = 20


# ---- Time parsing -------------------------------------------------------------------------

def parse_time(text):
    """"H:MM" or "H:MM:SS" -> (h, m, s); ValueError if it is not a time of day."""
    parts = str(text).strip().split(":")
    try:
        if len(parts) not in (2, 3) or not all(p.strip().isdigit() for p in parts):
            raise ValueError
        h, m = int(parts[0]), int(parts[1])
        s = int(parts[2]) if len(parts) == 3 else 0
        if not (0 <= h <= 23 and 0 <= m <= 59 and 0 <= s <= 59):
            raise ValueError
    except ValueError:
        raise ValueError("not a time of day (H:MM or H:MM:SS): %r" % (text,))
    return h, m, s


def start_epoch(text, today=None):
    """Epoch seconds of the local time of day in text on the date today (a date; default: today)."""
    h, m, s = parse_time(text)
    day = today or datetime.date.today()
    return time.mktime((day.year, day.month, day.day, h, m, s, 0, 0, -1))


def parse_date(text):
    """"YYYY-MM-DD" -> datetime.date; ValueError otherwise."""
    try:
        return datetime.datetime.strptime(str(text).strip(), "%Y-%m-%d").date()
    except ValueError:
        raise ValueError("--date must be a date YYYY-MM-DD: %r" % (text,))


def hands_to_minutes(text):
    """Hands reading ("9:37", 12-hour) -> minutes past 12:00."""
    h, m, s = parse_time(text)
    return (h % 12) * 60 + m + s / 60.0


# ---- auto_clock ----------------------------------------------------------------------------

def clock_dirs(session_dir):
    """(run folder, state folder) that auto_clock uses inside a session."""
    return os.path.join(session_dir, "clock", "run"), os.path.join(session_dir, "clock", "state")


def seed_clock_reference(session, state_dir):
    """Write auto_clock's saved mark reference (marks.json) from the simulated discs: for each
    disc, the mark at or just behind it. Then clockd starts without set-reference, as it would
    on a Pi that has been running before."""
    marks = {}
    for rig_name, name in (("min", "minute"), ("hr", "hour")):
        spec = session.hw.motors[rig_name]
        pos = session.motor(rig_name)["pos"]
        marks[name] = int(pos // (spec.steps_per_turn / spec.marks)) % spec.marks
    marks["saved"] = time.time()
    os.makedirs(state_dir, exist_ok=True)
    path = os.path.join(state_dir, "marks.json")
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(marks, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(path + ".tmp", path)
    return marks


# ---- Supervisor ---------------------------------------------------------------------------

def resolve_script(script):
    """A script path as given (absolute, or relative to the project folder, or the cwd)."""
    if os.path.isabs(script):
        return script
    for base in (PROJECT_ROOT, os.getcwd()):
        path = os.path.join(base, script)
        if os.path.exists(path):
            return os.path.abspath(path)
    return os.path.join(PROJECT_ROOT, script)


class Supervisor(object):
    """Starts and stops the scripts of one session."""

    FRESH_S = FRESH_S

    def __init__(self, session, quiet=False):
        self.session = session
        self.quiet = quiet  # True: the scripts' standard output goes nowhere (tests); else the terminal's
        self._procs = []  # Popen handles of the processes this rig started
        self._lock = threading.Lock()

    def resolve(self, script):
        return resolve_script(script)

    def launch(self, script, args=()):
        """Start a script through rigrun.py; returns its Popen."""
        path = self.resolve(script)
        env = dict(os.environ)
        env[rigrun.ENV_SESSION] = self.session.session_dir
        clock_run, clock_state = clock_dirs(self.session.session_dir)
        env["MJW_CLOCK_RUN_DIR"] = clock_run  # auto_clock: always inside this session
        env["MJW_CLOCK_STATE_DIR"] = clock_state
        env["MJW_CLOCK_LOCK"] = os.path.join(self.session.session_dir, "clock", "lock")
        env.setdefault("MJW_CLOCK_TIME_SYNC", "assume")  # export never/assume to choose
        kwargs = {}
        if os.name == "nt":  # Ctrl+C in the rig terminal must not reach the script directly
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        if self.quiet:
            kwargs["stdout"] = subprocess.DEVNULL
        proc = subprocess.Popen(  # stdout and stderr: the rig's terminal (rigrun copies them to the log)
            [sys.executable, rigrun.RIGRUN_PATH, path] + [str(a) for a in args],
            env=env, cwd=os.path.dirname(path) or None, stdin=subprocess.DEVNULL, **kwargs)
        with self._lock:
            self._procs.append(proc)
        return proc

    def _own(self, pid):
        with self._lock:
            for proc in self._procs:
                if proc.pid == pid:
                    return proc
        return None

    def _slot(self, slot):
        for info in self.session.slots():
            if info["slot"] == slot:
                return info
        return None

    def _fresh(self, info):
        return (info["state"] == rigcore.SLOT_RUNNING
                and self.session.rnow() - info["heartbeat_r"] < self.FRESH_S)

    def _gone(self, info):
        """True once the process behind a slot has ended."""
        proc = self._own(info["pid"])
        if proc is not None:
            return proc.poll() is not None
        current = self._slot(info["slot"])
        return current is None or current["state"] != rigcore.SLOT_RUNNING or current["pid"] != info["pid"]

    def _kill(self, info):
        """Last resort. Own children through their Popen handle; a bare PID (a child of the control
        panel) only while its heartbeat is fresh. Never send signal 0 with os.kill: on Windows that kills."""
        proc = self._own(info["pid"])
        if proc is not None:
            if proc.poll() is None:
                proc.kill()
                try:
                    proc.wait(5)
                except subprocess.TimeoutExpired:
                    pass
            return
        current = self._slot(info["slot"])  # the heartbeat now, not the one read before the grace
        if (current is not None and current["pid"] == info["pid"] and self._fresh(current)
                and info["pid"] > 0 and info["pid"] != os.getpid()):
            try:
                os.kill(info["pid"], signal.SIGTERM)
            except OSError:
                pass
            self.session.finish_slot(info["slot"], -int(signal.SIGTERM))

    def stop(self, slot, grace=3.0):
        """Ask a script to stop like Ctrl+C; kill it after grace seconds. False if no such script."""
        info = self._slot(slot)
        if info is None or info["state"] != rigcore.SLOT_RUNNING:
            return False
        self.session.request_stop(slot)
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline:
            if self._gone(info):
                self.tick()
                return True
            time.sleep(0.05)
        if not self._gone(info):
            self._kill(info)
        self.tick()
        return True

    def stop_all(self, grace=3.0):
        """Stop every running script and every process this rig started."""
        running = [i for i in self.session.slots() if i["state"] == rigcore.SLOT_RUNNING]
        for info in running:
            self.session.request_stop(info["slot"])
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline:
            if all(self._gone(i) for i in running) and not self._live_own():
                break
            time.sleep(0.05)
        for info in running:
            if not self._gone(info):
                self._kill(info)
        for proc in self._live_own():  # started, but never claimed a slot
            proc.kill()
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                pass
        self.tick()

    def _live_own(self):
        with self._lock:
            return [p for p in self._procs if p.poll() is None]

    def tick(self):
        """Mark the slot of every process this rig started that died without finishing it."""
        with self._lock:
            done, running = [], []
            for p in self._procs:  # one poll() each: a process ending in between is not dropped
                (running if p.poll() is None else done).append(p)
            self._procs = running
        if not done:
            return
        for info in self.session.slots():
            if info["state"] != rigcore.SLOT_RUNNING:
                continue
            for proc in done:
                if proc.pid == info["pid"]:
                    self.session.finish_slot(info["slot"], proc.returncode)


# ---- Speed limiter ------------------------------------------------------------------------

class SpeedLimiter(object):
    """Lowers the actual speed while the scripts lose time, raises it back towards `requested`."""

    def __init__(self, session, requested):
        self.session = session
        self._requested = float(requested)
        session.set_requested_speed(self._requested)
        self._since = None  # real time of the last decision
        self._lost = {}  # slot -> lost seconds at the last decision
        self._window_lost = 0.0

    @property
    def requested(self):
        return self._requested

    @requested.setter
    def requested(self, speed):
        self._requested = float(speed)
        self.session.set_requested_speed(self._requested)

    def _collect_lost(self):
        total = 0.0
        for info in self.session.slots():
            before = self._lost.get(info["slot"], 0.0)
            total += max(0.0, info["lost"] - before)  # a reused slot starts again at 0
            self._lost[info["slot"]] = info["lost"]
        return total

    def update(self, now_r):
        """Call about every 100 ms with the real time; decides once per LIMIT_WINDOW_R."""
        speed = self.session.clock()[2]
        self._window_lost += self._collect_lost()
        if self._since is None or speed <= 0:  # first call, or paused
            self._since = now_r
            self._window_lost = 0.0
            return
        elapsed = now_r - self._since
        if elapsed < LIMIT_WINDOW_R:
            return
        simulated = speed * elapsed
        lost, self._window_lost, self._since = self._window_lost, 0.0, now_r
        if lost > LIMIT_HIGH * simulated:
            new = max(min(MIN_SPEED, self._requested), speed * LIMIT_DOWN)
        elif lost < LIMIT_LOW * simulated and speed < self._requested:
            new = min(self._requested, speed * LIMIT_UP)
        else:
            return
        if new != speed:
            self.session.set_speed(new)


# ---- Server -------------------------------------------------------------------------------

class LogBuffer(object):
    """The last LOG_KEEP log entries of all processes."""

    def __init__(self, session_dir):
        self._tail = rigcore.LogTail(session_dir)
        self._entries = collections.deque(maxlen=LOG_KEEP)
        self._lock = threading.Lock()

    def after(self, last_id):
        with self._lock:
            self._entries.extend(self._tail.poll())
            return [e for e in self._entries if e["id"] > last_id]


def _real_age(session, then):
    return session.rnow() - then if then else None


def state_snapshot(session):
    """The /api/state document."""
    clock = session.clock()
    speed = clock[2]
    now_r = session.rnow()
    motors = {}
    for name, spec in session.hw.motors.items():
        m = session.motor(name)
        motors[name] = {
            "pos": m["pos"], "total": m["total"], "dir": m["dir"],
            "enabled": session.motor_enabled(name), "switch_low": session.switch_low(name),
            "steps_per_turn": spec.steps_per_turn, "marks": spec.marks, "mark_width": spec.mark_width,
            "last_step_age": now_r - m["last_step_r"] if m["total"] and m["last_step_r"] else None,
            "writer": session.pin_state(spec.step)[2]}
    procs = []
    for info in session.slots():
        age = now_r - info["heartbeat_r"]
        info = dict(info)
        info["heartbeat_age"] = age
        info["alive"] = info["state"] == rigcore.SLOT_RUNNING and age < FRESH_S
        info["cb_age"] = now_r - info["cb_r"] if info["cb_r"] else None
        procs.append(info)
    return {
        "v": session.vnow(), "speed": speed, "requested": session.requested_speed(),
        "paused": speed <= 0, "now_r": now_r, "motors": motors, "procs": procs,
        "labels": {str(pin): label for pin, label in session.hw.labels.items()}}


def _within(path, root):
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:  # different drives, or one relative
        return False


def _inside_project(path):
    """The real path of a .py file inside PROJECT_ROOT (symlinks followed), else None.

    Everything that can be decided from the text is decided before the disk is touched: a
    network path (\\\\host\\share or //host/share) would make Windows connect to that host."""
    slashed = path.replace("\\", "/")
    if slashed.startswith("//") or ".." in slashed.split("/") or not path.lower().endswith(".py"):
        return None
    if ":" in path:  # only an absolute path on the project's own drive (Windows)
        drive = os.path.splitdrive(PROJECT_ROOT)[0]
        if not (len(drive) == 2 and path.count(":") == 1 and path[1:2] == ":"
                and path[:2].lower() == drive.lower() and path[2:3] in ("/", "\\")):
            return None
    root = os.path.normcase(os.path.abspath(PROJECT_ROOT))
    if not _within(os.path.normcase(os.path.abspath(os.path.join(PROJECT_ROOT, path))), root):
        return None
    real = os.path.realpath(os.path.join(PROJECT_ROOT, path))
    if _within(os.path.normcase(real), os.path.normcase(os.path.realpath(PROJECT_ROOT))) \
            and real.lower().endswith(".py"):
        return real
    return None


class _Bad(Exception):
    """A request the rig refuses with 400."""


def _number(body, key, low=None, high=None):
    value = body.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise _Bad("%s must be a number" % key)
    if (low is not None and value <= low) or (high is not None and value > high):
        raise _Bad("%s out of range" % key)
    return float(value)


def _motor(rig, body):
    name = body.get("motor")
    if name not in rig.session.hw.motors:
        raise _Bad("motor must be one of: " + ", ".join(rigcore.MOTORS))
    return name


def _text(body, key):
    value = body.get(key)
    if not isinstance(value, str):
        raise _Bad("%s must be text" % key)
    return value


def _do_speed(rig, body):
    speed = _number(body, "speed", 0, MAX_SPEED)
    rig.limiter.requested = speed
    if rig.session.clock()[2] > 0:
        rig.session.set_speed(speed)


def _do_pause(rig, body):
    rig.session.set_speed(0)


def _do_resume(rig, body):
    rig.session.set_speed(rig.limiter.requested)


def _do_set_time(rig, body):
    day = datetime.datetime.fromtimestamp(rig.session.vnow()).date()
    try:
        rig.session.set_time(start_epoch(_text(body, "time"), today=day))
    except ValueError as exc:
        raise _Bad(str(exc))


def _do_set_hands(rig, body):
    try:
        minutes = hands_to_minutes(_text(body, "hands"))
    except ValueError as exc:
        raise _Bad(str(exc))
    for name, dial in (("min", 60.0), ("hr", 720.0)):
        turn = rig.session.hw.motors[name].steps_per_turn
        rig.session.set_motor_pos(name, math.ceil((minutes % dial) / dial * turn))


def _do_slip(rig, body):
    name = _motor(rig, body)
    spec = rig.session.hw.motors[name]
    new = rig.session.motor(name)["pos"] - SLIP_STEPS
    if rigcore._in_mark(spec, new):  # still inside a mark: back to just before its start
        period = spec.steps_per_turn / spec.marks
        new = math.ceil(math.floor(new / period) * period) - SLIP_STEPS
    rig.session.set_motor_pos(name, new)


def _do_run(rig, body):
    key = _text(body, "script")
    if key not in SCRIPTS:
        raise _Bad("script must be one of: " + ", ".join(sorted(SCRIPTS)))
    rig.supervisor.launch(SCRIPTS[key])


def _in_background(target, *args):
    threading.Thread(target=target, args=args, daemon=True).start()


def _do_stop(rig, body):
    slot = body.get("slot")
    if isinstance(slot, bool) or not isinstance(slot, int) or not 0 <= slot < rigcore.NUM_SLOTS:
        raise _Bad("slot must be a process slot number")
    _in_background(rig.supervisor.stop, slot)


def _do_stop_all(rig, body):
    _in_background(rig.supervisor.stop_all)


ACTIONS = {"speed": _do_speed, "pause": _do_pause, "resume": _do_resume, "set_time": _do_set_time,
           "set_hands": _do_set_hands, "slip": _do_slip, "run": _do_run, "stop": _do_stop,
           "stop_all": _do_stop_all}


class RigServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"  # on Windows it would let a second server share the port

    def __init__(self, address, handler, session, supervisor, limiter):
        self.session, self.supervisor, self.limiter = session, supervisor, limiter
        self.token = secrets.token_hex(16)
        self.log = LogBuffer(session.session_dir)
        http.server.ThreadingHTTPServer.__init__(self, address, handler)
        self.port = self.server_address[1]


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "MJWRig"

    def log_message(self, fmt, *args):  # keep the terminal readable
        pass

    # ---- plumbing

    def _send(self, status, body, content_type="text/plain; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status, obj):
        self._send(status, json.dumps(obj), "application/json; charset=utf-8")

    def _local_names(self):
        return ("127.0.0.1:%d" % self.server.port, "localhost:%d" % self.server.port)

    def _origin_ok(self):
        """DNS-rebinding and cross-site guard: Host (and Origin, when sent) must be this server."""
        if self.headers.get("Host", "").lower() not in self._local_names():
            return False
        origin = self.headers.get("Origin")
        return origin is None or origin.lower() in ["http://" + n for n in self._local_names()]

    # ---- GET

    def do_GET(self):
        if not self._origin_ok():
            return self._send(403, "forbidden host")
        url = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(url.query)
        try:
            if url.path == "/":
                return self._index()
            if url.path == "/api/state":
                return self._json(200, state_snapshot(self.server.session))
            if url.path == "/api/log":
                try:
                    after = int(query.get("after", ["0"])[0])
                except ValueError:
                    after = 0
                entries = self.server.log.after(after)
                return self._json(200, {"entries": entries, "last": entries[-1]["id"] if entries else after})
            if url.path == "/api/source":
                return self._source(query.get("path", [""])[0])
        except Exception as exc:  # a broken request must not kill the server thread
            return self._send(500, "server error: %s" % exc)
        self._send(404, "not found")

    def _index(self):
        try:
            with open(os.path.join(WEB_DIR, "live.html"), "r", encoding="utf-8") as f:
                page = f.read()
        except OSError:
            return self._send(404, "web/live.html does not exist yet (the live page has not been installed)")
        self._send(200, page.replace("{{TOKEN}}", self.server.token), "text/html; charset=utf-8")

    def _source(self, path):
        full = _inside_project(path) if path and "\0" not in path else None
        if full is None:
            return self._send(403, "only .py files inside the project folder are served")
        try:
            if os.path.getsize(full) > MAX_SOURCE:
                return self._send(403, "file too large")
            with open(full, "rb") as f:
                data = f.read()
        except OSError:
            return self._send(404, "no such file")
        self._send(200, data.decode("utf-8", "replace"))

    # ---- POST

    def do_POST(self):
        if not self._origin_ok():
            return self._send(403, "forbidden host")
        token = self.headers.get("X-Rig-Token", "")
        if not hmac.compare_digest(token.encode("utf-8"), self.server.token.encode("utf-8")):
            return self._send(403, "missing or wrong token")
        if urllib.parse.urlsplit(self.path).path != "/api/control":
            return self._send(404, "not found")
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_BODY:
                raise ValueError
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self._json(400, {"error": "body must be a JSON object"})
        action = ACTIONS.get(body.get("action"))
        if action is None:
            return self._json(400, {"error": "unknown action; one of: " + ", ".join(sorted(ACTIONS))})
        try:
            action(self.server, body)
        except _Bad as exc:
            return self._json(400, {"error": str(exc)})
        except Exception as exc:
            return self._json(500, {"error": str(exc)})
        self._json(200, {"ok": True})


def make_server(session, supervisor, limiter, port=DEFAULT_PORT):
    """Bind 127.0.0.1 on port, or the next free one of the following 20. Returns (server, port).
    The caller runs server.serve_forever() and closes it."""
    last = None
    for candidate in range(port, port + PORT_TRIES) if port else [0]:
        try:
            server = RigServer(("127.0.0.1", candidate), Handler, session, supervisor, limiter)
            return server, server.port
        except OSError as exc:
            last = exc
    raise last


# ---- Old sessions -------------------------------------------------------------------------

def _session_order(name):
    """(date, time, suffix) of a session folder name as numbers, else None (not a session folder)."""
    match = SESSION_NAME.match(name)
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3) or 1)


def clean_old_sessions(run_dir, keep, stale_s=10.0):
    """Delete session folders in run_dir named before `keep` (the new session). Best effort.
    Only folders named like a session (SESSION_NAME) are touched. A folder is kept when a script
    of it has a heartbeat under FRESH_S old, its rig touched ALIVE_FILE within the last 5 s, or
    it is younger than stale_s and unreadable."""
    newest = _session_order(keep)
    try:
        names = sorted(os.listdir(run_dir))
    except OSError:
        return
    if newest is None:
        return
    for name in names:
        path = os.path.join(run_dir, name)
        order = _session_order(name)
        if order is None or order >= newest or not os.path.isdir(path):
            continue
        try:
            if time.time() - os.path.getmtime(os.path.join(path, ALIVE_FILE)) < 5.0:
                continue
        except OSError:
            pass
        try:
            session = rigcore.Session.open(path)
        except Exception:
            try:
                if time.time() - os.path.getmtime(path) < stale_s:
                    continue
            except OSError:
                continue
        else:
            try:
                busy = any(i["state"] == rigcore.SLOT_RUNNING
                           and session.rnow() - i["heartbeat_r"] < FRESH_S for i in session.slots())
            finally:
                session.close()
            if busy:
                continue
        shutil.rmtree(path, ignore_errors=True)


# ---- Command line -------------------------------------------------------------------------

def install_help():
    if os.name == "nt":
        return "The control panel needs customtkinter. Install it with:\n    py -m pip install customtkinter\n"
    return ("The control panel needs customtkinter. Install it with:\n"
            "    sudo apt install python3-tk\n"
            "    python3 -m venv .venv && .venv/bin/pip install customtkinter\n"
            "and start the rig with .venv/bin/python.\n")


def _customtkinter_missing():
    try:
        import customtkinter  # noqa: F401
    except ImportError:
        return True
    return False


def _script_key(script):
    """The SCRIPTS key of a script argument, or None for any other script."""
    if script in SCRIPTS:
        return script
    full = os.path.normcase(os.path.abspath(resolve_script(script)))  # not relative to the cwd
    for key, rel in SCRIPTS.items():
        if full == os.path.normcase(os.path.abspath(os.path.join(PROJECT_ROOT, rel))):
            return key
    return None


def build_parser():
    p = argparse.ArgumentParser(
        prog="rig.py", description="Run the MJW clock scripts against a simulated clock.",
        epilog="Arguments after the script that rig.py does not know go to the script.")
    p.add_argument("script", nargs="?", help="script to run: a path, or panel / clock9 / skiphour, "
                   "or clockd / autopanel (auto_clock), or auto (clockd and autopanel together); "
                   "default: the control panel")
    p.add_argument("--start", help="simulated start time H:MM[:SS] (default: hardware.json)")
    p.add_argument("--speed", type=float, help="simulated seconds per real second (default: hardware.json)")
    p.add_argument("--hands", help="hands reading at the start, e.g. 12:00 (default: hardware.json)")
    p.add_argument("--date", help="simulated date YYYY-MM-DD (default: today)")
    p.add_argument("--no-clock-reference", action="store_true",
                   help="clockd: start without a saved mark reference (it then needs set-reference)")
    p.add_argument("--port", type=int, default=DEFAULT_PORT, help="live page port (default %(default)s)")
    p.add_argument("--no-browser", action="store_true", help="do not open the live page")
    p.add_argument("--hardware", default=rigcore.DEFAULT_HARDWARE_PATH, help="hardware.json to use")
    p.add_argument("--run-dir", default=RUN_DIR, help=argparse.SUPPRESS)
    return p


def _interrupt(signum, frame):
    raise KeyboardInterrupt()


def _touch(path):
    try:
        with open(path, "a"):
            os.utime(path, None)
    except OSError:
        pass


def main(argv=None):
    args, script_args = build_parser().parse_known_args(argv)
    script = args.script or SCRIPTS["panel"]
    names = list(AUTO) if script == "auto" else [script]
    keys = [_script_key(name) for name in names]
    if any(key in PANELS for key in keys) and _customtkinter_missing():
        sys.stdout.write(install_help())
        return 1
    scripts = [resolve_script(SCRIPTS.get(name, name)) for name in names]
    for path in scripts:
        if not os.path.isfile(path):
            sys.stderr.write("rig.py: no such script: %s\n" % path)
            return 2
    try:
        hw = rigcore.Hardware.load(args.hardware)
        start = args.start or hw.start
        hands = args.hands or hw.hands
        speed = args.speed if args.speed is not None else hw.speed
        if not math.isfinite(speed) or not 0 < speed <= MAX_SPEED:
            raise ValueError("--speed must be above 0 and at most %g" % MAX_SPEED)
        day = parse_date(args.date) if args.date else None
        start_v, hands_minutes = start_epoch(start, day), hands_to_minutes(hands)
    except (OSError, ValueError, KeyError) as exc:
        sys.stderr.write("rig.py: %s\n" % exc)
        return 2
    name = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    session_dir = os.path.join(args.run_dir, name)
    suffix = 1
    while os.path.exists(session_dir):  # two rigs in the same second
        suffix += 1
        session_dir = os.path.join(args.run_dir, "%s-%d" % (name, suffix))
    clean_old_sessions(args.run_dir, os.path.basename(session_dir))
    session = rigcore.Session.create(session_dir, hw, start_v, speed, hands_minutes)
    supervisor = Supervisor(session)
    limiter = SpeedLimiter(session, speed)
    try:
        server, port = make_server(session, supervisor, limiter, args.port)
    except OSError as exc:
        sys.stderr.write("rig.py: cannot open a port: %s\n" % exc)
        session.close()
        return 1
    serving = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1},
                               name="rig-http", daemon=True)
    serving.start()
    url = "http://127.0.0.1:%d/" % port
    sys.stdout.write("MJW clock test rig: %s  (session %s)\nCtrl+C stops everything.\n" % (url, session_dir))
    if "clockd" in keys:
        clock_run, clock_state = clock_dirs(session_dir)
        if not args.no_clock_reference:
            seed_clock_reference(session, clock_state)
        sys.stdout.write("clockctl: MJW_CLOCK_RUN_DIR=%s python3 auto_clock/clockctl.py status\n" % clock_run)
    sys.stdout.flush()
    for name in ("SIGTERM", "SIGHUP"):  # stop the rig the same way as Ctrl+C (SIGHUP: terminal closed)
        try:
            signal.signal(getattr(signal, name), _interrupt)
        except (ValueError, OSError, AttributeError):
            pass
    alive_path = os.path.join(session_dir, ALIVE_FILE)
    code = 0
    try:
        _touch(alive_path)  # before the first script starts: it watches this file
        last_alive = time.monotonic()
        if not args.no_browser:
            try:
                webbrowser.open(url)
            except Exception:
                pass
        for path in scripts:
            supervisor.launch(path, script_args if len(scripts) == 1 else ())
        while True:
            now = time.monotonic()
            if now - last_alive >= ALIVE_EVERY_S:
                last_alive = now
                _touch(alive_path)
            supervisor.tick()
            limiter.update(session.rnow())
            time.sleep(0.1)
    except KeyboardInterrupt:
        sys.stdout.write("\nStopping...\n")
    finally:
        try:
            supervisor.stop_all()
        except KeyboardInterrupt:  # a second Ctrl+C: kill without waiting
            supervisor.stop_all(grace=0.0)
        server.shutdown()
        serving.join(5)
        server.server_close()
        session.close()
    return code


if __name__ == "__main__":
    sys.exit(main())
