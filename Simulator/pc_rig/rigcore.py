"""Shared state of one PC test rig session.

The rig and every simulated script map the same file, <session>/state.bin: the
simulated clock, the GPIO pins, the two stepper motors with their discs and
switch marks, the switch edge counters and a process table. Every change goes
through one cross-process lock (a named mutex on Windows, fcntl.flock
elsewhere). Each process caches the clock mapping with its sequence counter and
reads it again, under the lock, only when the counter has moved. Real time
(rnow) comes from a clock that is system-wide by design: QueryPerformanceCounter
on Windows, time.monotonic() elsewhere.

Python 3.7+ standard library only.
"""
import collections
import json
import math
import mmap
import os
import struct
import sys
import threading
import time

if os.name == "nt":
    import ctypes
    from ctypes import wintypes
else:
    import fcntl

RIG_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(os.path.dirname(RIG_DIR))
DEFAULT_HARDWARE_PATH = os.path.join(RIG_DIR, "hardware.json")
STATE_FILE = "state.bin"  # in the session folder
HARDWARE_FILE = "hardware.json"  # the session's copy of the hardware config
LOCK_FILE = "lock"  # flock target in the session folder (not used on Windows)
LOG_PREFIX, LOG_SUFFIX = "log-", ".jsonl"  # per-process log: <session>/log-<slot>.jsonl

PIN_UNSET, PIN_IN, PIN_OUT = 0, 1, 2
MOTORS = ("min", "hr")
ROLES = ("step", "dir", "ena", "switch")
NUM_PINS = 40  # BOARD numbering, pins 1-40
NUM_SLOTS = 32
SLOT_FREE, SLOT_RUNNING, SLOT_EXITED = 0, 1, 2

CONTEXT = None  # the ProcessContext of a script started through rigrun.py

# ---- State file layout (little-endian; offsets in bytes) ----------------------------

MAGIC = b"MJWRIG01"

# Header
HDR_MAGIC = 0  # 8s   MAGIC, written last by Session.create
HDR_SEQ = 8  # Q    clock sequence counter: even, 2 or more; odd while the block is written
HDR_CLOCK = 16  # 5d   v0, r0, speed, jump_total, requested_speed (behind HDR_SEQ)
# bytes 56-63: reserved
HDR_FILE_SIZE = 64  # I    FILE_SIZE, checked by Session.open
HDR_SESSION_ID = 68  # 16s  random bytes, used to name the Windows mutex
SESSION_ID_LEN = 16
HEADER_SIZE = 128

# Pins: BOARD pin p at PINS_OFF + (p - 1) * PIN_SIZE
PINS_OFF = HEADER_SIZE
PIN_SIZE = 4  # <BBh: mode (PIN_*), level (0/1), writer slot (-1 = none)

# Motors, in MOTORS order
MOTORS_OFF = PINS_OFF + NUM_PINS * PIN_SIZE
MOTOR_SIZE = 64  # <qqdb: pos, total, last_step_r, dir (+1/-1, direction of the last step)

# Switch edges, one record per motor's switch pin, in MOTORS order
EDGES_OFF = MOTORS_OFF + len(MOTORS) * MOTOR_SIZE
EDGE_SIZE = 32  # <QQdd: falling, rising, last_falling_v, last_rising_v

# Process table: slot n at SLOTS_OFF + n * SLOT_SIZE; SLOT_* and FRAME_* are offsets in a slot
SLOTS_OFF = 1024
SLOT_SIZE = 2048
SLOT_STATE = 0  # B    SLOT_FREE / SLOT_RUNNING / SLOT_EXITED
SLOT_STOP = 1  # B    1 = stop requested
SLOT_PID = 4  # I
SLOT_EXIT = 8  # i    exit code
SLOT_STARTED_R = 16  # d    rnow() when the slot was claimed
SLOT_HEARTBEAT_R = 24  # d    rnow() of the last heartbeat
SLOT_LOST = 32  # d    lost simulated seconds
SLOT_CB_R = 40  # d    rnow() when the callback-thread frames were last set
SLOT_NAME = 48  # 64s  utf-8, NUL-padded
SLOT_NAME_LEN = 64
SLOT_PATH = 112  # 256s utf-8, NUL-padded
SLOT_PATH_LEN = 256
SLOT_FRAMES = 368  # frame record k (FRAME_KINDS of them) at SLOT_FRAMES + k * FRAME_RECORD_SIZE
FRAME_KINDS = 2  # record 0 = main thread, 1 = callback thread
FRAMES_PER_RECORD = 3
FRAME_SIZE = 244  # frame i of a record at (record start) + i * FRAME_SIZE
FRAME_FILE = 0  # 200s utf-8, NUL-padded
FRAME_FILE_LEN = 200
FRAME_LINE = 200  # I
FRAME_FUNC = 204  # 40s  utf-8, NUL-padded
FRAME_FUNC_LEN = 40
FRAME_RECORD_SIZE = FRAMES_PER_RECORD * FRAME_SIZE

