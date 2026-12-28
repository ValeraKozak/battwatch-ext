"""Data sources. `default_adapters` wires the real Windows backends lazily."""

from __future__ import annotations

import sys

from .base import Adapter, AdapterError, AdapterIssue, AdapterUnavailable, collect, merge
from .gamepad import GamepadAdapter
from .gatt import GattAdapter
from .hid import HidAdapter
from .mock import load_mock
from .pnp import PnpAdapter
from .usb import UsbAdapter

__all__ = ["Adapter", "AdapterError", "AdapterIssue", "AdapterUnavailable",
           "collect", "default_adapters", "load_mock", "merge"]


def _win32(function: str):
    def run():
        if sys.platform != "win32":
            raise AdapterUnavailable("only Windows is supported")
        from . import win32
        return getattr(win32, function)()
    return run


def _gatt():
    if sys.platform != "win32":
        raise AdapterUnavailable("only Windows is supported")
    from . import winrt_backend
    return winrt_backend.gatt_records()


def _gamepads():
    if sys.platform != "win32":
        raise AdapterUnavailable("only Windows is supported")
    from . import win32, winrt_backend
    try:
        pads = winrt_backend.gamepad_records()
    except AdapterUnavailable:
        pads = []
    return pads or win32.xinput_records()


def default_adapters() -> list[Adapter]:
    return [PnpAdapter(_win32("bluetooth_nodes")), GattAdapter(_gatt),
            HidAdapter(_win32("hid_records")), UsbAdapter(_win32("usb_records")),
            GamepadAdapter(_gamepads)]
