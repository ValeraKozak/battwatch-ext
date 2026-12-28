"""Bluetooth LE Battery Service (0x180F).

Layouts follow the Bluetooth SIG GATT Specification Supplement: Battery Level (0x2A19),
Battery Level Status (0x2BED) and Battery Health Status (0x2BE9).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace

from ..identity import bluetooth_id
from ..models import Device, Kind, Reading, Stability, Status
from .base import kind_from_name, valid_percent


@dataclass(frozen=True)
class GattRecord:
    address: str
    name: str = ""
    random_address: bool | None = False  # None: the address type is unknown
    connected: bool = False
    appearance: int = 0
    has_battery_service: bool = False
    levels: list[bytes] = field(default_factory=list)  # one per Battery Service instance
    level_status: bytes | None = None
    health_status: bytes | None = None
    error: str | None = None


def parse_level(data: bytes) -> int:
    if len(data) != 1 or valid_percent(data[0]) is None:
        raise ValueError(f"invalid Battery Level payload: {data.hex() or 'empty'}")
    return data[0]


def parse_level_status(data: bytes) -> tuple[bool | None, int | None]:
    """Return (charging, percent)."""
    if len(data) < 3:
        raise ValueError("Battery Level Status is too short")
    flags, power = data[0], int.from_bytes(data[1:3], "little")
    charging = {0: None, 1: True, 2: False, 3: False}[(power >> 5) & 0b11]
    percent = None
    if flags & 0b10:
        offset = 5 if flags & 0b01 else 3
        percent = parse_level(data[offset : offset + 1])
    return charging, percent


def parse_health_status(data: bytes) -> dict[str, float | int]:
    if not data:
        raise ValueError("Battery Health Status is empty")
    flags, offset = data[0], 1
    result: dict[str, float | int] = {}
    for bit, key, size, signed in (
        (0, "health_percent", 1, False),
        (1, "cycle_count", 2, False),
        (2, "temperature_c", 1, True),
    ):
        if flags >> bit & 1:
            chunk = data[offset : offset + size]
            if len(chunk) != size:
                raise ValueError("Battery Health Status is truncated")
            result[key] = int.from_bytes(chunk, "little", signed=signed)
            offset += size
    if result.get("health_percent", 0) > 100:
        raise ValueError("Battery Health Summary is out of range")
    if result.get("temperature_c") in (127, -128):  # reserved: beyond the measurable range
        del result["temperature_c"]
    return result


def _kind(record: GattRecord) -> Kind:
    if record.appearance in (0x03C1, 0x03C2, 0x03C3, 0x03C4):
        return (Kind.KEYBOARD, Kind.MOUSE, Kind.GAMEPAD, Kind.GAMEPAD)[record.appearance - 0x03C1]
    category = record.appearance >> 6
    if category == 0x01:
        return Kind.PHONE
    if category in (0x21, 0x25):  # audio sink, wearable audio device
        return Kind.AUDIO
    return kind_from_name(record.name) or Kind.OTHER


def parse_record(record: GattRecord, now: float) -> Reading:
    device_id, stability = bluetooth_id(record.address, bool(record.random_address))
    if record.random_address is None:
        stability = Stability.LIKELY
    device = Device(device_id, record.name or record.address, _kind(record), "bt_le", stability)
    base = Reading(device, now, Status.ERROR, "gatt")
    if not record.connected:
        return replace(base, status=Status.DISCONNECTED)
    if record.error:
        return replace(base, detail=f"GATT error: {record.error}")
    if not record.has_battery_service:
        return replace(base, status=Status.UNSUPPORTED, detail="no Battery Service (0x180F)")

    try:
        levels = [parse_level(value) for value in record.levels]
        charging, status_percent = (
            parse_level_status(record.level_status) if record.level_status else (None, None))
    except ValueError as exc:
        return replace(base, detail=str(exc))

    notes, health = None, {}
    if record.health_status:
        try:
            health = parse_health_status(record.health_status)
        except ValueError as exc:  # optional data must not discard a valid level
            notes = str(exc)
    if not levels and status_percent is not None:
        levels = [status_percent]
    if not levels:
        return replace(base, detail="Battery Service has no readable level")
    components = {f"battery_{i}": v for i, v in enumerate(levels, 1)} if len(levels) > 1 else {}
    return replace(base, status=Status.OK, percent=min(levels), charging=charging,
                   components=components, detail=notes, **health)


class GattAdapter:
    name = "gatt"

    def __init__(self, backend: Callable[[], list[GattRecord]]):
        self._backend = backend

    def read(self, now: float) -> list[Reading]:
        return [parse_record(record, now) for record in self._backend()]
