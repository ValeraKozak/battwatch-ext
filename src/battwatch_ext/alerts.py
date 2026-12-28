"""Low battery and jump alerts with hysteresis and persistent deduplication."""

from __future__ import annotations

from dataclasses import asdict, dataclass

from .anomalies import detect
from .models import Kind, Reading, Status
from .storage import Profile, Storage

CRITICAL_KINDS = {Kind.MOUSE, Kind.KEYBOARD, Kind.AUDIO}
HYSTERESIS = 5
REPEAT_CRITICAL = 6 * 3600.0
REPEAT_JUMP = 3600.0


@dataclass(frozen=True)
class Alert:
    device_id: str
    name: str
    severity: str  # low / critical / jump
    message: str

    def to_dict(self) -> dict:
        return asdict(self)


def is_critical_device(kind: Kind, profile: Profile) -> bool:
    return kind in CRITICAL_KINDS if profile.critical is None else profile.critical


def thresholds(kind: Kind, profile: Profile) -> tuple[int, int]:
    """(low, critical) in percent; peripherals you work with warn earlier."""
    low, critical = (25, 10) if is_critical_device(kind, profile) else (15, 5)
    low = low if profile.low is None else profile.low
    critical = critical if profile.critical_level is None else profile.critical_level
    return low, min(critical, low)


def severity(reading: Reading, profile: Profile) -> int:
    """0 = fine, 1 = low, 2 = critical. Only live readings count."""
    if reading.status is not Status.OK:
        return 0
    if reading.percent is None:
        return {"empty": 2, "low": 1}.get(reading.level or "", 0)
    low, critical = thresholds(reading.device.kind, profile)
    return 2 if reading.percent <= critical else 1 if reading.percent <= low else 0


def _recovered(reading: Reading, profile: Profile) -> bool:
    if reading.percent is None:
        return reading.level in ("medium", "full")
    low, _ = thresholds(reading.device.kind, profile)
    return reading.percent >= min(100, low + HYSTERESIS)


def evaluate(store: Storage, reading: Reading, profile: Profile, now: float) -> list[Alert]:
    if reading.status is not Status.OK:
        return []  # a cached value must neither raise nor reset an alert
    device, alerts = reading.device, []
    level = severity(reading, profile)
    if level == 0:
        if _recovered(reading, profile):
            store.reset_alert(device.id, "level")
    elif reading.charging is not True:
        repeat = REPEAT_CRITICAL if level == 2 else None
        if store.claim_alert(device.id, "level", level, now, repeat):
            value = f"{reading.percent}%" if reading.percent is not None else reading.level
            name = "critical" if level == 2 else "low"
            alerts.append(Alert(device.id, device.name, name, f"{device.name}: battery {name}, {value}"))

    if reading.percent is not None:
        jumps = [a for a in detect(store.history(device.id, limit=200)) if a.ts == reading.ts]
        if jumps and store.claim_alert(device.id, "jump", 1, now, REPEAT_JUMP):
            jump = jumps[-1]
            alerts.append(Alert(device.id, device.name, "jump",
                                f"{device.name}: {jump.before}% -> {jump.after}% in {jump.seconds:.0f} s, "
                                f"{jump.explanation}"))
    return alerts
