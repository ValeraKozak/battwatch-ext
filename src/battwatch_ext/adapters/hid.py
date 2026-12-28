"""USB HID devices that expose standard battery usages in their report descriptor.

Many wireless dongles report the charge only through an undocumented vendor protocol.
Those are listed as unsupported: no vendor command is guessed or sent.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from ..identity import bluetooth_id, usb_id
from ..models import Device, Kind, Reading, Status
from .base import kind_from_name, valid_percent

RELATIVE_CHARGE = (0x85, 0x64)
ABSOLUTE_CHARGE = (0x85, 0x65)
FULL_CAPACITY = (0x85, 0x67)
DESIGN_CAPACITY = (0x85, 0x83)
CYCLE_COUNT = (0x85, 0x6B)
BATTERY_STRENGTH = (0x06, 0x20)
BATTERY_USAGES = frozenset({RELATIVE_CHARGE, ABSOLUTE_CHARGE, FULL_CAPACITY,
                            DESIGN_CAPACITY, CYCLE_COUNT, BATTERY_STRENGTH})


@dataclass(frozen=True)
class HidValue:
    page: int
    usage: int
    value: int | None  # None: the report could not be read
    logical_min: int = 0
    logical_max: int = 100


@dataclass(frozen=True)
class HidRecord:
    path: str
    product: str = ""
    serial: str | None = None
    container: str | None = None
    usage_page: int = 0
    usage: int = 0
    values: list[HidValue] = field(default_factory=list)
    error: str | None = None


_VID_PID = re.compile(r"vid_([0-9a-f]{4})&pid_([0-9a-f]{4})", re.I)
_BT_MAC = re.compile(r"\{0000(?:1812|1124)-[^}]+\}.*?_([0-9a-f]{12})[#&]", re.I)
_USAGE_KIND = {(1, 2): Kind.MOUSE, (1, 4): Kind.GAMEPAD, (1, 5): Kind.GAMEPAD, (1, 6): Kind.KEYBOARD}

# Product lines whose names do not say what they are. Scoped by vendor id, because the same
# word means something else elsewhere (NZXT Kraken is a cooler, Razer Kraken a headset).
_VENDOR_LINES = {
    0x1532: (Kind.AUDIO, ("barracuda", "blackshark", "kraken", "hammerhead")),  # Razer
}


def _kind_from_vendor(path: str, name: str) -> Kind | None:
    match = _VID_PID.search(path)
    kind, lines = _VENDOR_LINES.get(int(match[1], 16), (None, ())) if match else (None, ())
    return kind if any(line in name.lower() for line in lines) else None


def _identify(record: HidRecord):
    if match := _BT_MAC.search(record.path):
        return (*bluetooth_id(match[1]), "bt_hid")
    if match := _VID_PID.search(record.path):
        vid, pid = int(match[1], 16), int(match[2], 16)
        return (*usb_id(vid, pid, record.serial, record.container, record.path), "usb_hid")
    return None  # built-in I2C/SPI devices are not external


def _percent(values: dict[tuple[int, int], HidValue]) -> int | None:
    for key in (RELATIVE_CHARGE, ABSOLUTE_CHARGE):
        if (item := values.get(key)) and valid_percent(item.value) is not None:
            return item.value
    item = values.get(BATTERY_STRENGTH)
    if item and item.value is not None and item.logical_min <= item.value <= item.logical_max:
        span = item.logical_max - item.logical_min
        return round(100 * (item.value - item.logical_min) / span) if span > 0 else None
    return None


def _health(values: dict[tuple[int, int], HidValue]) -> float | None:
    full, design = values.get(FULL_CAPACITY), values.get(DESIGN_CAPACITY)
    # A design capacity of 100 or less means the unit is percent, not real capacity.
    if not full or not design or not full.value or not design.value or design.value <= 100:
        return None
    ratio = 100 * full.value / design.value
    return round(ratio, 1) if ratio <= 120 else None


def parse_records(records: list[HidRecord], now: float) -> list[Reading]:
    groups: dict[str, tuple] = {}
    for record in records:
        if identity := _identify(record):
            groups.setdefault(identity[0], (identity, []))[1].append(record)

    readings = []
    for (device_id, stability, transport), group in groups.values():
        name = next((r.product for r in group if r.product), device_id)
        usages = {(r.usage_page, r.usage) for r in group}
        kind = kind_from_name(name) or _kind_from_vendor(group[0].path, name) or next(
            (k for u, k in _USAGE_KIND.items() if u in usages), Kind.OTHER)
        base = Reading(Device(device_id, name, kind, transport, stability), now, Status.ERROR, "hid")
        values = {(v.page, v.usage): v for r in group for v in r.values}
        errors = [r.error for r in group if r.error]
        percent = _percent(values)
        if percent is not None:
            cycles = values.get(CYCLE_COUNT)
            readings.append(replace(base, status=Status.OK, percent=percent,
                                    health_percent=_health(values),
                                    cycle_count=cycles.value if cycles else None))
        elif values:
            readings.append(replace(base, detail=errors[0] if errors else "battery report has no valid value"))
        elif errors and len(errors) == len(group):
            readings.append(replace(base, detail=errors[0]))
        else:
            vendor = any(page >= 0xFF00 for page, _ in usages)
            readings.append(replace(base, status=Status.UNSUPPORTED, detail=(
                "no standard battery usage; vendor-specific interface present" if vendor
                else "no standard battery usage")))
    return readings


class HidAdapter:
    name = "hid"

    def __init__(self, backend: Callable[[], list[HidRecord]]):
        self._backend = backend

    def read(self, now: float) -> list[Reading]:
        return parse_records(self._backend(), now)
