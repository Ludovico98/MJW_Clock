"""Fake RPi.GPIO for the PC test rig: the pins are the rig session's shared pins.

Works only inside a script started through rig.py (rigcore.CONTEXT is set).
Python 3.7+ standard library only.
"""
import threading
import time
import traceback
import warnings

try:
    import rigcore
except ImportError:  # a plain Python started with the rig's PYTHONPATH, not through rigrun
    raise RuntimeError("This RPi.GPIO is the PC test rig's fake: run the script through rig.py") from None

VERSION = "0.7.1-mjw-rig"
BOARD, BCM = 10, 11
OUT, IN = 0, 1
HIGH, LOW = 1, 0
PUD_OFF, PUD_DOWN, PUD_UP = 20, 21, 22
RISING, FALLING, BOTH = 31, 32, 33
UNKNOWN = -1

POLL_INTERVAL = 0.001  # real seconds between looks at the switch edge counters
_BOARD_GPIO = frozenset([3, 5, 7, 8, 10, 11, 12, 13, 15, 16, 18, 19, 21, 22, 23, 24, 26,
                         29, 31, 32, 33, 35, 36, 37, 38, 40])
_BCM_TO_BOARD = {2: 3, 3: 5, 4: 7, 14: 8, 15: 10, 17: 11, 18: 12, 27: 13, 22: 15, 23: 16,
                 24: 18, 10: 19, 9: 21, 25: 22, 11: 23, 8: 24, 7: 26, 5: 29, 6: 31, 12: 32,
                 13: 33, 19: 35, 16: 36, 26: 37, 20: 38, 21: 40}
_MODE_NAMES = {BOARD: "BOARD", BCM: "BCM"}


def _context():
    if rigcore.CONTEXT is None:
        raise RuntimeError("This RPi.GPIO is the PC test rig's fake: run the script through rig.py")
    return rigcore.CONTEXT


_context()  # importing outside the rig fails at once

_mode = None
_warnings = True
_directions = {}  # BOARD pin -> IN / OUT, as set up by this process
_pulls = {}  # BOARD pin -> PUD_*
_lock = threading.RLock()
_events = {}  # BOARD pin -> _Event
_thread = None
_stop = None  # threading.Event of the running callback thread


class _Event(object):
    def __init__(self, channel, edge, bouncetime, seen):
        self.channel = channel  # as the script numbers it
        self.edge = edge
        self.bounce_v = (bouncetime or 0) / 1000.0
        self.seen = seen  # (falling, rising) counts already dealt with
        self.last_v = None
        self.callbacks = []
        self.detected = False


def _check_mode():
    if _mode is None:
        raise RuntimeError("Please set pin numbering mode using "
                           "GPIO.setmode(GPIO.BOARD) or GPIO.setmode(GPIO.BCM)")


def _board_pin(channel):
    _check_mode()
    if not isinstance(channel, int) or isinstance(channel, bool):
        raise ValueError("Channel must be an integer or list/tuple of integers")
    pin = channel if _mode == BOARD else _BCM_TO_BOARD.get(channel)
    if pin not in _BOARD_GPIO:
        raise ValueError("The channel sent is invalid on a Raspberry Pi")
    return pin


def _pins(channel):
    """[(user channel, BOARD pin)] for one channel or a list/tuple of them."""
    if isinstance(channel, (list, tuple)):
        return [(c, _board_pin(c)) for c in channel]
    return [(channel, _board_pin(channel))]


def _values(value, count):
    if isinstance(value, (list, tuple)):
        if len(value) != count:
            raise RuntimeError("Number of channels != number of values")
        return list(value)
    return [value] * count


def setmode(mode):
    global _mode
    ctx = _context()
    ctx.report_frames()
    if mode not in _MODE_NAMES:
        raise ValueError("An invalid mode was passed to setmode()")
    if _mode is not None and _mode != mode:
        raise ValueError("A different mode has already been set!")
    _mode = mode
    ctx.gpio("setmode(%s)" % _MODE_NAMES[mode])


def getmode():
    _context().report_frames()
    return _mode


def setwarnings(flag):
    global _warnings
    _context().report_frames()
    _warnings = bool(flag)


def _label(pin):
    return rigcore.CONTEXT.session.hw.labels.get(pin, "pin %d" % pin)


