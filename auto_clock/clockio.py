"""File and system helpers shared by clockd.py, panel.py, clockctl.py and measure.py.

Folders, settings loading, the status and command files, the saved mark reference,
the single-copy lock, the time-sync check and the PC guard. See spec section 9.
"""
import errno
import json
import math
import os
import platform
import subprocess
import tempfile
import time

import clocklogic

HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS_PATH = os.path.join(HERE, "settings.json")
DEFAULT_RUN_DIR = "/run/mjw-clock"
DEFAULT_LOCK = "/run/lock/mjw-clock.lock"  # one lock for every copy, whatever its run folder

STATUS_FILE = "status.json"
COMMAND_FILE = "command.json"
MARKS_FILE = "marks.json"

COMMANDS = ("resync", "stop", "start", "set-reference")
STALE_S = 10  # a status older than this (seconds) means the service is not running

ENV_RUN_DIR = "MJW_CLOCK_RUN_DIR"
ENV_STATE_DIR = "MJW_CLOCK_STATE_DIR"
ENV_LOCK = "MJW_CLOCK_LOCK"
ENV_TIME_SYNC = "MJW_CLOCK_TIME_SYNC"
ENV_RIG = "MJW_RIG_DIR"

GUARD_MESSAGE = "this drives real motors; on a PC run it through Simulator/pc_rig/rig.py"

LEVELS = ("LOW", "HIGH")
HAND_PINS = ("step", "dir", "enable", "switch")


def run_dir():
    """Where status.json, command.json and the lock live (RAM under systemd)."""
    return os.environ.get(ENV_RUN_DIR) or DEFAULT_RUN_DIR


def state_dir():
    """Where the saved mark reference lives (on the SD card, git-ignored)."""
    return os.environ.get(ENV_STATE_DIR) or os.path.join(HERE, "state")


def lock_path():
    """The single-copy lock shared by clockd.py and measure.py. It does not follow
    MJW_CLOCK_RUN_DIR, so a foreground run and the service lock each other out."""
    return os.environ.get(ENV_LOCK) or DEFAULT_LOCK


# ----------------------------------------------------------------------------------------------
# JSON files

def write_json_atomic(path, data, durable=False):
    """Write a temporary file next to path, then rename it over path. durable: also fsync the
    file and its folder, so a power cut leaves either the old or the new file."""
    folder = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=folder, prefix="." + os.path.basename(path) + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
            fh.write("\n")
            if durable:
                fh.flush()
                os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    if durable and hasattr(os, "O_DIRECTORY"):
        dfd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)


def read_json(path):
    """The parsed file, or None when it is missing, unreadable or not valid JSON."""
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


# ----------------------------------------------------------------------------------------------
# Status and commands

def write_status(rdir, status):
    write_json_atomic(os.path.join(rdir, STATUS_FILE), status)


def read_status(rdir):
    status = read_json(os.path.join(rdir, STATUS_FILE))
    return status if isinstance(status, dict) else None


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def status_age(status, now):
    """Seconds since the status was written, or None without a usable status."""
    if not isinstance(status, dict) or not _is_number(status.get("updated")):
        return None
    return now - status["updated"]


def fresh_status(rdir, now):
    """(status, age) when the service wrote status.json in the last STALE_S seconds, judged by
    its "updated" field or by the file's modification time, whichever is fresher; otherwise
    (status or None, None). The file time lets a tool outside the PC rig (real time) talk to a
    service on the rig's simulated clock; on the Pi both clocks are the same."""
    status = read_status(rdir)
    if status is None:
        return None, None
    ages = []
    age = status_age(status, now)
    if age is not None and -STALE_S <= age <= STALE_S:
        ages.append(abs(age))
    try:
        file_age = time.time() - os.path.getmtime(os.path.join(rdir, STATUS_FILE))
    except OSError:
        file_age = None
    if file_age is not None and -STALE_S <= file_age <= STALE_S:
        ages.append(abs(file_age))
    return status, (min(ages) if ages else None)


