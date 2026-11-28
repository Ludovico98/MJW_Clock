#!/usr/bin/env python3
"""MJW clock service: keeps both hands on local wall-clock time, 24/7.

It is the only program that drives the motors. At start it waits for the time to be synced,
homes both hands on their switch marks, drives fast to the current time, then tracks the wall
clock. Status and commands go through files in /run/mjw-clock (see clockio.py).
Spec: docs/superpowers/specs/2026-11-28-auto-clock-design.md.

RPi.GPIO is imported only inside main(), after the PC guard: never at module level.
"""
import argparse
import math
import os
import signal
import sys
import time
import traceback

import clockio
import clocklogic

STARTING = "starting"
SYNC = "waiting for time sync"
HOMING = "homing"
NEEDS_REF = "needs reference"
MOVING = "moving to time"
RUNNING = "running"
DST = "waiting (DST)"
STOPPED = "stopped"
ERROR = "error"

EXIT_OK = 0
EXIT_SETTINGS = 2
EXIT_RUNNING = 3

PIECE_S = 0.25  # longest single sleep while waiting, so commands and status stay responsive
STATUS_EVERY_S = 1.0  # status writes and command checks, at most this often
DST_WAIT_MINUTES = 5  # an hour hand waiting further ahead than this shows "waiting (DST)"
START_WAIT_MINUTES = 2  # at start, a hand at most this far ahead waits instead of going round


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

    def home(self, name, tick, on_release=None):
        """Spec section 7, homing steps 1-2: back off a closed switch, then step forward to the
        next leading edge. Returns whether the switch was closed at the start. Leaves the hand
        enabled and its position unknown (None): the caller decides which mark this is.
        on_release() runs the moment a closed switch opens (the hand is then just before the
        mark it started on), before anything else can happen."""
        hand = self.hands[name]
        hs = hand.hs
        hand.pos = None
        self.enable(name, True)
        was_low = hand.switch_low()
        hand.prev_low = was_low
        # tick() may raise Command (a restart of homing). It never runs between the step that
        # opens the switch and on_release(), nor between the step that finds the edge and the
        # return, so the caller can always record where the hand is before a command lands.
        backed = 0
        while hand.switch_low():
            if backed >= hs.release_limit_steps:
                raise HomingError("%s switch stuck" % name)
            tick()
            self.step([name], forward=False)
            backed += 1
        if backed and on_release is not None:
            on_release()
        limit = int(math.ceil(hs.steps_per_turn + self.settings.home_margin_steps))
        moved = 0
        while True:
            if moved >= limit:
                raise HomingError("%s switch not found" % name)
            edges = self.step([name])
            moved += 1
            if name in edges:
                return was_low
            tick()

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


class Command(Exception):
    """A command from command.json that changes what the service is doing."""

    def __init__(self, cmd):
        Exception.__init__(self, cmd.get("cmd"))
        self.cmd = cmd


def _log(message):
    print(message, flush=True)  # the journal (systemd) or the terminal