def setup(channel, direction, pull_up_down=PUD_OFF, initial=None):
    ctx = _context()
    ctx.report_frames()
    session = ctx.session
    if direction not in (IN, OUT):
        raise ValueError("An invalid direction was passed to setup()")
    if pull_up_down not in (PUD_OFF, PUD_DOWN, PUD_UP):
        raise ValueError("Invalid value for pull_up_down - should be either PUD_OFF, PUD_UP or PUD_DOWN")
    pairs = _pins(channel)
    initials = _values(initial, len(pairs)) if initial is not None else [None] * len(pairs)
    for (_, pin), start in zip(pairs, initials):
        if _warnings:
            mode, _, writer = session.pin_state(pin)
            if mode != rigcore.PIN_UNSET and writer not in (-1, ctx.slot) and _slot_alive(session, writer):
                warnings.warn("This channel is already in use, continuing anyway.  "
                              "Use GPIO.setwarnings(False) to disable warnings.",
                              RuntimeWarning, stacklevel=2)
        session.set_pin_mode(pin, rigcore.PIN_OUT if direction == OUT else rigcore.PIN_IN, ctx.slot)
        _directions[pin] = direction
        _pulls[pin] = pull_up_down
        if direction == OUT and start is not None:
            session.write_pin(pin, start, ctx.slot)
        ctx.gpio("setup %s (BOARD %d) as %s" % (_label(pin), pin, "OUT" if direction == OUT else "IN"))


def _slot_alive(session, slot):
    for entry in session.slots():
        if entry["slot"] == slot:
            return entry["state"] == rigcore.SLOT_RUNNING
    return False


def output(channel, value):
    ctx = _context()
    ctx.report_frames()
    session = ctx.session
    pairs = _pins(channel)
    for (_, pin), level in zip(pairs, _values(value, len(pairs))):
        if _directions.get(pin) != OUT:
            raise RuntimeError("The GPIO channel has not been set up as an OUTPUT")
        role = session.hw.role(pin)
        watched = role is not None and role[1] in ("ena", "dir")
        before = session.pin_state(pin)[1] if watched else None
        if not session.write_pin(pin, level, ctx.slot):
            ctx.gpio("write to %s (BOARD %d) ignored: it is no longer an output "
                     "(cleanup() by another process?)" % (_label(pin), pin))
        elif watched and before != (1 if level else 0):
            ctx.gpio("%s (BOARD %d) -> %s" % (_label(pin), pin, "HIGH" if level else "LOW"))


def input(channel):
    ctx = _context()
    ctx.report_frames()
    pin = _board_pin(channel)
    if pin not in _directions:
        raise RuntimeError("You must setup() the GPIO channel first")
    session = ctx.session
    level = session.read_switch(pin)
    if level is not None:
        return level
    mode, stored, _ = session.pin_state(pin)
    if mode == rigcore.PIN_OUT:
        return stored
    return 1 if _pulls.get(pin) == PUD_UP else 0


def gpio_function(channel):
    ctx = _context()
    ctx.report_frames()
    mode = ctx.session.pin_state(_board_pin(channel))[0]
    return {rigcore.PIN_IN: IN, rigcore.PIN_OUT: OUT}.get(mode, UNKNOWN)


def cleanup(channel=None):
    global _mode
    ctx = _context()
    ctx.report_frames()
    if channel is None:
        pins = sorted(_directions)
    else:
        pins = [pin for _, pin in _pins(channel)]
    for pin in pins:
        if pin in _directions:
            ctx.session.set_pin_mode(pin, rigcore.PIN_UNSET, ctx.slot)
            del _directions[pin]
            _pulls.pop(pin, None)
        _drop_event(pin)
    if channel is None:
        _mode = None
    if pins:
        ctx.gpio("cleanup (BOARD %s)" % ", ".join(str(p) for p in pins))


# ---- Edge detection ------------------------------------------------------------------

def _edge_arg(edge):
    if edge not in (RISING, FALLING, BOTH):
        raise ValueError("The edge must be set to RISING, FALLING or BOTH")


