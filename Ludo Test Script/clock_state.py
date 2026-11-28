"""Persisted positioning data for the MJW clock hands."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from clock_constants import (
    HOUR_STEPS_PER_MINUTE,
    HOUR_STEPS_PER_REV,
    MINUTE_STEPS_PER_MINUTE,
    MINUTE_STEPS_PER_REV,
)

_STATE_FILENAME = "clock_state.json"


def _timestamp() -> str:
    return datetime.now(tz=timezone.utc).isoformat(timespec="seconds")


@dataclass
class HandState:
    known: bool = False
    last_move_steps: int = 0
    total_steps: int = 0
    steps_from_home: int = 0
    revolutions: int = 0
    last_homed: Optional[str] = None
    updated_at: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        payload = {
            "known": self.known,
            "last_move_steps": self.last_move_steps,
            "total_steps": self.total_steps,
            "steps_from_home": self.steps_from_home,
            "revolutions": self.revolutions,
            "last_homed": self.last_homed,
            "updated_at": self.updated_at,
            "metadata": self.metadata,
        }
        return payload

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "HandState":
        if not isinstance(data, dict):
            return cls()
        return cls(
            known=bool(data.get("known", False)),
            last_move_steps=int(data.get("last_move_steps", 0)),
            total_steps=int(data.get("total_steps", 0)),
            steps_from_home=int(data.get("steps_from_home", 0)),
            revolutions=int(data.get("revolutions", 0)),
            last_homed=data.get("last_homed"),
            updated_at=data.get("updated_at"),
            metadata=dict(data.get("metadata", {})),
        )


class ClockState:
    """Read and write the persisted clock hand positions."""

    def __init__(self, path: Optional[str] = None) -> None:
        default_dir = os.path.dirname(__file__)
        self.path = path or os.path.join(default_dir, _STATE_FILENAME)
        self._data = {
            "minute": HandState(),
            "hour": HandState(),
        }
        self._load()

    # ------------------------------------------------------------------
    # Public accessors
    def minute_state(self) -> HandState:
        return self._data["minute"]

    def hour_state(self) -> HandState:
        return self._data["hour"]

    def current_minute(self) -> Optional[int]:
        meta = self.minute_state().metadata
        if self.minute_state().known:
            return int(meta.get("minute", 0))
        return None

    def current_hour_minutes(self) -> Optional[int]:
        hand = self.hour_state()
        if not hand.known:
            return None
        meta = hand.metadata
        hour_minutes = meta.get("total_minutes")
        if hour_minutes is None:
            return None
        return int(hour_minutes)

    # ------------------------------------------------------------------
    # Mutations
    def mark_minute_unknown(self) -> None:
        hand = self.minute_state()
        hand.known = False
        hand.updated_at = _timestamp()
        self._save()

    def mark_hour_unknown(self) -> None:
        hand = self.hour_state()
        hand.known = False
        hand.updated_at = _timestamp()
        self._save()

    def mark_all_unknown(self) -> None:
        stamp = _timestamp()
        minute = self.minute_state()
        hour = self.hour_state()
        minute.known = False
        minute.updated_at = stamp
        hour.known = False
        hour.updated_at = stamp
        self._save()

    def record_minute_move(self, target_minute: int, steps_moved: int, homed: bool) -> None:
        hand = self.minute_state()
        stamp = _timestamp()
        hand.metadata.setdefault("history", [])
        hand.metadata["minute"] = int(target_minute) % 60
        entry = {
            "timestamp": stamp,
            "action": "home" if homed else "move",
            "target_minute": int(target_minute) % 60,
            "steps": int(steps_moved),
        }
        history = hand.metadata["history"]
        history.append(entry)
        history[:] = history[-100:]  # keep latest 100 entries to bound file size

        if homed:
            total_steps = int(target_minute) % 60 * MINUTE_STEPS_PER_MINUTE
            hand.total_steps = total_steps
            hand.steps_from_home = total_steps % MINUTE_STEPS_PER_REV
            hand.revolutions = total_steps // MINUTE_STEPS_PER_REV
            hand.last_homed = stamp
        else:
            hand.total_steps += int(steps_moved)
            hand.steps_from_home = hand.total_steps % MINUTE_STEPS_PER_REV
            hand.revolutions = hand.total_steps // MINUTE_STEPS_PER_REV

        hand.last_move_steps = int(steps_moved)
        hand.known = True
        hand.updated_at = stamp
        self._save()

    def record_hour_move(
        self,
        target_hour_index: int,
        target_minute: int,
        steps_moved: int,
        homed: bool,
        source_hour_24: Optional[int] = None,
    ) -> None:
        hour_index = target_hour_index % 12
        target_minute = int(target_minute) % 60
        total_minutes = (hour_index * 60 + target_minute) % 720

        hand = self.hour_state()
        stamp = _timestamp()
        hand.metadata.setdefault("history", [])
        hand.metadata["hour_index"] = hour_index
        hand.metadata["minute"] = target_minute
        hand.metadata["display_hour"] = 12 if hour_index == 0 else hour_index
        if source_hour_24 is not None:
            hand.metadata["hour_24"] = source_hour_24 % 24
        hand.metadata["total_minutes"] = total_minutes
        entry = {
            "timestamp": stamp,
            "action": "home" if homed else "move",
            "target_hour_index": hour_index,
            "target_minute": target_minute,
            "steps": int(steps_moved),
        }
        history = hand.metadata["history"]
        history.append(entry)
        history[:] = history[-100:]

        if homed:
            total_steps = total_minutes * HOUR_STEPS_PER_MINUTE
            hand.total_steps = total_steps
            hand.steps_from_home = total_steps % HOUR_STEPS_PER_REV
            hand.revolutions = total_steps // HOUR_STEPS_PER_REV
            hand.last_homed = stamp
        else:
            hand.total_steps += int(steps_moved)
            hand.steps_from_home = hand.total_steps % HOUR_STEPS_PER_REV
            hand.revolutions = hand.total_steps // HOUR_STEPS_PER_REV

        hand.last_move_steps = int(steps_moved)
        hand.known = True
        hand.updated_at = stamp
        self._save()

    # ------------------------------------------------------------------
    # Internal helpers
    def _load(self) -> None:
        if not os.path.exists(self.path):
            self._ensure_parent_exists()
            self._save()
            return

        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, json.JSONDecodeError):
            payload = {}

        minute_data = payload.get("minute", {})
        hour_data = payload.get("hour", {})

        self._data["minute"] = HandState.from_dict(minute_data)
        self._data["hour"] = HandState.from_dict(hour_data)

    def _save(self) -> None:
        self._ensure_parent_exists()
        tmp_path = f"{self.path}.tmp"
        serialised = {
            "minute": self.minute_state().to_dict(),
            "hour": self.hour_state().to_dict(),
        }
        try:
            with open(tmp_path, "w", encoding="utf-8") as handle:
                json.dump(serialised, handle, indent=2, sort_keys=True)
                handle.write("\n")
            os.replace(tmp_path, self.path)
        except OSError:
            # If saving fails we don't want to leave a temp file around.
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass

    def _ensure_parent_exists(self) -> None:
        parent = os.path.dirname(self.path)
        if parent and not os.path.exists(parent):
            os.makedirs(parent, exist_ok=True)


__all__ = ["ClockState", "HandState"]
