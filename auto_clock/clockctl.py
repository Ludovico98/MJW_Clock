#!/usr/bin/env python3
"""Maintenance tool for the MJW clock service, for use over SSH.

    python3 clockctl.py status
    python3 clockctl.py resync | stop | start
    python3 clockctl.py set-reference --hour H     (H = the hour the parked hour hand points at;
                                                    only while the service says "needs reference")

It only reads status.json and writes command.json; it never touches the motors. For a
foreground run of clockd.py, set the same MJW_CLOCK_RUN_DIR (e.g. /tmp/mjw-clock).
Exit codes: 0 OK, 1 the service is not running, 2 bad arguments, 3 the service would refuse it.
"""
import argparse
import os
import sys
import time

import clockio

EXIT_OK = 0
EXIT_NOT_RUNNING = 1
EXIT_USAGE = 2
EXIT_REFUSED = 3
NEEDS_REF = "needs reference"
POLL_S = 0.2


def _parser():
    p = argparse.ArgumentParser(prog="clockctl.py", description="Talk to the MJW clock service.")
    sub = p.add_subparsers(dest="command", metavar="command")
    sub.required = True
    sub.add_parser("status", help="show what the service is doing")
    sub.add_parser("resync", help="home both hands again and move them to the current time")
    sub.add_parser("stop", help="stop the motors (a reboot always comes back running)")
    sub.add_parser("start", help="start again after stop (homes first)")
    ref = sub.add_parser("set-reference", help="tell the service which hour the parked hand shows")
    ref.add_argument("--hour", type=int, help="the hour the parked hour hand points at (1-12)")
    ref.add_argument("--minute", type=int, help="the minute the parked minute hand points at (0-59)")
    return p


def _check_text(check):
    if not isinstance(check, dict):
        return "none yet"
    when = check.get("time")
    when_text = time.strftime("%H:%M:%S", time.localtime(when)) if isinstance(when, (int, float)) else "?"
    return "%s steps, at %s" % (check.get("gap_steps"), when_text)


def _status(rdir, out):
    status, age = clockio.fresh_status(rdir, time.time())
    if age is None:
        out.write("clock service not running (%s)\n" % rdir)
        if status is not None:
            out.write("last status: %s\n" % status.get("state"))
        return EXIT_NOT_RUNNING
    checks = status.get("last_check") or {}
    out.write("state: %s\n" % status.get("state"))
    out.write("message: %s\n" % (status.get("message") or ""))
    out.write("hands: %s\n" % (status.get("shown") or "--:--"))
    out.write("pi time: %s\n" % status.get("local_time"))
    out.write("last check minute: %s\n" % _check_text(checks.get("minute")))
    out.write("last check hour: %s\n" % _check_text(checks.get("hour")))
    out.write("updated: %d s ago\n" % max(0, round(age)))
    return EXIT_OK


def _send(rdir, cmd, fields, out, wait_s):
    status, age = clockio.fresh_status(rdir, time.time())
    if age is None:
        out.write("clock service not running (%s)\n" % rdir)
        return EXIT_NOT_RUNNING
    if cmd == "set-reference" and status.get("state") != NEEDS_REF:
        out.write("the service is '%s': set-reference only works while it says '%s'.\n"
                  "If someone turned the hands by hand: delete %s, then run\n"
                  "  clockctl.py resync\n"
                  "and answer 'needs reference' with set-reference.\n"
                  % (status.get("state"), NEEDS_REF,
                     os.path.join(clockio.state_dir(), clockio.MARKS_FILE)))
        return EXIT_REFUSED
    try:
        path = clockio.send_command(rdir, cmd, **fields)
    except OSError as exc:
        out.write("clock service not running (%s): %s\n" % (rdir, exc))
        return EXIT_NOT_RUNNING
    deadline = time.time() + wait_s
    while time.time() < deadline:
        if not os.path.exists(path):
            out.write("sent: %s; picked up by the service\n" % cmd)
            return EXIT_OK
        time.sleep(POLL_S)
    if not os.path.exists(path):
        out.write("sent: %s; picked up by the service\n" % cmd)
    else:
        out.write("sent: %s; not picked up yet\n" % cmd)
    return EXIT_OK


def main(argv=None, out=sys.stdout, wait_s=10.0):
    args = _parser().parse_args(argv)
    rdir = clockio.run_dir()
    if args.command == "status":
        return _status(rdir, out)
    fields = {}
    if args.command == "set-reference":
        if args.hour is None and args.minute is None:
            sys.stderr.write("clockctl: set-reference needs --hour and/or --minute\n")
            return EXIT_USAGE
        if args.hour is not None:
            if not 1 <= args.hour <= 12:
                sys.stderr.write("clockctl: --hour must be 1-12\n")
                return EXIT_USAGE
            fields["hour"] = args.hour
        if args.minute is not None:
            if not 0 <= args.minute <= 59:
                sys.stderr.write("clockctl: --minute must be 0-59\n")
                return EXIT_USAGE
            fields["minute"] = args.minute
    return _send(rdir, args.command, fields, out, wait_s)


if __name__ == "__main__":
    sys.exit(main())
