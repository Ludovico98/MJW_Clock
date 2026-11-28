#!/usr/bin/env python3
"""Set the MJW clock minute hand to the requested minute."""

import argparse
import sys

from clock_controller import ClockController
from clock_state import ClockState


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Move the minute hand to the specified minute.")
    parser.add_argument(
        "minute",
        type=int,
        help="Target minute (0-59)."
    )
    parser.add_argument(
        "--force-home",
        action="store_true",
        help="Re-home the minute hand before positioning (ignores stored state).",
    )
    return parser.parse_args()


def validate_input(minute_value: int) -> None:
    if minute_value < 0 or minute_value > 59:
        raise ValueError("Minute must be between 0 and 59 inclusive.")


def main() -> int:
    try:
        args = parse_args()
        validate_input(args.minute)

        print(f"Setting minute hand to {args.minute:02d} minutes")

        state = ClockState()
        minute_state = state.minute_state()
        current_minute = state.current_minute()

        with ClockController() as controller:
            if args.force_home or not minute_state.known or current_minute is None:
                steps = controller.set_minute(args.minute)
                state.record_minute_move(args.minute, steps, homed=True)
                print(f"Minute hand homed using limit switch and moved {steps} steps to position {args.minute:02d}.")
            else:
                delta_minutes = (args.minute - current_minute) % 60
                steps = controller.advance_minutes(delta_minutes)
                state.record_minute_move(args.minute, steps, homed=False)

                if steps:
                    print(
                        f"Minute hand advanced by {delta_minutes} minute(s) ({steps} motor steps) "
                        f"to reach {args.minute:02d}."
                    )
                else:
                    print("Minute hand already at requested position; no movement required.")

        print("Minute hand set successfully")
        return 0
    except ValueError as exc:
        print(f"Input error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - allow hardware errors to surface
        print(f"Failed to set minute hand: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
