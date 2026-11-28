#!/usr/bin/env python3
"""Measure the MJW clock hardware on the Pi; the numbers go into settings.json.

    python3 measure.py edges --hand hour --steps 100000 --out hour-edges.csv [--marks 12]
        Steps forward at the fast pace, records every switch change (step number and
        down = closed / up = open), and prints the mark spacing, mark widths and the real
        seconds per step. steps_per_turn = spacing x marks per turn (count the marks by eye
        while the hand turns, or use a disc with one mark).
    python3 measure.py jog --hand minute
        Homes the hand to the leading edge of the next mark, then steps forward by the
        amounts you type until the hand points exactly at 12. The total is home_offset_steps.

Stop the service first (sudo systemctl stop mjw-clock). On a PC, run it through the rig.
"""
import argparse
import csv
import json
import os
import sys
import time

import clockio

EXIT_OK = 0
EXIT_REFUSED = 2


def analyse_edges(events, marks=None):
    """Summary of switch events [(step, "down" | "up")]: leading edges, mark widths, spacing."""
    leading = [step for step, kind in events if kind == "down"]
    widths = []
    for i, (step, kind) in enumerate(events):
        if kind != "down":
            continue
        for later, later_kind in events[i + 1:]:
            if later_kind == "up":
                widths.append(later - step)
                break
            if later_kind == "down":
                break
    spacings = [b - a for a, b in zip(leading, leading[1:])]
    mean = float(sum(spacings)) / len(spacings) if spacings else None
    return {
        "leading": leading,
        "widths": widths,
        "spacing_mean": mean,
        "spacing_min": min(spacings) if spacings else None,
        "spacing_max": max(spacings) if spacings else None,
        "count": len(leading),
        "steps_per_turn": mean * marks if (mean is not None and marks) else None,
    }


def _parser():
    p = argparse.ArgumentParser(prog="measure.py", description="Measure the clock discs (on the Pi).")
    p.add_argument("--settings", default=clockio.SETTINGS_PATH, help=argparse.SUPPRESS)
    sub = p.add_subparsers(dest="command", metavar="command")
    sub.required = True
    edges = sub.add_parser("edges", help="record the switch edges over N fast steps")
    edges.add_argument("--hand", choices=("minute", "hour"), required=True)
    edges.add_argument("--steps", type=int, required=True, help="how many steps forward")
    edges.add_argument("--marks", type=int, help="marks per turn, to work out steps_per_turn")
    edges.add_argument("--out", help="also write the events to this CSV file")
    jog = sub.add_parser("jog", help="home, then step forward by typed amounts")
    jog.add_argument("--hand", choices=("minute", "hour"), required=True)
    return p


def _refusal(rdir):
    problem = clockio.gpio_guard()
    if problem:
        return problem
    _, age = clockio.fresh_status(rdir, time.time())
    if age is not None:
        return "clockd service is running; stop it first: sudo systemctl stop mjw-clock"
    return None


def _edges(driver, name, steps, marks, out_path):
    hand = driver.hands[name]
    driver.enable(name, True)
    events = []
    low = hand.prev_low
    start = time.monotonic()
    for i in range(1, steps + 1):
        driver.step([name])
        if hand.prev_low != low:
            low = hand.prev_low
            events.append((i, "down" if low else "up"))
        if i % 10000 == 0:
            sys.stderr.write("%d steps, %d switch changes\n" % (i, len(events)))
    elapsed = time.monotonic() - start
    result = analyse_edges(events, marks)
    result.update({"hand": name, "steps": steps, "seconds_per_step": elapsed / steps if steps else None})
    if out_path:
        with open(out_path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(["step", "switch"])
            writer.writerows(events)
    print(json.dumps(result, indent=2))


def _jog(driver, name):
    driver.home(name, lambda: None)
    print("%s hand is at the leading edge of a mark." % name)
    total = 0
    while True:
        try:
            line = input("steps forward (empty line to finish): ").strip()
        except EOFError:
            break
        if not line:
            break
        try:
            n = int(line)
        except ValueError:
            print("a whole number, please")
            continue
        if n < 0:
            print("forward only")
            continue
        driver.run_steps({name: n}, lambda: None)
        total += n
        print("total from the edge: %d" % total)
    print("home_offset_steps candidate for %s: %d" % (name, total))


def main(argv=None):
    args = _parser().parse_args(argv)
    rdir = clockio.run_dir()
    problem = _refusal(rdir)
    if problem:
        sys.stderr.write("measure: %s\n" % problem)
        return EXIT_REFUSED
    try:
        settings = clockio.load_settings(args.settings)
    except ValueError as exc:
        sys.stderr.write("measure: %s\n" % exc)
        return EXIT_REFUSED
    try:
        lock = clockio.acquire_lock()
    except clockio.AlreadyRunning:
        sys.stderr.write("measure: the clock lock %s is held: is clockd running? Stop it first.\n"
                         % clockio.lock_path())
        return EXIT_REFUSED
    except OSError as exc:
        sys.stderr.write("measure: cannot take the clock lock %s: %s\n" % (clockio.lock_path(), exc))
        return EXIT_REFUSED
    if clockio.forget_marks(clockio.state_dir()):
        sys.stderr.write("measure: this moves the hands, so the saved mark reference (%s) is deleted. "
                         "When clockd runs again it will say 'needs reference': answer it with "
                         "clockctl.py set-reference --hour H.\n"
                         % os.path.join(clockio.state_dir(), clockio.MARKS_FILE))
    try:
        import RPi.GPIO as GPIO
        import clockd
        driver = clockd.Driver(GPIO, time, settings, lambda hand: None)
        try:
            driver.setup()
            if args.command == "edges":
                _edges(driver, args.hand, args.steps, args.marks, args.out)
            else:
                _jog(driver, args.hand)
        except KeyboardInterrupt:
            sys.stderr.write("measure: stopped\n")
        finally:
            driver.cleanup()
    finally:
        lock.close()
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