class Clockd(object):
    """The state machine: time sync, homing, reference, moving to time, running.
    gpio is RPi.GPIO (or a fake), clock is the time module (or a fake), synced() says
    whether the system time can be believed."""

    def __init__(self, settings, gpio, clock, rdir, sdir, synced, log=_log):
        self.settings = settings
        self.gpio = gpio
        self.clock = clock
        self.rdir = rdir
        self.sdir = sdir
        self.synced = synced
        self.log = log
        self.state = STARTING
        self.message = ""
        self.driver = Driver(gpio, clock, settings, self._on_edge)
        self._marks = {"minute": None, "hour": None}
        self._last_tick = None
        self._synced_seen = False
        self._status_failed = False

    # Status and commands ----------------------------------------------------------------------
    def tick(self):
        """Called after every step and every short sleep. At most once a second: write the
        status and pick up a command. Raises Command for stop/start/resync, and for
        set-reference while the service is waiting for one."""
        now = self.clock.time()
        if self._last_tick is not None and 0 <= now - self._last_tick < STATUS_EVERY_S:
            return
        self._last_tick = now
        self._write_status(now)
        cmd, reason = clockio.take_command(self.rdir)
        if reason:
            self.log("command ignored: " + reason)
        if cmd is None:
            return
        if cmd["cmd"] == "set-reference" and self.state != NEEDS_REF:
            self.log("set-reference refused: state is " + self.state)
            return
        self.log("command: " + cmd["cmd"])
        raise Command(cmd)

    def _write_status(self, now):
        minute, hour = self.driver.hands["minute"], self.driver.hands["hour"]
        shown = None
        if minute.pos is not None and hour.pos is not None:
            shown = clocklogic.shown_time(minute.hs, minute.pos, hour.hs, hour.pos)
        status = {
            "state": self.state,
            "message": self.message,
            "updated": now,
            "shown": shown,
            "local_time": time.strftime("%H:%M:%S", self.clock.localtime(now)),
            "last_check": {"minute": minute.last_check, "hour": hour.last_check},
            "gap_warn_steps": self.settings.gap_warn_steps,
            "pid": os.getpid(),
        }
        try:
            clockio.write_status(self.rdir, status)
            self._status_failed = False
        except OSError as exc:
            if not self._status_failed:
                self.log("cannot write the status file: %s" % exc)
            self._status_failed = True

    def _set_state(self, state, message=""):
        if (state, message) == (self.state, self.message):
            return
        self.state, self.message = state, message
        self.log("state: %s%s" % (state, " (%s)" % message if message else ""))
        self._write_status(self.clock.time())

    def _sleep_ticking(self, seconds):
        """Sleep in short pieces, ticking between them. Counts the time slept rather than
        reading the clock, so a clock set back (NTP, the rig) cannot stretch the wait."""
        slept = 0.0
        self.tick()
        while slept < seconds:
            piece = min(PIECE_S, seconds - slept)
            self.clock.sleep(piece)
            slept += piece
            self.tick()

    # Switch checks and the mark reference -----------------------------------------------------
    def _on_edge(self, hand):
        """A leading edge while the position is known: snap to the nearest mark and save it."""
        if hand.pos is None:
            return  # homing: the caller decides which mark this is
        hs = hand.hs
        j, gap = clocklogic.nearest_mark(hs, hand.pos)
        hand.pos = j * clocklogic.mark_spacing(hs)
        steps = int(round(gap))
        hand.last_check = {"time": self.clock.time(), "gap_steps": steps}
        self._marks[hs.name] = j
        self._save_marks()
        if abs(gap) > self.settings.gap_warn_steps:
            self.log("warning: %s switch check %d steps off" % (hs.name, steps))

    def _save_marks(self):
        try:
            clockio.save_marks(self.sdir, self._marks)
        except OSError as exc:
            self.log("cannot save the mark reference: %s" % exc)

    # The sequence -----------------------------------------------------------------------------
    def run(self):
        """Run for ever; only an exception (Ctrl+C, SIGTERM, a crash) ends it."""
        self.driver.setup()
        self.log("clockd started")
        while True:
            try:
                if not self._synced_seen:
                    self._wait_for_sync()
                self._home()
                self._reference()
                self._move_to_time()
                self._track()
            except Command as command:
                if command.cmd["cmd"] == "stop":
                    self._stopped()
                # start / resync: home again
            except HomingError as exc:
                self._error(str(exc))

    def _wait_for_sync(self):
        self._set_state(SYNC)
        while not self.synced():
            self._sleep_ticking(self.settings.sync_poll_seconds)
        self._synced_seen = True
        self.log("time is synced")

    def _home(self):
        self.driver.disable_all()
        self._set_state(HOMING)
        self.log("homing both hands")
        saved = clockio.load_marks(self.sdir, self.settings)
        self._marks = dict(saved)
        for hand in self.driver.hands.values():
            hand.pos = None
        for name in ("minute", "hour"):
            hand = self.driver.hands[name]

            def released(name=name, hand=hand):
                # Backed out of the saved mark: the hand is now just before it, so the mark
                # behind it is saved - 1. Saved at once, so a homing restarted from here
                # (Re-sync, SIGTERM, a power cut) still works out the right mark.
                if hand.hs.marks_per_turn > 1 and saved[name] is not None:
                    self._marks[name] = (saved[name] - 1) % hand.hs.marks_per_turn
                    self._save_marks()

            was_low = self.driver.home(name, self.tick, released)
            self.driver.enable(name, False)
            k = clocklogic.mark_at_start(hand.hs, was_low, saved[name])
            if k is not None:
                hand.pos = k * clocklogic.mark_spacing(hand.hs)
            self._marks[name] = k
            self._save_marks()  # at once: the hand now sits on mark k (spec section 7)

    def _reference(self):
        """A multi-mark disc without a saved reference: wait for clockctl.py set-reference."""
        missing = [name for name in ("minute", "hour") if self.driver.hands[name].pos is None]
        if not missing:
            return
        self.driver.disable_all()
        flags = " ".join("--%s %s" % (name, "H" if name == "hour" else "M") for name in missing)
        self._set_state(NEEDS_REF, "run: clockctl.py set-reference " + flags)
        while True:
            try:
                self._sleep_ticking(1.0)
            except Command as command:
                if command.cmd["cmd"] != "set-reference":
                    raise
                if any(name not in command.cmd for name in missing):
                    self.log("set-reference needs --hour/--minute")
                    continue
                for name in missing:
                    hand = self.driver.hands[name]
                    k = clocklogic.reference_mark(hand.hs, command.cmd[name])
                    hand.pos = k * clocklogic.mark_spacing(hand.hs)
                    self._marks[name] = k
                self._save_marks()
                self.log("reference set: " + ", ".join("%s %s" % (n, command.cmd[n]) for n in missing))
                return

    def _decisions(self, at_start=False):
        """Step-or-wait for both hands at the current local time. at_start (the first decision
        after homing): homing stops on the next mark, so the hour hand starts up to an hour
        ahead; a hand more than START_WAIT_MINUTES ahead goes the long way instead of waiting
        (spec section 6)."""
        tm = self.clock.localtime()
        decisions = {}
        for name, hand in self.driver.hands.items():
            hs = hand.hs
            target = clocklogic.target_pos(hs, clocklogic.hand_fraction(name, tm))
            decision = clocklogic.decide(hs, hand.pos, target)
            if at_start and decision.action == "wait" and decision.ahead_minutes > START_WAIT_MINUTES:
                behind = (target - hand.pos) % hs.steps_per_turn
                decision = clocklogic.Decision("step", int(round(behind)), decision.ahead_minutes)
            decisions[name] = decision
        return decisions

    def _steps(self, decisions):
        counts = {name: d.steps for name, d in decisions.items() if d.action == "step"}
        fast = any(clocklogic.needs_fast(self.driver.hands[name].hs, n, self.settings.catchup_seconds)
                   for name, n in counts.items())
        return counts, fast

    def _move_to_time(self):
        for name in self.driver.hands:
            self.driver.enable(name, True)
        self._set_state(MOVING)
        first = True  # only the first decision may send a hand the long way: later leads come
        while True:   # from switch checks, and going round again could repeat for ever
            counts, fast = self._steps(self._decisions(at_start=first))
            first = False
            if not fast:
                return
            self.driver.run_steps(counts, self.tick)

    def _track(self):
        """Running: about once a second, step each hand to where it should be."""
        while True:
            decisions = self._decisions()
            hour = decisions["hour"]
            if hour.action == "wait" and hour.ahead_minutes > DST_WAIT_MINUTES:
                self._set_state(DST)
            else:
                self._set_state(RUNNING)
            counts, fast = self._steps(decisions)
            if fast:
                self.driver.run_steps(counts, self.tick)
            elif counts:
                self.driver.run_steps(counts, self.tick, seconds=1.0)
            else:
                self._sleep_ticking(1.0)

    def _stopped(self):
        self.driver.disable_all()
        self._set_state(STOPPED)
        while True:
            try:
                self._sleep_ticking(1.0)
            except Command as command:
                if command.cmd["cmd"] in ("start", "resync"):
                    return

    def _error(self, message):
        """Motors off; home again after retry_seconds, or at once on resync/start."""
        self.driver.disable_all()
        self._set_state(ERROR, message)
        self.log("error: " + message)
        try:
            self._sleep_ticking(self.settings.retry_seconds)
        except Command as command:
            if command.cmd["cmd"] == "stop":
                self._stopped()


