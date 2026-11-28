"""Pure position logic for the MJW clock hands: no GPIO and no file I/O.

A hand's position is a step count from the leading edge of its reference mark 0,
in [0, steps_per_turn). The minute hand turns once an hour, the hour hand once
every 12 hours. See docs/superpowers/specs/2026-11-28-auto-clock-design.md,
sections 5 to 7.
"""
import collections
import math

MINUTES_PER_TURN = {"minute": 60, "hour": 720}

HandSettings = collections.namedtuple(
    "HandSettings",
    "name step dir enable switch steps_per_turn marks_per_turn home_offset_steps "
    "wait_limit_minutes release_limit_steps")

Settings = collections.namedtuple(
    "Settings",
    "time_zone trust_system_clock enable_level forward_level fast_delay catchup_seconds "
    "gap_warn_steps home_margin_steps retry_seconds sync_poll_seconds hands")

# action: "none" (on target), "wait" (a little ahead: let time catch up) or "step" (steps forward)
Decision = collections.namedtuple("Decision", "action steps ahead_minutes")


def hand_fraction(name, tm):
    """How far round its dial a hand should be at local time tm (0 <= fraction < 1 normally)."""
    if name == "minute":
        return (tm.tm_min + tm.tm_sec / 60.0) / 60.0
    return ((tm.tm_hour % 12) * 60 + tm.tm_min + tm.tm_sec / 60.0) / 720.0


def target_pos(hand, fraction):
    """The whole-step position for a fraction of a turn, offset from mark 0 to 12 o'clock."""
    turn = hand.steps_per_turn
    return float(round((hand.home_offset_steps + fraction * turn) % turn) % turn)


def decide(hand, pos, target):
    """Step forward to the target, wait when only a little ahead, or do nothing."""
    turn = hand.steps_per_turn
    behind = (target - pos) % turn
    steps = int(round(behind))
    ahead = turn - behind
    ahead_minutes = ahead * MINUTES_PER_TURN[hand.name] / turn
    if steps == 0 or round(behind) == round(turn):
        return Decision("none", 0, 0.0)
    if ahead_minutes <= hand.wait_limit_minutes:
        return Decision("wait", 0, ahead_minutes)
    return Decision("step", steps, ahead_minutes)


def steps_per_second(hand):
    """Steps a second at normal running speed."""
    return hand.steps_per_turn / (MINUTES_PER_TURN[hand.name] * 60.0)


def needs_fast(hand, steps, catchup_seconds):
    """True when a gap is more than a few seconds' worth: cover it at the fast pace."""
    return steps > catchup_seconds * steps_per_second(hand)


def mark_spacing(hand):
    return hand.steps_per_turn / float(hand.marks_per_turn)


def _wrap(gap, turn):
    """gap folded into [-turn/2, turn/2)."""
    return (gap + turn / 2.0) % turn - turn / 2.0


def nearest_mark(hand, pos):
    """(index, signed gap in steps) of the mark nearest to pos."""
    spacing = mark_spacing(hand)
    j = int(round(pos / spacing)) % hand.marks_per_turn
    return j, _wrap(pos - j * spacing, hand.steps_per_turn)


def mark_at_start(hand, was_low, saved):
    """Which mark homing found. was_low: the switch was closed before homing (the hand sat
    inside the saved mark). None when a multi-mark disc has no saved reference."""
    if hand.marks_per_turn == 1:
        return 0
    if saved is None:
        return None
    if was_low:
        return saved
    return (saved + 1) % hand.marks_per_turn


def reference_mark(hand, value):
    """The mark a hand parked on a mark edge sits at, when it points at value
    (hour 1-12 for the hour hand, minute 0-59 for the minute hand)."""
    if hand.name == "hour":
        fraction = (value % 12) * 60 / 720.0
    else:
        fraction = value / 60.0
    turn = hand.steps_per_turn
    at = (hand.home_offset_steps + fraction * turn) % turn
    return int(round(at / mark_spacing(hand))) % hand.marks_per_turn


def _dial_minutes(hand, pos):
    turn = hand.steps_per_turn
    return ((pos - hand.home_offset_steps) % turn) * MINUTES_PER_TURN[hand.name] / turn


def shown_time(minute_hand, minute_pos, hour_hand, hour_pos):
    """The time the hands show, "HH:MM" with the hour 01-12. The minute comes from the minute
    hand; the hour hand is read with that minute taken off, so a hand a little early or late
    does not change the hour."""
    minute = int(math.floor(_dial_minutes(minute_hand, minute_pos) + 1e-6)) % 60
    hour = int(round((_dial_minutes(hour_hand, hour_pos) - minute) / 60.0)) % 12
    return "%02d:%02d" % (hour or 12, minute)


def spread(counts):
    """Slices for stepping several hands together: slice i lists the hands that step in it.
    The hand with the most steps steps in every slice; the others are spread evenly."""
    n_max = max(counts.values()) if counts else 0
    slices = []
    for i in range(n_max):
        slices.append(tuple(name for name, n in counts.items()
                            if n > 0 and (i + 1) * n // n_max > i * n // n_max))
    return slices