FILE_SIZE = SLOTS_OFF + NUM_SLOTS * SLOT_SIZE

assert EDGES_OFF + len(MOTORS) * EDGE_SIZE <= SLOTS_OFF
assert SLOT_FRAMES + FRAME_KINDS * FRAME_RECORD_SIZE <= SLOT_SIZE

_SEQ = struct.Struct("<Q")
_CLOCK = struct.Struct("<5d")
_U32 = struct.Struct("<I")
_POS = struct.Struct("<q")
_PIN = struct.Struct("<BBh")
_MOTOR = struct.Struct("<qqdb")
_EDGE = struct.Struct("<QQdd")
_SLOT_D = struct.Struct("<d")
_SLOT_FRAME_LINE = struct.Struct("<I")
_MOTOR_INDEX = {name: i for i, name in enumerate(MOTORS)}

# struct.pack_into zero-fills a record before writing its fields, so a reader
# that does not hold the lock could see zeros. Everything except the sequence
# counter is therefore read under the lock; the counter, the one lock-free read,
# is written with _store_seq instead.


def _store_seq(mm, value):
    """Write the sequence counter over the old bytes, never zeroing them first."""
    mm[HDR_SEQ:HDR_SEQ + _SEQ.size] = _SEQ.pack(value)


def _pin_offset(pin):
    if not isinstance(pin, int) or not 1 <= pin <= NUM_PINS:
        raise ValueError("invalid BOARD pin %r (1-%d)" % (pin, NUM_PINS))
    return PINS_OFF + (pin - 1) * PIN_SIZE


def _motor_offset(name):
    return MOTORS_OFF + _MOTOR_INDEX[name] * MOTOR_SIZE


def _edge_offset(name):
    return EDGES_OFF + _MOTOR_INDEX[name] * EDGE_SIZE


def _check_slot(slot):
    """A process slot, or -1 for none (the rig itself)."""
    if not -1 <= slot < NUM_SLOTS:
        raise ValueError("invalid process slot %r" % (slot,))


def _in_mark(spec, pos):
    """True while a disc at pos is on one of its marks (its switch reads LOW)."""
    return pos % (spec.steps_per_turn / spec.marks) < spec.mark_width


# ---- Hardware --------------------------------------------------------------------------

MotorSpec = collections.namedtuple(
    "MotorSpec",
    "name step dir ena switch steps_per_turn marks mark_width forward_level enable_level")

_PIN_SUFFIX = {"min": "Min", "hr": "Hr"}  # hardware.json pin names: stepMin, enaHr, ...
_LEVELS = {"LOW": 0, "HIGH": 1}
_LEVEL_NAMES = {0: "LOW", 1: "HIGH"}
_FLOATING_ENABLE = ("disabled", "enabled")  # a driver whose ENA pin is not an output


def _level(data, key):
    value = data[key]
    if not isinstance(value, str) or value.upper() not in _LEVELS:
        raise ValueError('hardware %s must be "LOW" or "HIGH", not %r' % (key, value))
    return _LEVELS[value.upper()]


