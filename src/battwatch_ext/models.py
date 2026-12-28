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


_CONNECTED = {Status.OK, Status.ERROR, Status.UNSUPPORTED}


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
    power: dict[str, int | bool] = field(default_factory=dict)  # declared by USB, not measured
    links: dict[str, str] = field(default_factory=dict)  # transport -> status, if there are several

    @property
    def state(self) -> str:
        """Status for people: a live reading of a charging device is shown as "charging"."""
        return "charging" if self.status is Status.OK and self.charging else self.status.value

    @property
    def connection(self) -> str:
        """Transports in use now, or the known one if the device is offline."""
        active = [t for t, s in self.links.items() if s in _CONNECTED]
        if "usb_hid" in active and "usb" in active:
            active.remove("usb")  # the same cable
        return "+".join(active) or self.device.transport

    @property
    def usable(self) -> bool:
        """True only for live percentages: the sole input for trends and alerts."""
        return self.status is Status.OK and self.percent is not None

    def to_dict(self) -> dict:
        data = asdict(self)
        data.update(time=iso(self.ts), state=self.state, connection=self.connection)
        return data


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")