# --------------------------------------------------------------------------------------------
# Entry point

def _parser():
    p = argparse.ArgumentParser(prog="clockd.py",
                                description="MJW clock service (systemd runs it as mjw-clock).")
    p.add_argument("--settings", default=clockio.SETTINGS_PATH, help=argparse.SUPPRESS)
    return p


def _apply_time_zone(name):
    if not name:
        return
    if not hasattr(time, "tzset"):
        _log("time_zone %s not applied (no time.tzset here): using the system time zone" % name)
        return
    os.environ["TZ"] = name
    time.tzset()


def _interrupt(signum, frame):
    raise KeyboardInterrupt()


def main(argv=None):
    args = _parser().parse_args(argv)
    problem = clockio.gpio_guard()
    if problem:
        sys.stderr.write("clockd: %s\n" % problem)
        return EXIT_SETTINGS
    rdir, sdir = clockio.run_dir(), clockio.state_dir()
    try:
        settings = clockio.load_settings(args.settings)
    except ValueError as exc:
        sys.stderr.write("clockd: %s\n" % exc)
        try:
            os.makedirs(rdir, exist_ok=True)
            clockio.write_status(rdir, {
                "state": ERROR, "message": str(exc), "updated": time.time(), "shown": None,
                "local_time": time.strftime("%H:%M:%S"), "last_check": {"minute": None, "hour": None},
                "gap_warn_steps": None, "pid": os.getpid()})
        except OSError:
            pass
        return EXIT_SETTINGS
    _apply_time_zone(settings.time_zone)
    try:
        os.makedirs(rdir, exist_ok=True)
    except OSError as exc:
        sys.stderr.write("clockd: cannot create %s: %s (a run outside systemd needs "
                         "MJW_CLOCK_RUN_DIR=/tmp/mjw-clock)\n" % (rdir, exc))
        return EXIT_SETTINGS
    try:
        lock = clockio.acquire_lock()
    except clockio.AlreadyRunning:
        sys.stderr.write("clockd: already running (another program holds %s)\n" % clockio.lock_path())
        return EXIT_RUNNING
    except OSError as exc:
        sys.stderr.write("clockd: cannot take the lock %s: %s\n" % (clockio.lock_path(), exc))
        return EXIT_SETTINGS
    try:
        import RPi.GPIO as GPIO
        signal.signal(signal.SIGTERM, _interrupt)
        service = Clockd(settings, GPIO, time, rdir, sdir,
                         lambda: clockio.time_synced(settings.trust_system_clock))
        try:
            service.run()
        except KeyboardInterrupt:
            _log("clockd stopped")
            return EXIT_OK
        except Exception:
            _log(traceback.format_exc())
            raise
        finally:
            service.driver.cleanup()
    finally:
        lock.close()
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