def send_command(rdir, cmd, **fields):
    """Write command.json for the service. Never creates the folder: a missing folder means
    the service is not running."""
    if cmd not in COMMANDS:
        raise ValueError("unknown command: %r" % (cmd,))
    if not os.path.isdir(rdir):
        raise FileNotFoundError(errno.ENOENT, "clock run folder not found", rdir)
    data = {"cmd": cmd, "sent": time.time()}
    data.update(fields)
    path = os.path.join(rdir, COMMAND_FILE)
    write_json_atomic(path, data)
    return path


def _command_problem(data):
    if not isinstance(data, dict):
        return "command is not a JSON object"
    if data.get("cmd") not in COMMANDS:
        return "unknown command: %r" % (data.get("cmd"),)
    if data["cmd"] == "set-reference":
        if "hour" not in data and "minute" not in data:
            return "set-reference needs hour or minute"
        if "hour" in data and not (_is_int(data["hour"]) and 1 <= data["hour"] <= 12):
            return "set-reference hour must be a whole number 1-12"
        if "minute" in data and not (_is_int(data["minute"]) and 0 <= data["minute"] <= 59):
            return "set-reference minute must be a whole number 0-59"
    return None


def take_command(rdir):
    """(command, None) for a valid command, (None, reason) for a bad one, (None, None) for none.
    The file is always removed. It is renamed first, so a command written while this one is
    being read is kept for the next call."""
    path = os.path.join(rdir, COMMAND_FILE)
    taken = path + ".taken"
    try:
        os.replace(path, taken)
    except FileNotFoundError:
        return None, None
    except OSError as exc:
        return None, "cannot read the command file: %s" % exc
    try:
        with open(taken, encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        return None, "cannot read the command file: %s" % exc
    finally:
        try:
            os.remove(taken)
        except OSError:
            pass
    try:
        data = json.loads(text)
    except ValueError:
        return None, "broken command file"
    problem = _command_problem(data)
    if problem:
        return None, problem
    return data, None


# ----------------------------------------------------------------------------------------------
# Saved mark reference

def load_marks(sdir, settings):
    """{"minute": index or None, "hour": index or None}. Anything that is not a whole number
    inside the hand's mark range counts as no reference."""
    data = read_json(os.path.join(sdir, MARKS_FILE))
    marks = {"minute": None, "hour": None}
    if isinstance(data, dict):
        for name, hand in settings.hands.items():
            value = data.get(name)
            if _is_int(value) and 0 <= value < hand.marks_per_turn:
                marks[name] = value
    return marks


def forget_marks(sdir):
    """Delete the saved mark reference (another program has moved the hands). True if one
    was there."""
    try:
        os.remove(os.path.join(sdir, MARKS_FILE))
    except FileNotFoundError:
        return False
    return True


def save_marks(sdir, marks):
    os.makedirs(sdir, exist_ok=True)
    data = {"minute": marks.get("minute"), "hour": marks.get("hour"), "saved": time.time()}
    write_json_atomic(os.path.join(sdir, MARKS_FILE), data, durable=True)


# ----------------------------------------------------------------------------------------------
# Single-copy lock

class AlreadyRunning(Exception):
    pass


def acquire_lock(path=None):
    """An exclusive lock on path (default lock_path()); keep the returned file open while
    running. AlreadyRunning when another program holds it; OSError when it cannot be made."""
    path = path or lock_path()
    folder = os.path.dirname(os.path.abspath(path))
    if not os.path.isdir(folder):
        os.makedirs(folder, exist_ok=True)
    fh = open(path, "a+")
    try:
        try:
            import fcntl
        except ImportError:  # Windows
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        raise AlreadyRunning(path)
    return fh


# ----------------------------------------------------------------------------------------------
# Settings

def _bad(message):
    return ValueError("settings.json: " + message)


def _need(data, key, where):
    if not isinstance(data, dict) or key not in data:
        raise _bad("missing key %s" % (where + key))
    return data[key]


def _positive(data, key, where):
    value = _need(data, key, where)
    if not _is_number(value) or not math.isfinite(value) or value <= 0:
        raise _bad("%s must be a number above 0" % (where + key))
    return value


def _at_least(data, key, where, low, whole):
    value = _need(data, key, where)
    ok = _is_int(value) if whole else (_is_number(value) and math.isfinite(value))
    if not ok or value < low:
        raise _bad("%s must be a %s of at least %s" % (where + key, "whole number" if whole else "number", low))
    return value


def _level(data, key):
    value = _need(data, key, "")
    if value not in LEVELS:
        raise _bad('%s must be "LOW" or "HIGH"' % key)
    return value


def _hand(data, name):
    where = "hands.%s." % name
    hand = _need(data, name, "hands.")
    if not isinstance(hand, dict):
        raise _bad("hands.%s must be an object" % name)
    pins = {}
    for key in HAND_PINS:
        value = _need(hand, key, where)
        if not _is_int(value):
            raise _bad("%s must be a whole number (a BOARD pin)" % (where + key))
        pins[key] = value
    return clocklogic.HandSettings(
        name=name,
        steps_per_turn=_positive(hand, "steps_per_turn", where),
        marks_per_turn=_at_least(hand, "marks_per_turn", where, 1, whole=True),
        home_offset_steps=_at_least(hand, "home_offset_steps", where, 0, whole=False),
        wait_limit_minutes=_at_least(hand, "wait_limit_minutes", where, 0, whole=False),
        release_limit_steps=_at_least(hand, "release_limit_steps", where, 1, whole=True),
        **pins)


def load_settings(path=SETTINGS_PATH):
    """The validated settings; ValueError("settings.json: <reason>") when anything is wrong."""
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        raise _bad("cannot read %s: %s" % (path, exc))
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise _bad("not valid JSON: %s" % exc)
    if not isinstance(data, dict):
        raise _bad("must be a JSON object")
    time_zone = _need(data, "time_zone", "")
    if not isinstance(time_zone, str):
        raise _bad("time_zone must be a string")
    trust = _need(data, "trust_system_clock", "")
    if not isinstance(trust, bool):
        raise _bad("trust_system_clock must be true or false")
    hands = _need(data, "hands", "")
    return clocklogic.Settings(
        time_zone=time_zone,
        trust_system_clock=trust,
        enable_level=_level(data, "enable_level"),
        forward_level=_level(data, "forward_level"),
        fast_delay=_positive(data, "fast_delay", ""),
        catchup_seconds=_positive(data, "catchup_seconds", ""),
        gap_warn_steps=_at_least(data, "gap_warn_steps", "", 0, whole=False),
        home_margin_steps=_at_least(data, "home_margin_steps", "", 0, whole=True),
        retry_seconds=_positive(data, "retry_seconds", ""),
        sync_poll_seconds=_positive(data, "sync_poll_seconds", ""),
        hands={"minute": _hand(hands, "minute"), "hour": _hand(hands, "hour")})


# ----------------------------------------------------------------------------------------------
# Time sync and the PC guard

def time_synced(trust, env=os.environ, run=subprocess.run):
    """True once the system clock can be believed: NTP has synced (or a battery-backed clock
    module is trusted). MJW_CLOCK_TIME_SYNC=assume/never overrides everything (rig, tests)."""
    mode = env.get(ENV_TIME_SYNC, "")
    if mode == "assume":
        return True
    if mode == "never":
        return False
    if trust:
        return True
    try:
        result = run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"],
                     capture_output=True, text=True, timeout=10)
        if result.returncode == 0:
            return result.stdout.strip() == "yes"
        result = run(["timedatectl", "status"], capture_output=True, text=True, timeout=10)  # old systemd
        return any(line.strip().endswith("yes") for line in result.stdout.splitlines()
                   if "synchronized:" in line)
    except (OSError, subprocess.TimeoutExpired):
        return False


def gpio_guard(env=os.environ, machine=None):
    """None when it is safe to load RPi.GPIO (a Pi, or inside the PC rig); else the reason."""
    if ENV_RIG in env:
        return None
    machine = (platform.machine() if machine is None else machine).lower()
    if machine.startswith("arm") or machine.startswith("aarch64"):
        return None
    return GUARD_MESSAGE
