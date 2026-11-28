"""Test doubles for clockd: a clock whose sleep only moves simulated time, and a fake RPi.GPIO
driving two discs with switch marks. Test-only code; never imported by the service."""
import time

import clockio


class FakeClock(object):
    """Simulated wall clock: sleep() advances it instantly."""

    class Done(Exception):
        """Raised by sleep() once the simulated time passes `until`: ends a test run."""

    def __init__(self, start, localtime_fn=time.gmtime, until=None):
        self.t = float(start)
        self.localtime_fn = localtime_fn
        self.until = until
        self._hooks = []  # [(t, seq, fn)], sorted
        self._seq = 0

    def time(self):
        return self.t

    def localtime(self, secs=None):
        return self.localtime_fn(self.t if secs is None else secs)

    def sleep(self, seconds):
        if seconds < 0:
            raise ValueError("sleep length must be non-negative")
        self.t += seconds
        while self._hooks and self._hooks[0][0] <= self.t:
            _, _, fn = self._hooks.pop(0)
            fn()
        if self.until is not None and self.t > self.until:
            raise FakeClock.Done()

    def at(self, t, fn):
        """Run fn() once, when the simulated time first reaches t."""
        self._seq += 1
        self._hooks.append((t, self._seq, fn))
        self._hooks.sort(key=lambda h: (h[0], h[1]))

    def shift(self, dt):
        """Move the clock by dt seconds, like an NTP correction."""
        self.t += dt


class FakeDisc(object):
    def __init__(self, step, dir, enable, switch, steps_per_turn, marks, mark_width, pos=0.0):
        self.step, self.dir, self.enable, self.switch = step, dir, enable, switch
        self.steps_per_turn = steps_per_turn
        self.marks = marks
        self.mark_width = mark_width
        self.pos = float(pos)
        self.forward_steps = 0
        self.backward_steps = 0

    def on_mark(self):
        return self.pos % (self.steps_per_turn / float(self.marks)) < self.mark_width


class FakeGPIO(object):
    BOARD = "BOARD"
    OUT = "OUT"
    IN = "IN"
    HIGH = 1
    LOW = 0

    def __init__(self, discs):
        self.discs = list(discs)
        self.mode = None
        self.modes = {}
        self.levels = {}
        self.cleaned = False

    def setmode(self, mode):
        self.mode = mode

    def setwarnings(self, flag):
        pass

    def setup(self, pin, direction, pull_up_down=None, initial=None):
        self.modes[pin] = direction
        if direction == self.OUT:
            self.levels[pin] = self.LOW if initial is None else initial

    def output(self, pin, value):
        if self.cleaned or self.modes.get(pin) != self.OUT:
            raise RuntimeError("pin %s is not set up as an output" % pin)
        before = self.levels.get(pin, self.LOW)
        self.levels[pin] = value
        if before == self.LOW and value == self.HIGH:
            for disc in self.discs:
                if disc.step == pin and self.levels.get(disc.enable) == self.LOW:
                    if self.levels.get(disc.dir) == self.HIGH:
                        disc.pos += 1
                        disc.forward_steps += 1
                    else:
                        disc.pos -= 1
                        disc.backward_steps += 1

    def input(self, pin):
        if self.cleaned or self.modes.get(pin) != self.IN:
            raise RuntimeError("pin %s is not set up as an input" % pin)
        for disc in self.discs:
            if disc.switch == pin:
                return self.LOW if disc.on_mark() else self.HIGH
        return self.HIGH

    def cleanup(self):
        self.cleaned = True

    def enabled(self, pin):
        """True while an (active LOW) enable pin is on."""
        return self.levels.get(pin) == self.LOW


def make_settings(**overrides):
    """The real settings.json with fields replaced; hand fields as minute={...} / hour={...}."""
    settings = clockio.load_settings()
    hands = dict(settings.hands)
    for name in ("minute", "hour"):
        if name in overrides:
            hands[name] = hands[name]._replace(**overrides.pop(name))
    return settings._replace(hands=hands, **overrides)


def make_gpio(settings, minute_pos=0.0, hour_pos=0.0, minute_width=600, hour_width=400,
              minute_turn=None, hour_turn=None):
    """A FakeGPIO with two discs wired to the settings' pins. A turn different from the
    settings value makes the real disc longer or shorter than the service thinks."""
    discs = []
    for name, pos, width, turn in (("minute", minute_pos, minute_width, minute_turn),
                                   ("hour", hour_pos, hour_width, hour_turn)):
        hand = settings.hands[name]
        discs.append(FakeDisc(hand.step, hand.dir, hand.enable, hand.switch,
                              turn if turn is not None else hand.steps_per_turn,
                              hand.marks_per_turn, width, pos))
    return FakeGPIO(discs)


def disc(gpio, settings, name):
    """The fake disc wired to a hand."""
    step = settings.hands[name].step
    return [d for d in gpio.discs if d.step == step][0]
