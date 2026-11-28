"""Shared test fixture: fixed test hardware and a helper that makes a session in a temp folder."""
import json
import os
import shutil
import tempfile
import time

import rigcore

START_V = time.mktime((2026, 11, 27, 11, 58, 30, 0, 0, -1))  # 11:58:30 local time
HANDS_NOON = 0.0  # hands at 12:00: both discs sit on a mark

# Fixed test hardware (today's defaults), so that editing the shipped hardware.json
# after the Pi measurements does not change what these tests expect.
TEST_HARDWARE = {
    "pins": {"stepMin": 31, "stepHr": 37, "enaMin": 29, "enaHr": 35,
             "dirMin": 40, "dirHr": 33, "switchMin": 32, "switchHr": 22},
    "motors": {"min": {"steps_per_turn": 47087.1, "marks": 1, "mark_width": 600},
               "hr": {"steps_per_turn": 45641.8, "marks": 12, "mark_width": 400}},
    "enable_level": "LOW",
    "forward_level": "HIGH",
    "floating_enable": "disabled",
    "start": "11:58:30",
    "speed": 60,
    "hands": "12:00",
}


def make_session(testcase, speed=1.0, hands_minutes=HANDS_NOON, start_v=START_V, **hardware_changes):
    """A new session in a temp folder, on TEST_HARDWARE with any top-level keys changed.
    The folder and the session are cleaned up when testcase ends."""
    folder = tempfile.mkdtemp(prefix="rigcore-test-")
    testcase.addCleanup(shutil.rmtree, folder)
    fixture = os.path.join(folder, "test-hardware.json")
    with open(fixture, "w", encoding="utf-8") as f:
        json.dump(dict(TEST_HARDWARE, **hardware_changes), f)
    hw = rigcore.Hardware.load(fixture)
    s = rigcore.Session.create(os.path.join(folder, "session"), hw, start_v, speed, hands_minutes)
    testcase.addCleanup(s.close)
    return s