class Hardware(object):
    """Pins and disc numbers, as in hardware.json (pass its parsed content)."""

    def __init__(self, data):
        pins = data["pins"]
        names = [role + _PIN_SUFFIX[name] for name in MOTORS for role in ROLES]
        if sorted(pins) != sorted(names):
            raise ValueError("hardware pins must be exactly: " + ", ".join(names))
        if any(not isinstance(p, int) or not 1 <= p <= NUM_PINS for p in pins.values()):
            raise ValueError("hardware pins must be BOARD numbers 1-%d" % NUM_PINS)
        if len(set(pins.values())) != len(pins):
            raise ValueError("hardware pins must all be different")
        if sorted(data["motors"]) != sorted(MOTORS):
            raise ValueError("hardware motors must be exactly: " + ", ".join(MOTORS))
        self.enable_level = _level(data, "enable_level")
        self.forward_level = _level(data, "forward_level")
        self.floating_enable = data["floating_enable"]
        if self.floating_enable not in _FLOATING_ENABLE:
            raise ValueError("hardware floating_enable must be one of: " + ", ".join(_FLOATING_ENABLE))
        self.motors = {}
        self._roles = {}
        for name in MOTORS:
            disc = data["motors"][name]
            spec = MotorSpec(
                name=name, steps_per_turn=disc["steps_per_turn"], marks=int(disc["marks"]),
                mark_width=disc["mark_width"], forward_level=self.forward_level,
                enable_level=self.enable_level,
                **{role: pins[role + _PIN_SUFFIX[name]] for role in ROLES})
            if not spec.steps_per_turn > 0 or spec.marks < 1:
                raise ValueError("motor %s needs steps_per_turn > 0 and marks >= 1" % name)
            self.motors[name] = spec
            for role in ROLES:
                self._roles[getattr(spec, role)] = (name, role)
        self.labels = {pin: label for label, pin in pins.items()}
        self.start = data["start"]
        self.speed = float(data["speed"])
        self.hands = data["hands"]

    @classmethod
    def load(cls, path):
        with open(path, "r", encoding="utf-8") as f:
            return cls(json.load(f))

    @classmethod
    def default(cls):
        """The rig's hardware.json."""
        return cls.load(DEFAULT_HARDWARE_PATH)

    def role(self, pin):
        """(motor, "step" | "dir" | "ena" | "switch") for a BOARD pin, or None."""
        return self._roles.get(pin)

    def to_dict(self):
        """The hardware.json content."""
        return {
            "pins": {label: pin for pin, label in self.labels.items()},
            "motors": {name: {"steps_per_turn": m.steps_per_turn, "marks": m.marks,
                              "mark_width": m.mark_width}
                       for name, m in self.motors.items()},
            "enable_level": _LEVEL_NAMES[self.enable_level],
            "forward_level": _LEVEL_NAMES[self.forward_level],
            "floating_enable": self.floating_enable,
            "start": self.start,
            "speed": self.speed,
            "hands": self.hands,
        }


# ---- Cross-process lock ----------------------------------------------------------------

_PROCESS_LOCK = threading.RLock()  # the threads of this process take turns at the OS lock


class _SessionLock(object):
    """Cross-process lock of one session, re-entrant: only the outermost `with`
    takes and releases the OS lock (subclasses: _acquire, _release, close)."""

    def __init__(self):
        self._depth = 0

    def __enter__(self):
        _PROCESS_LOCK.acquire()
        self._depth += 1
        if self._depth == 1:
            try:
                self._acquire()
            except BaseException:
                self._depth -= 1
                _PROCESS_LOCK.release()
                raise
        return self

    def __exit__(self, *exc_info):
        self._depth -= 1
        try:
            if self._depth == 0:
                self._release()
        finally:
            _PROCESS_LOCK.release()


if os.name == "nt":
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    _kernel32.CreateMutexW.restype = wintypes.HANDLE
    _kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    _kernel32.WaitForSingleObject.restype = wintypes.DWORD
    _kernel32.ReleaseMutex.argtypes = (wintypes.HANDLE,)
    _kernel32.ReleaseMutex.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.QueryPerformanceCounter.argtypes = (ctypes.POINTER(ctypes.c_int64),)
    _kernel32.QueryPerformanceCounter.restype = wintypes.BOOL
    _kernel32.QueryPerformanceFrequency.argtypes = (ctypes.POINTER(ctypes.c_int64),)
    _kernel32.QueryPerformanceFrequency.restype = wintypes.BOOL
    _INFINITE = 0xFFFFFFFF
    _WAIT_OBJECT_0 = 0x00000000
    _WAIT_ABANDONED = 0x00000080

    _qpc_frequency = ctypes.c_int64()
    _kernel32.QueryPerformanceFrequency(ctypes.byref(_qpc_frequency))
    _QPC_FREQUENCY = float(_qpc_frequency.value)

    def _system_clock():
        """Seconds on QueryPerformanceCounter, one counter for the whole system."""
        ticks = ctypes.c_int64()
        _kernel32.QueryPerformanceCounter(ctypes.byref(ticks))
        return ticks.value / _QPC_FREQUENCY
else:
    _system_clock = time.monotonic  # CLOCK_MONOTONIC: one clock for the whole system


class _MutexLock(_SessionLock):
    """Windows: a named mutex."""

    def __init__(self, name):
        _SessionLock.__init__(self)
        self._handle = _kernel32.CreateMutexW(None, False, name)
        if not self._handle:
            raise ctypes.WinError(ctypes.get_last_error())

    def _acquire(self):
        result = _kernel32.WaitForSingleObject(self._handle, _INFINITE)
        # WAIT_ABANDONED: the owner died holding it, and it is ours now.
        if result not in (_WAIT_OBJECT_0, _WAIT_ABANDONED):
            raise ctypes.WinError(ctypes.get_last_error())

    def _release(self):
        if not _kernel32.ReleaseMutex(self._handle):
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self):
        if self._handle:
            _kernel32.CloseHandle(self._handle)
            self._handle = None


