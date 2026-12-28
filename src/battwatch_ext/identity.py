"""Stable device identifiers.

Preference order: serial number, fixed MAC, OS container id. Rotating (private) BLE
addresses are never turned into a persistent id, because history of one physical
device would silently be split between many ids.
"""

from __future__ import annotations

import re

from .models import Stability

_BAD_SERIALS = {"", "0", "none", "n/a", "default string", "serial", "123456789", "0123456789"}


def normalize_mac(value: str | int) -> str:
    if isinstance(value, int):
        digits = f"{value:012x}"
    else:
        digits = re.sub(r"[^0-9a-fA-F]", "", value).lower()
    if len(digits) != 12:
        raise ValueError(f"not a MAC address: {value!r}")
    return ":".join(digits[i : i + 2] for i in range(0, 12, 2))


def mac_stability(mac: str, random: bool) -> Stability:
    """Classify an address. For random ones the two top bits define the sub-type."""
    if not random:
        return Stability.STABLE
    top = int(normalize_mac(mac)[:2], 16) >> 6
    # 0b11 = static random: fixed at least until power cycle.
    # 0b01 = resolvable private, 0b00 = non-resolvable private: both rotate.
    return Stability.LIKELY if top == 0b11 else Stability.EPHEMERAL


def is_real_serial(serial: str | None) -> bool:
    if serial is None:
        return False
    text = serial.strip().lower()
    return text not in _BAD_SERIALS and len(set(text)) > 1 and text.isprintable()


def bluetooth_id(mac: str | int, random: bool = False) -> tuple[str, Stability]:
    # No transport in the id: a dual-mode device keeps one history for Classic and LE.
    address = normalize_mac(mac)
    return f"mac:{address}", mac_stability(address, random)


def usb_id(
    vid: int, pid: int, serial: str | None = None, container: str | None = None, path: str = ""
) -> tuple[str, Stability]:
    prefix = f"usb:{vid:04x}:{pid:04x}"
    if is_real_serial(serial):
        return f"{prefix}:{serial.strip().lower()}", Stability.STABLE
    if container:
        return f"{prefix}:{container.strip('{}').lower()}", Stability.LIKELY
    return f"{prefix}:{path.lower()}", Stability.EPHEMERAL


def manual_id(name: str) -> str:
    slug = re.sub(r"[^\w]+", "-", name.strip().lower()).strip("-")
    if not slug:
        raise ValueError("device name must contain letters or digits")
    return f"manual:{slug}"