def add_event_detect(channel, edge, callback=None, bouncetime=None):
    ctx = _context()
    ctx.report_frames()
    pin = _board_pin(channel)
    if _directions.get(pin) != IN:
        raise RuntimeError("You must setup() the GPIO channel as an input first")
    _edge_arg(edge)
    if bouncetime is not None and bouncetime <= 0:
        raise ValueError("Bouncetime must be greater than 0")
    with _lock:
        if pin in _events:
            raise RuntimeError("Conflicting edge detection already enabled for this GPIO channel")
        falling, rising = ctx.session.edges(pin)[:2]
        event = _Event(channel, edge, bouncetime, (falling, rising))
        if callback is not None:
            event.callbacks.append(callback)
        _events[pin] = event
        _start_thread()
    ctx.gpio("edge detection on %s (BOARD %d)" % (_label(pin), pin))


def add_event_callback(channel, callback):
    ctx = _context()
    ctx.report_frames()
    pin = _board_pin(channel)
    with _lock:
        if pin not in _events:
            raise RuntimeError("Add event detection using add_event_detect first before adding a callback")
        _events[pin].callbacks.append(callback)


def remove_event_detect(channel):
    _context().report_frames()
    _drop_event(_board_pin(channel))


def event_detected(channel):
    _context().report_frames()
    pin = _board_pin(channel)
    with _lock:
        event = _events.get(pin)
        if event is None:
            return False
        detected, event.detected = event.detected, False
        return detected


def wait_for_edge(channel, edge, bouncetime=None, timeout=None):
    ctx = _context()
    ctx.report_frames()
    pin = _board_pin(channel)
    _edge_arg(edge)
    if _directions.get(pin) != IN:
        raise RuntimeError("You must setup() the GPIO channel as an input first")
    session = ctx.session
    falling, rising = session.edges(pin)[:2]
    start = time.time()
    while True:
        now_falling, now_rising = session.edges(pin)[:2]
        if ((edge in (FALLING, BOTH) and now_falling > falling)
                or (edge in (RISING, BOTH) and now_rising > rising)):
            return channel
        if timeout is not None and (time.time() - start) * 1000.0 >= timeout:
            return None
        time.sleep(POLL_INTERVAL)


def _drop_event(pin):
    with _lock:
        _events.pop(pin, None)
        thread = _detach_thread() if not _events else None
    if thread is not None and thread is not threading.current_thread():
        thread.join(2.0)  # outside _lock: the thread takes it too


def _start_thread():
    """Caller holds _lock."""
    global _thread, _stop
    if _thread is None:
        _stop = threading.Event()
        _thread = threading.Thread(target=_poll_edges, args=(_stop,), name="rig-gpio-callbacks")
        _thread.daemon = True
        _thread.start()


def _detach_thread():
    """Tell the callback thread to stop; returns it. Caller holds _lock."""
    global _thread, _stop
    thread, stop = _thread, _stop
    _thread = _stop = None
    if stop is not None:
        stop.set()
    return thread


def _poll_edges(stop):
    ctx = rigcore.CONTEXT
    ctx.callback_ident = threading.get_ident()
    while not stop.wait(POLL_INTERVAL):
        with _lock:
            items = list(_events.items())
        for pin, event in items:
            falling, rising = ctx.session.edges(pin)[:2]
            new_falling, new_rising = falling - event.seen[0], rising - event.seen[1]
            event.seen = (falling, rising)
            if event.edge == RISING:
                new_falling = 0
            elif event.edge == FALLING:
                new_rising = 0
            for _ in range(new_falling + new_rising):
                _fire(ctx, pin, event)


def _fire(ctx, pin, event):
    now = time.time()
    if event.bounce_v and event.last_v is not None and 0 <= now - event.last_v < event.bounce_v:
        return  # (a negative difference: the time was set back; the bounce time has expired)
    event.last_v = now
    event.detected = True
    ctx.gpio("edge on %s (BOARD %d)" % (_label(pin), pin))
    for callback in list(event.callbacks):
        ctx.report_frames()
        try:
            callback(event.channel)
        except Exception:
            traceback.print_exc()


class PWM(object):
    """PWM does nothing in the rig."""

    def __init__(self, channel, frequency):
        _context().report_frames()
        self.channel, self.frequency = channel, frequency

    def start(self, duty_cycle):
        pass

    def ChangeDutyCycle(self, duty_cycle):
        pass

    def ChangeFrequency(self, frequency):
        self.frequency = frequency

    def stop(self):
        pass