class _FlockLock(_SessionLock):
    """Linux and others: fcntl.flock on a lock file."""

    def __init__(self, path):
        _SessionLock.__init__(self)
        self._fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)

    def _acquire(self):
        fcntl.flock(self._fd, fcntl.LOCK_EX)

    def _release(self):
        fcntl.flock(self._fd, fcntl.LOCK_UN)

    def close(self):
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None


def _make_lock(session_dir, session_id):
    if os.name == "nt":
        return _MutexLock("Local\\MJWRig-" + session_id.hex())
    return _FlockLock(os.path.join(session_dir, LOCK_FILE))


def _finite(value):
    """float(value); ValueError for NaN and infinity."""
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("not a finite number: %r" % (value,))
    return value


# ---- Session ---------------------------------------------------------------------------

class Session(object):
    """One process's handle on a session folder. Make one with Session.create or Session.open."""

    def __init__(self, session_dir, hw, mm, lock):
        self.session_dir = session_dir
        self.hw = hw
        self._mm = mm
        self._lock = lock
        self._clock_cache = (-1, None)  # (sequence counter, clock block) last read under the lock

    @classmethod
    def create(cls, session_dir, hw, start_v, speed, hands_minutes):
        """New session: simulated clock at start_v (epoch seconds) running at speed, hands
        at hands_minutes past 12:00, pins unset, process table empty."""
        start_v, speed, hands_minutes = _finite(start_v), _finite(speed), _finite(hands_minutes)
        session_dir = os.path.abspath(session_dir)
        os.makedirs(session_dir, exist_ok=True)
        with open(os.path.join(session_dir, HARDWARE_FILE), "w", encoding="utf-8") as f:
            json.dump(hw.to_dict(), f, indent=2)
            f.write("\n")
        with open(os.path.join(session_dir, STATE_FILE), "w+b") as f:
            f.truncate(FILE_SIZE)
            mm = mmap.mmap(f.fileno(), FILE_SIZE)
        session_id = os.urandom(SESSION_ID_LEN)
        try:
            lock = _make_lock(session_dir, session_id)
        except BaseException:
            mm.close()
            raise
        session = cls(session_dir, hw, mm, lock)
        session._init_state(session_id, start_v, speed, hands_minutes)
        return session

    def _init_state(self, session_id, start_v, speed, hands_minutes):
        mm = self._mm
        _store_seq(mm, 2)  # never 0, so no cached counter can match a zeroed one
        _CLOCK.pack_into(mm, HDR_CLOCK, start_v, self.rnow(), speed, 0.0, speed)
        _U32.pack_into(mm, HDR_FILE_SIZE, FILE_SIZE)
        mm[HDR_SESSION_ID:HDR_SESSION_ID + SESSION_ID_LEN] = session_id
        for pin in range(1, NUM_PINS + 1):
            _PIN.pack_into(mm, _pin_offset(pin), PIN_UNSET, 0, -1)
        for name, dial_minutes in (("min", 60.0), ("hr", 720.0)):
            turn = self.hw.motors[name].steps_per_turn
            # Rounded up, so a hand set exactly on a mark lands on it (marks start at k * turn / marks).
            pos = int(math.ceil((hands_minutes % dial_minutes) / dial_minutes * turn))
            _MOTOR.pack_into(mm, _motor_offset(name), pos, 0, 0.0, 1)
        mm[HDR_MAGIC:HDR_MAGIC + len(MAGIC)] = MAGIC

    @classmethod
    def open(cls, session_dir):
        """Attach to an existing session (its hardware comes from the session folder)."""
        session_dir = os.path.abspath(session_dir)
        hw = Hardware.load(os.path.join(session_dir, HARDWARE_FILE))
        with open(os.path.join(session_dir, STATE_FILE), "r+b") as f:
            mm = mmap.mmap(f.fileno(), 0)
        try:
            if (len(mm) != FILE_SIZE or mm[HDR_MAGIC:HDR_MAGIC + len(MAGIC)] != MAGIC
                    or _U32.unpack_from(mm, HDR_FILE_SIZE)[0] != FILE_SIZE):
                raise ValueError("not a session of this rig version: " + session_dir)
            lock = _make_lock(session_dir, mm[HDR_SESSION_ID:HDR_SESSION_ID + SESSION_ID_LEN])
        except BaseException:
            mm.close()
            raise
        return cls(session_dir, hw, mm, lock)

    def close(self):
        """Unmap the state file and drop the lock. Safe to call twice."""
        if self._mm is not None:
            self._mm.close()
            self._mm = None
            self._lock.close()

    # ---- Time ----------------------------------------------------------------------

    def rnow(self):
        """Real seconds on a system-wide clock, the same in every process of the session."""
        return _system_clock()

    def clock(self):
        """(v0, r0, speed): simulated time is v0 + speed * (rnow() - r0)."""
        return self._read_clock()[:3]

    def vnow(self):
        """Simulated time now, in epoch seconds."""
        v0, r0, speed = self._read_clock()[:3]
        return v0 + speed * (self.rnow() - r0)

    def set_speed(self, speed):
        """Change the actual speed without moving the simulated time (0 pauses)."""
        speed = _finite(speed)
        if speed < 0:
            raise ValueError("speed must be 0 or more")
        with self._lock:
            v0, r0, old, jump, requested = self._read_clock()
            r = self.rnow()
            self._write_clock(v0 + old * (r - r0), r, speed, jump, requested)

    def set_time(self, v):
        """Jump the simulated time to v; jump_total() grows by the size of the jump."""
        v = _finite(v)
        with self._lock:
            v0, r0, speed, jump, requested = self._read_clock()
            r = self.rnow()
            now = v0 + speed * (r - r0)
            self._write_clock(v, r, speed, jump + (v - now), requested)

    def jump_total(self):
        """Sum of all set_time() jumps in simulated seconds (jumps back count negative)."""
        return self._read_clock()[3]

    def requested_speed(self):
        """The speed asked for; the actual speed (clock()) can be lower."""
        return self._read_clock()[4]

    def set_requested_speed(self, speed):
        speed = _finite(speed)
        with self._lock:
            v0, r0, actual, jump, _ = self._read_clock()
            self._write_clock(v0, r0, actual, jump, speed)

    def _read_clock(self):
        """(v0, r0, speed, jump_total, requested_speed).

        The cached block stays valid while the sequence counter still has the
        (even) value it was read at. When the counter has moved, or is odd because
        a write is in progress, the block is read again holding the lock; taking
        the lock is also the memory barrier on weakly ordered CPUs such as ARM."""
        seq, block = self._clock_cache
        if _SEQ.unpack_from(self._mm, HDR_SEQ)[0] != seq:
            with self._lock:
                seq = _SEQ.unpack_from(self._mm, HDR_SEQ)[0]
                if seq & 1:  # odd while we hold the lock: a writer died mid-update
                    seq += 1
                    _store_seq(self._mm, seq)
                block = _CLOCK.unpack_from(self._mm, HDR_CLOCK)
                self._clock_cache = (seq, block)
        return block

    def _write_clock(self, v0, r0, speed, jump, requested):
        """Caller holds the lock. The counter stays odd while the block is written."""
        mm = self._mm
        seq = _SEQ.unpack_from(mm, HDR_SEQ)[0]
        seq += seq & 1  # left odd by a writer that died
        _store_seq(mm, seq + 1)
        try:
            _CLOCK.pack_into(mm, HDR_CLOCK, v0, r0, speed, jump, requested)
        finally:
            _store_seq(mm, seq + 2)

    # ---- Pins ----------------------------------------------------------------------

    def pin_state(self, pin):
        """(mode, level, writer_slot) of a BOARD pin, read under the lock; writer_slot -1 = none."""
        offset = _pin_offset(pin)
        with self._lock:
            return _PIN.unpack_from(self._mm, offset)

    def set_pin_mode(self, pin, mode, slot):
        """Set a pin's hardware mode for process slot (-1 = no slot); the level is kept."""
        if mode not in (PIN_UNSET, PIN_IN, PIN_OUT):
            raise ValueError("invalid pin mode %r" % (mode,))
        offset = _pin_offset(pin)
        _check_slot(slot)
        with self._lock:
            _PIN.pack_into(self._mm, offset, mode, self._mm[offset + 1], slot)

    def write_pin(self, pin, level, slot):
        """Drive an output pin HIGH (1) or LOW (0) for process slot (-1 = no slot).

        Returns False, changing nothing, if the pin is not an output (for example
        another script's cleanup() reset it). A pin has one level, as on the Pi: a
        STEP pin moves its disc one step when that level goes LOW -> HIGH while the
        driver is enabled, so overlapping pulses from two scripts merge."""
        level = 1 if level else 0
        offset = _pin_offset(pin)
        _check_slot(slot)
        role = self.hw.role(pin)
        with self._lock:
            mode, old, _ = _PIN.unpack_from(self._mm, offset)
            if mode != PIN_OUT:
                return False
            _PIN.pack_into(self._mm, offset, PIN_OUT, level, slot)
            if role is not None and role[1] == "step" and old == 0 and level == 1:
                self._step(self.hw.motors[role[0]])
            return True

    def read_switch(self, pin):
        """0 (LOW) while the pin's disc is on a mark, 1 (HIGH) off it; None if pin is no switch."""
        name = self._switch_motor(pin)
        if name is None:
            return None
        return 0 if self.switch_low(name) else 1

    def _switch_motor(self, pin):
        _pin_offset(pin)  # rejects invalid pins
        role = self.hw.role(pin)
        return role[0] if role is not None and role[1] == "switch" else None

    def _step(self, spec):
        """A rising edge on the motor's STEP pin. Caller holds the lock."""
        if not self._driver_enabled(spec):
            return
        moff = _motor_offset(spec.name)
        pos, total, _, last_dir = _MOTOR.unpack_from(self._mm, moff)
        d = self._direction(spec, last_dir)
        was_low = _in_mark(spec, pos)
        pos += d
        _MOTOR.pack_into(self._mm, moff, pos, total + 1, self.rnow(), d)
        if _in_mark(spec, pos) != was_low:
            self._count_edge(spec.name, falling=not was_low)

    def _driver_enabled(self, spec):
        mode, level, _ = _PIN.unpack_from(self._mm, _pin_offset(spec.ena))
        if mode == PIN_OUT:
            return level == spec.enable_level
        return self.hw.floating_enable == "enabled"

    def _direction(self, spec, last):
        """+1 or -1 from the DIR pin, or the last direction while DIR is not an output."""
        mode, level, _ = _PIN.unpack_from(self._mm, _pin_offset(spec.dir))
        if mode == PIN_OUT:
            return 1 if level == spec.forward_level else -1
        return last

    def _count_edge(self, name, falling):
        """Caller holds the lock."""
        mm = self._mm
        eoff = _edge_offset(name)
        fall, rise, fall_v, rise_v = _EDGE.unpack_from(mm, eoff)
        if falling:
            fall, fall_v = fall + 1, self.vnow()
        else:
            rise, rise_v = rise + 1, self.vnow()
        _EDGE.pack_into(mm, eoff, fall, rise, fall_v, rise_v)

    # ---- Motors --------------------------------------------------------------------

    def motor(self, name):
        """{"pos", "total", "last_step_r", "dir"} of motor "min" or "hr", read under the lock."""
        offset = _motor_offset(name)
        with self._lock:
            pos, total, last_r, d = _MOTOR.unpack_from(self._mm, offset)
        return {"pos": pos, "total": total, "last_step_r": last_r, "dir": d}

    def motor_enabled(self, name):
        """True while the motor's driver is enabled (the rule that decides whether a step moves
        the disc), read under the lock."""
        with self._lock:
            return self._driver_enabled(self.hw.motors[name])

    def switch_low(self, name):
        """True while the disc is on a mark (its position read under the lock)."""
        spec = self.hw.motors[name]
        offset = _motor_offset(name)
        with self._lock:
            pos = _POS.unpack_from(self._mm, offset)[0]
        return _in_mark(spec, pos)

    def set_motor_pos(self, name, pos):
        """Put a disc at pos steps (set the hands, slip a disc). Counts no edges."""
        pos = int(round(_finite(pos)))
        offset = _motor_offset(name)
        with self._lock:
            _POS.pack_into(self._mm, offset, pos)

    def edges(self, pin):
        """(falling, rising, last_falling_v, last_rising_v) of a switch pin, read under the
        lock; zeros for other pins."""
        name = self._switch_motor(pin)
        if name is None:
            return (0, 0, 0.0, 0.0)
        offset = _edge_offset(name)
        with self._lock:
            return _EDGE.unpack_from(self._mm, offset)

    # ---- Process table -------------------------------------------------------------

    def claim_slot(self, pid, name, path):
        """Take a free process slot (else the first exited one) for a script; returns its number."""
        with self._lock:
            chosen = None
            for wanted in (SLOT_FREE, SLOT_EXITED):
                for n in range(NUM_SLOTS):
                    if self._mm[_slot_offset(n) + SLOT_STATE] == wanted:
                        chosen = n
                        break
                if chosen is not None:
                    break
            if chosen is None:
                raise RuntimeError("all %d process slots are in use" % NUM_SLOTS)
            off = _slot_offset(chosen)
            mm = self._mm
            mm[off:off + SLOT_SIZE] = bytes(SLOT_SIZE)
            _U32.pack_into(mm, off + SLOT_PID, pid)
            _SLOT_D.pack_into(mm, off + SLOT_STARTED_R, self.rnow())
            _SLOT_D.pack_into(mm, off + SLOT_HEARTBEAT_R, self.rnow())
            _put_text(mm, off + SLOT_NAME, SLOT_NAME_LEN, name)
            _put_text(mm, off + SLOT_PATH, SLOT_PATH_LEN, path)
            mm[off + SLOT_STATE] = SLOT_RUNNING
            return chosen

    def heartbeat(self, slot):
        off = _slot_offset(slot)
        with self._lock:
            _SLOT_D.pack_into(self._mm, off + SLOT_HEARTBEAT_R, self.rnow())

    def finish_slot(self, slot, exit_code):
        off = _slot_offset(slot)
        with self._lock:
            struct.pack_into("<i", self._mm, off + SLOT_EXIT, int(exit_code))
            self._mm[off + SLOT_STATE] = SLOT_EXITED

    def request_stop(self, slot):
        off = _slot_offset(slot)
        with self._lock:
            self._mm[off + SLOT_STOP] = 1

    def stop_requested(self, slot):
        off = _slot_offset(slot)
        with self._lock:
            return self._mm[off + SLOT_STOP] == 1

    def add_lost(self, slot, seconds_v):
        """Add simulated seconds a script lost by running late."""
        off = _slot_offset(slot)
        with self._lock:
            total = _SLOT_D.unpack_from(self._mm, off + SLOT_LOST)[0]
            _SLOT_D.pack_into(self._mm, off + SLOT_LOST, total + seconds_v)

    def set_frames(self, slot, kind, frames):
        """Record where a thread is: kind 0 main, 1 callback; frames = up to 3 (file, line, func)."""
        if kind not in range(FRAME_KINDS):
            raise ValueError("invalid frame kind %r" % (kind,))
        off = _slot_offset(slot)
        start = off + SLOT_FRAMES + kind * FRAME_RECORD_SIZE
        mm = self._mm
        with self._lock:
            mm[start:start + FRAME_RECORD_SIZE] = bytes(FRAME_RECORD_SIZE)
            for i, (file, line, func) in enumerate(list(frames)[:FRAMES_PER_RECORD]):
                at = start + i * FRAME_SIZE
                _put_text(mm, at + FRAME_FILE, FRAME_FILE_LEN, file)
                _SLOT_FRAME_LINE.pack_into(mm, at + FRAME_LINE, line)
                _put_text(mm, at + FRAME_FUNC, FRAME_FUNC_LEN, func)
            if kind == 1:
                _SLOT_D.pack_into(mm, off + SLOT_CB_R, self.rnow())

    def slots(self):
        """One dict per used process slot: slot, state, pid, name, path, exit, started_r,
        heartbeat_r, lost, main, cb (lists of (file, line, func)), cb_r."""
        result = []
        mm = self._mm
        with self._lock:
            for n in range(NUM_SLOTS):
                off = _slot_offset(n)
                state = mm[off + SLOT_STATE]
                if state == SLOT_FREE:
                    continue
                frames = []
                for kind in range(FRAME_KINDS):
                    start = off + SLOT_FRAMES + kind * FRAME_RECORD_SIZE
                    record = []
                    for i in range(FRAMES_PER_RECORD):
                        at = start + i * FRAME_SIZE
                        file = _get_text(mm, at + FRAME_FILE, FRAME_FILE_LEN)
                        if not file:
                            break
                        record.append((file, _SLOT_FRAME_LINE.unpack_from(mm, at + FRAME_LINE)[0],
                                       _get_text(mm, at + FRAME_FUNC, FRAME_FUNC_LEN)))
                    frames.append(record)
                result.append({
                    "slot": n, "state": state, "pid": _U32.unpack_from(mm, off + SLOT_PID)[0],
                    "name": _get_text(mm, off + SLOT_NAME, SLOT_NAME_LEN),
                    "path": _get_text(mm, off + SLOT_PATH, SLOT_PATH_LEN),
                    "exit": struct.unpack_from("<i", mm, off + SLOT_EXIT)[0],
                    "started_r": _SLOT_D.unpack_from(mm, off + SLOT_STARTED_R)[0],
                    "heartbeat_r": _SLOT_D.unpack_from(mm, off + SLOT_HEARTBEAT_R)[0],
                    "lost": _SLOT_D.unpack_from(mm, off + SLOT_LOST)[0],
                    "main": frames[0], "cb": frames[1],
                    "cb_r": _SLOT_D.unpack_from(mm, off + SLOT_CB_R)[0]})
        return result

    def log_path(self, slot):
        """The log file of process slot."""
        _slot_offset(slot)
        return os.path.join(self.session_dir, "%s%d%s" % (LOG_PREFIX, slot, LOG_SUFFIX))


