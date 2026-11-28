#!/usr/bin/env python3
"""Set the MJW clock hour hand to the requested position."""

import argparse
import sys

from clock_controller import ClockController
from clock_state import ClockState


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Move the hour hand to the specified time.")
    parser.add_argument(
        "hour",
        type=int,
        help="Target hour (0-23). Values >= 12 map to afternoon positions."
    )
    parser.add_argument(
        "--minute",
        type=int,
        default=0,
        help="Minute offset (0-59) to align the hour hand fractionally."
    )
    parser.add_argument(
        "--force-home",
        action="store_true",
        help="Re-home the hour hand using the limit switch before positioning.",
    )
    return parser.parse_args()


def validate_inputs(hour_value: int, minute_value: int) -> None:
    if hour_value < 0 or hour_value > 23:
        raise ValueError("Hour must be between 0 and 23 inclusive.")
    if minute_value < 0 or minute_value > 59:
        raise ValueError("Minute offset must be between 0 and 59 inclusive.")


def hour_to_index(hour_value: int) -> int:
    return hour_value % 12


def format_display(hour_index: int, minute_value: int) -> str:
    display_hour = hour_index if hour_index != 0 else 12
    return f"{display_hour:02d}:{minute_value:02d}"


def main() -> int:
    try:
        args = parse_args()
        validate_inputs(args.hour, args.minute)

        hour_index = hour_to_index(args.hour)
        display_time = format_display(hour_index, args.minute)
        print(f"Setting hour hand to {display_time}")

        state = ClockState()
        hour_state = state.hour_state()
        current_minutes = state.current_hour_minutes()
        target_total_minutes = (hour_index * 60 + args.minute) % 720

        with ClockController() as controller:
            if args.force_home or not hour_state.known or current_minutes is None:
                steps = controller.set_hour(hour_index, args.minute)
                state.record_hour_move(
                    hour_index,
                    args.minute,
                    steps,
                    homed=True,
                    source_hour_24=args.hour,
                )
                print(
                    "Hour hand homed using limit switch and moved "
                    f"{steps} steps to reach {display_time}."
                )
            else:
                delta_minutes = (target_total_minutes - current_minutes) % 720
                steps = controller.advance_hour_minutes(delta_minutes)
                state.record_hour_move(
                    hour_index,
                    args.minute,
                    steps,
                    homed=False,
                    source_hour_24=args.hour,
                )

                if steps:
                    delta_hours = delta_minutes / 60.0
                    print(
                        f"Hour hand advanced by {delta_minutes} minute-equivalent ({delta_hours:.2f} h) "
                        f"which required {steps} steps."
                    )
                else:
                    print("Hour hand already aligned; no movement required.")

        print("Hour hand set successfully")
        return 0
    except ValueError as exc:
        print(f"Input error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - propagate GPIO errors to stderr
        print(f"Failed to set hour hand: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
