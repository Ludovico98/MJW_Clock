#!/usr/bin/env python3
"""MJW clock service: keeps both hands on local wall-clock time, 24/7.

It is the only program that drives the motors. At start it waits for the time to be synced,
homes both hands on their switch marks, drives fast to the current time, then tracks the wall
clock. Status and commands go through files in /run/mjw-clock (see clockio.py).
Spec: docs/superpowers/specs/2026-11-28-auto-clock-design.md.

RPi.GPIO is imported only inside main(), after the PC guard: never at module level.
"""
import math

import clocklogic


class HomingError(Exception):
    """A hand's switch was not found, or stayed closed while backing off."""


class Hand(object):
    """One hand: its settings, its pins and what the service believes about it."""

    def __init__(self, gpio, hs):
        self.gpio = gpio
        self.hs = hs
        self.pos = None  # steps from the leading edge of mark 0; None while unknown
        self.last_check = None  # {"time": ..., "gap_steps": ...} at the last switch check
        self.prev_low = False  # the switch reading after the last step
        self.forward = None  # the DIR level last written (None: not yet)

    def switch_low(self):
        """True while the switch is closed (the disc is on a mark)."""
        return self.gpio.input(self.hs.switch) == self.gpio.LOW


class Driver(object):
    """Pulses the step pins, reads the switches after every step and reports leading edges
    (a switch closing while the disc moves forward) to on_edge(hand)."""

    def __init__(self, gpio, clock, settings, on_edge):
        self.gpio = gpio
        self.clock = clock
        self.settings = settings
        self.on_edge = on_edge
        self.hands = {name: Hand(gpio, hs) for name, hs in settings.hands.items()}
        self._on = gpio.LOW if settings.enable_level == "LOW" else gpio.HIGH
        self._off = gpio.HIGH if self._on == gpio.LOW else gpio.LOW
        self._fwd = gpio.HIGH if settings.forward_level == "HIGH" else gpio.LOW
        self._back = gpio.LOW if self._fwd == gpio.HIGH else gpio.HIGH

    def setup(self):
        g = self.gpio
        g.setmode(g.BOARD)
        g.setwarnings(False)
        for hand in self.hands.values():
            hs = hand.hs
            for pin in (hs.step, hs.dir, hs.enable):
                g.setup(pin, g.OUT)
            g.setup(hs.switch, g.IN)
            g.output(hs.enable, self._off)
            g.output(hs.step, g.LOW)
            self._set_dir(hand, True)
            hand.prev_low = hand.switch_low()

    def enable(self, name, on):
        self.gpio.output(self.hands[name].hs.enable, self._on if on else self._off)

    def disable_all(self):
        for name in self.hands:
            self.enable(name, False)

    def _set_dir(self, hand, forward):
        if hand.forward is not forward:
            self.gpio.output(hand.hs.dir, self._fwd if forward else self._back)
            hand.forward = forward

    def step(self, names, forward=True, hold=None):
        """One step on every named hand at once. Returns the names that had a leading edge."""
        g = self.gpio
        fast = self.settings.fast_delay
        hands = [self.hands[name] for name in names]
        for hand in hands:
            self._set_dir(hand, forward)
        for hand in hands:
            g.output(hand.hs.step, g.HIGH)
        self.clock.sleep(fast)
        for hand in hands:
            g.output(hand.hs.step, g.LOW)
        self.clock.sleep(fast if hold is None else hold)
        edges = []
        for hand in hands:
            if hand.pos is not None:
                hand.pos = (hand.pos + (1 if forward else -1)) % hand.hs.steps_per_turn
            low = hand.switch_low()
            if forward and low and not hand.prev_low:
                edges.append(hand)
            hand.prev_low = low
        for hand in edges:
            self.on_edge(hand)
        return [hand.hs.name for hand in edges]

    def home(self, name, tick):
        """Spec section 7, homing steps 1-2: back off a closed switch, then step forward to the
        next leading edge. Returns whether the switch was closed at the start. Leaves the hand
        enabled and its position unknown (None): the caller decides which mark this is."""
        hand = self.hands[name]
        hs = hand.hs
        hand.pos = None
        self.enable(name, True)
        was_low = hand.switch_low()
        hand.prev_low = was_low
        backed = 0
        while hand.switch_low():
            if backed >= hs.release_limit_steps:
                raise HomingError("%s switch stuck" % name)
            self.step([name], forward=False)
            backed += 1
            tick()
        limit = int(math.ceil(hs.steps_per_turn + self.settings.home_margin_steps))
        moved = 0
        while True:
            if moved >= limit:
                raise HomingError("%s switch not found" % name)
            edges = self.step([name])
            moved += 1
            tick()
            if name in edges:
                return was_low

    def run_steps(self, counts, tick, seconds=None):
        """Step each hand counts[name] steps forward: at the fast pace (seconds None, all hands
        together) or spread evenly over `seconds` (normal tracking)."""
        counts = {name: n for name, n in counts.items() if n > 0}
        if not counts:
            return
        if seconds is None:
            remaining = dict(counts)
            while remaining:
                names = list(remaining)
                self.step(names)
                tick()
                for name in names:
                    remaining[name] -= 1
                    if not remaining[name]:
                        del remaining[name]
            return
        slices = clocklogic.spread(counts)
        fast = self.settings.fast_delay
        hold = max(fast, seconds / float(len(slices)) - fast)
        for names in slices:
            self.step(names, hold=hold)
            tick()

    def cleanup(self):
        """Motors off, then release the pins. Never raises."""
        try:
            self.disable_all()
        except Exception:
            pass
        try:
            self.gpio.cleanup()
        except Exception:
            pass