def _slot_offset(slot):
    if not isinstance(slot, int) or not 0 <= slot < NUM_SLOTS:
        raise ValueError("invalid process slot %r" % (slot,))
    return SLOTS_OFF + slot * SLOT_SIZE


def _put_text(mm, offset, length, text):
    data = text.encode("utf-8")[:length]
    mm[offset:offset + length] = data + bytes(length - len(data))


def _get_text(mm, offset, length):
    return bytes(mm[offset:offset + length]).rstrip(b"\0").decode("utf-8", "replace")


# ---- Process logs ------------------------------------------------------------------------

MAX_LOG_TEXT = 4000


class ProcLog(object):
    """Appends one JSON line per event to a process's log file:
    {"t": simulated time, "k": out | err | gpio | rig, "s": text, "p": process name}."""

    def __init__(self, path, name):
        self.name = name
        self._lock = threading.Lock()
        self._fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)

    def write(self, kind, text, v):
        line = json.dumps({"t": v, "k": kind, "s": text[:MAX_LOG_TEXT], "p": self.name}) + "\n"
        with self._lock:
            if self._fd is not None:
                os.write(self._fd, line.encode("utf-8"))

    def close(self):
        with self._lock:
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None


class LogTail(object):
    """Reads the new lines of every process log in a session folder."""

    def __init__(self, session_dir):
        self.session_dir = session_dir
        self._offsets = {}
        self._next_id = 1

    def poll(self):
        """New log entries since the last poll (dicts as written, plus "id" and "slot")."""
        entries = []
        for n in range(NUM_SLOTS):
            path = os.path.join(self.session_dir, "%s%d%s" % (LOG_PREFIX, n, LOG_SUFFIX))
            try:
                with open(path, "rb") as f:
                    f.seek(self._offsets.get(n, 0))
                    data = f.read()
            except OSError:
                continue
            end = data.rfind(b"\n") + 1  # a half-written last line waits for the next poll
            self._offsets[n] = self._offsets.get(n, 0) + end
            for raw in data[:end].splitlines():
                try:
                    entry = json.loads(raw.decode("utf-8"))
                except ValueError:
                    continue
                entry["slot"] = n
                entries.append(entry)
        entries.sort(key=lambda e: e.get("t", 0.0))
        for entry in entries:
            entry["id"] = self._next_id
            self._next_id += 1
        return entries


