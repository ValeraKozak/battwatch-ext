"""Adapters fed from a JSON fixture. Raw records go through the real parsers."""

from __future__ import annotations

import json
from pathlib import Path

from .base import Adapter, AdapterError, AdapterUnavailable
from .gamepad import GamepadAdapter, PadRecord
from .gatt import GattAdapter, GattRecord
from .hid import HidAdapter, HidRecord, HidValue
from .pnp import PnpAdapter, PnpNode
from .usb import UsbAdapter, UsbBattery, UsbRecord


def _gatt(raw: dict) -> GattRecord:
    data = dict(raw, levels=[bytes.fromhex(v) for v in raw.get("levels", [])])
    for key in ("level_status", "health_status"):
        if data.get(key):
            data[key] = bytes.fromhex(data[key])
    return GattRecord(**data)


def _hid(raw: dict) -> HidRecord:
    return HidRecord(**dict(raw, values=[HidValue(**v) for v in raw.get("values", [])]))


def _usb(raw: dict) -> UsbRecord:
    battery = raw.get("battery")
    return UsbRecord(**dict(raw, battery=UsbBattery(**battery) if battery is not None else None))


_FACTORIES = {
    "pnp": (PnpAdapter, lambda raw: PnpNode(**raw)),
    "gatt": (GattAdapter, _gatt),
    "hid": (HidAdapter, _hid),
    "usb": (UsbAdapter, _usb),
    "gamepad": (GamepadAdapter, lambda raw: PadRecord(**raw)),
}


def load_mock(path: str | Path) -> list[Adapter]:
    """Fixture: {"<adapter>": [records] | {"error": "..."} | {"unavailable": "..."}}."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    unknown = set(data) - set(_FACTORIES)
    if unknown:
        raise ValueError(f"unknown adapters in fixture: {', '.join(sorted(unknown))}")

    def backend(spec, parse):
        def run():
            if isinstance(spec, dict):
                if "unavailable" in spec:
                    raise AdapterUnavailable(spec["unavailable"])
                raise AdapterError(spec["error"])
            return [parse(raw) for raw in spec]
        return run

    return [adapter(backend(data[name], parse))
            for name, (adapter, parse) in _FACTORIES.items() if name in data]
