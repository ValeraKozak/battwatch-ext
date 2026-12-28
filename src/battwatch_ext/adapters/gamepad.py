"""Game controllers: Windows.Gaming.Input when available, XInput as a fallback."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, replace

from ..models import Device, Kind, Reading, Stability, Status


@dataclass(frozen=True)
class PadRecord:
    api: str  # "wgi" or "xinput"
    key: str  # non-roamable id, or the XInput slot number
    name: str = "Gamepad"
    wireless: bool = True
    remaining_mwh: int | None = None
    full_mwh: int | None = None
    design_mwh: int | None = None
    charging: bool | None = None
    xinput_type: int | None = None
    xinput_level: int | None = None
    error: str | None = None


_LEVELS = ("empty", "low", "medium", "full")
_BATTERY_TYPES = (2, 3)  # alkaline, NiMH


def parse_pad(record: PadRecord, now: float) -> Reading:
    if record.api == "xinput":
        # A slot is reassigned on every reconnect, so it does not identify a controller.
        device = Device(f"xinput:slot{record.key}", record.name, Kind.GAMEPAD, "xinput", Stability.EPHEMERAL)
    else:
        digest = hashlib.sha256(record.key.encode()).hexdigest()[:16]
        device = Device(f"gamepad:{digest}", record.name, Kind.GAMEPAD, "gamepad", Stability.LIKELY)
    base = Reading(device, now, Status.UNSUPPORTED, record.api)
    if record.error:
        return replace(base, status=Status.ERROR, detail=record.error)

    if record.api == "xinput":
        if record.xinput_type in _BATTERY_TYPES and record.xinput_level in range(4):
            return replace(base, status=Status.OK, level=_LEVELS[record.xinput_level],
                           detail="XInput reports only four coarse levels")
        wired = record.xinput_type == 1
        return replace(base, detail="wired controller" if wired else "battery type unknown")

    if record.remaining_mwh is None or not record.full_mwh:
        return replace(base, detail="controller sent no battery report")
    percent = max(0, min(100, round(100 * record.remaining_mwh / record.full_mwh)))
    return replace(base, status=Status.OK, percent=percent, charging=record.charging,
                   full_mwh=record.full_mwh, design_mwh=record.design_mwh)


class GamepadAdapter:
    name = "gamepad"

    def __init__(self, backend: Callable[[], list[PadRecord]]):
        self._backend = backend

    def read(self, now: float) -> list[Reading]:
        return [parse_pad(record, now) for record in self._backend()]