# ---- Process context ---------------------------------------------------------------------

FRAME_DEPTH = 40  # frames walked up from the caller
FRAME_REFRESH_R = 0.25  # real seconds between cb_r refreshes while the callback thread stays put


class ProcessContext(object):
    """What a script started through rigrun.py knows about itself: session, slot, log."""

    def __init__(self, session, slot, log):
        self.session = session
        self.slot = slot
        self.log = log
        self.callback_ident = None  # thread id of the GPIO callback thread, set by the fake
        self._last = {0: None, 1: None}
        self._last_r = {0: 0.0, 1: 0.0}
        self._is_project = {}

    def gpio(self, text):
        self.log.write("gpio", text, self.session.vnow())

    def _project_file(self, filename):
        known = self._is_project.get(filename)
        if known is None:
            if filename.startswith("<"):  # <frozen runpy>, <string>: no file
                self._is_project[filename] = False
                return False
            path = os.path.normcase(os.path.abspath(filename))
            root, rig = os.path.normcase(PROJECT_ROOT) + os.sep, os.path.normcase(RIG_DIR) + os.sep
            known = path.startswith(root) and not path.startswith(rig)
            self._is_project[filename] = known
        return known

    def report_frames(self):
        """Record the innermost project-file frames of the calling thread (kind 1 on the
        callback thread, else 0), only when they changed."""
        kind = 1 if threading.get_ident() == self.callback_ident else 0
        frame = sys._getframe(1)
        found = []
        depth = 0
        while frame is not None and depth < FRAME_DEPTH and len(found) < FRAMES_PER_RECORD:
            code = frame.f_code
            if self._project_file(code.co_filename):
                found.append((code.co_filename, frame.f_lineno, code.co_name))
            frame = frame.f_back
            depth += 1
        if found != self._last[kind]:
            self._last[kind] = found
            self._last_r[kind] = self.session.rnow()
            self.session.set_frames(self.slot, kind, found)
        elif kind == 1 and found and self.session.rnow() - self._last_r[1] > FRAME_REFRESH_R:
            self._last_r[1] = self.session.rnow()
            self.session.set_frames(self.slot, 1, found)
