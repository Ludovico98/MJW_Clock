"""Make Python's time module follow the rig's simulated clock inside this process.

install(session) replaces time.time, time_ns, localtime, gmtime, strftime, ctime,
asctime and sleep. Simulated time is the session's V = V0 + speed * (rnow - R0).
sleep(d) waits d simulated seconds, on a per-thread schedule: a thread that sleeps
in a loop keeps its rhythm even when each call overshoots a little. time.monotonic
and time.perf_counter stay real (threading and subprocess rely on them).

Python 3.7+ standard library only.
"""
import threading
import time

SLACK_V = 0.5  # simulated seconds a thread may run late before its schedule restarts
IDLE_V = 2.0  # a larger gap may be idle time (the thread did something else), not lost time...
IDLE_R = 0.25  # ...but only if it is also longer than this in real seconds (else: a stall, lost)
PAUSE_POLL = 0.05  # real seconds between checks while the clock is paused
MAX_NAP = 0.05  # longest real nap, so that speed changes and jumps are noticed
SPIN_BELOW = 0.002  # real seconds: closer than this to the target, busy-wait
NAP_MARGIN = 0.001  # real seconds to leave for the busy-wait after a nap

_NAMES = ("time", "time_ns", "localtime", "gmtime", "strftime", "ctime", "asctime", "sleep")
_real = {name: getattr(time, name) for name in _NAMES}
real_sleep = _real["sleep"]
_real_localtime, _real_gmtime = _real["localtime"], _real["gmtime"]
_real_strftime, _real_ctime, _real_asctime = _real["strftime"], _real["ctime"], _real["asctime"]

_session = None
_on_lost = None
_on_call = None
_generation = 0  # bumped by install and uninstall; a thread's schedule from an older one is dropped
_local = threading.local()  # per thread: generation, deadline, jump (jump_total when deadline was set)


def _time():
    if _on_call is not None:
        _on_call()
    return _session.vnow()


def _time_ns():
    if _on_call is not None:
        _on_call()
    return int(_session.vnow() * 1e9)


def _localtime(secs=None):
    if _on_call is not None:
        _on_call()
    return _real_localtime(_session.vnow() if secs is None else secs)


def _gmtime(secs=None):
    if _on_call is not None:
        _on_call()
    return _real_gmtime(_session.vnow() if secs is None else secs)


def _strftime(fmt, *args):
    if _on_call is not None:
        _on_call()
    if args:
        return _real_strftime(fmt, *args)
    return _real_strftime(fmt, _real_localtime(_session.vnow()))


def _ctime(secs=None):
    if _on_call is not None:
        _on_call()
    return _real_ctime(_session.vnow() if secs is None else secs)


def _asctime(*args):
    if _on_call is not None:
        _on_call()
    if args:
        return _real_asctime(*args)
    return _real_asctime(_real_localtime(_session.vnow()))


def _sleep(seconds):
    if _on_call is not None:
        _on_call()
    if seconds < 0:
        raise ValueError("sleep length must be non-negative")
    session = _session
    if seconds == 0:
        real_sleep(0)
        return
    local = _local
    if getattr(local, "generation", None) != _generation:
        local.generation, local.deadline, local.jump = _generation, None, 0.0
    now = session.vnow()
    jump_at_start = session.jump_total()
    deadline = local.deadline
    base = now
    if deadline is not None:
        deadline += jump_at_start - local.jump  # a time jump moves the schedule with it
        lag = now - deadline
        if lag <= SLACK_V:
            base = deadline
        elif _on_lost is not None and (lag <= IDLE_V or lag <= IDLE_R * session.clock()[2]):
            _on_lost(lag)  # late by a stall (even a short real one at high speed), not idle
    target = base + seconds
    local.deadline, local.jump = target, jump_at_start
    _wait(session, target, jump_at_start)


def _wait(session, target, jump_at_start):
    """Block until simulated time reaches target (moved by any time jump since jump_at_start)."""
    while True:
        v0, r0, speed = session.clock()
        remaining_v = target + (session.jump_total() - jump_at_start) - (v0 + speed * (session.rnow() - r0))
        if remaining_v <= 0:
            return
        if speed <= 0:
            real_sleep(PAUSE_POLL)
            continue
        remaining = remaining_v / speed
        if remaining > SPIN_BELOW:
            real_sleep(min(remaining - NAP_MARGIN, MAX_NAP))
        # else: busy-wait, the loop reads the clock again


def install(session, on_lost=None, on_call=None):
    """Make the time functions follow session. on_lost(seconds_v) is called when a thread
    runs late and its schedule restarts; on_call() on every patched call."""
    global _session, _on_lost, _on_call, _generation
    _generation += 1
    _session, _on_lost, _on_call = session, on_lost, on_call
    time.time, time.time_ns = _time, _time_ns
    time.localtime, time.gmtime = _localtime, _gmtime
    time.strftime, time.ctime, time.asctime = _strftime, _ctime, _asctime
    time.sleep = _sleep


def uninstall():
    """Put the real time functions back. Harmless if not installed."""
    global _session, _on_lost, _on_call, _generation
    _generation += 1
    for name in _NAMES:
        setattr(time, name, _real[name])
    _session = _on_lost = _on_call = None
