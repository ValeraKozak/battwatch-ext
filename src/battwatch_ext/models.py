"""Domain types shared by every layer. No OS access here."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import StrEnum


class Kind(StrEnum):
    AUDIO = "audio"
    MOUSE = "mouse"
    KEYBOARD = "keyboard"
    GAMEPAD = "gamepad"
    POWERBANK = "powerbank"
    PHONE = "phone"
    OTHER = "other"


class Status(StrEnum):
    OK = "ok"                      # live value from a connected device
    STALE = "stale"                # OS returned a cached value, device is offline
    DISCONNECTED = "disconnected"  # known device, offline, no value
    UNSUPPORTED = "unsupported"    # connected, but exposes no battery data
    ERROR = "error"                # the query itself failed


class Stability(StrEnum):
    """How far a device id can be trusted to stay the same over time."""

    STABLE = "stable"        # serial, public MAC, user-defined id
    LIKELY = "likely"        # static random MAC, OS container id
    EPHEMERAL = "ephemeral"  # rotating MAC, gamepad slot: never used for history


@dataclass(frozen=True)
class Device:
    id: str
    name: str
    kind: Kind = Kind.OTHER
    transport: str = "unknown"
    stability: Stability = Stability.STABLE


@dataclass(frozen=True)
class Reading:
    device: Device
    ts: float  # unix seconds, UTC
    status: Status
    source: str
    percent: int | None = None
    level: str | None = None  # coarse level (empty/low/medium/full) when no % exists
    charging: bool | None = None  # None: the source does not say
    health_percent: float | None = None
    full_mwh: float | None = None
    design_mwh: float | None = None
    cycle_count: int | None = None
    temperature_c: float | None = None
    detail: str | None = None
    components: dict[str, int] = field(default_factory=dict)  # e.g. left/right earbud

    @property
    def usable(self) -> bool:
        """True only for live percentages: the sole input for trends and alerts."""
        return self.status is Status.OK and self.percent is not None

    def to_dict(self) -> dict:
        data = asdict(self)
        data["time"] = iso(self.ts)
        return data


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")
