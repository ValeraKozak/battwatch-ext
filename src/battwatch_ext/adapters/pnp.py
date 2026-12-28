"""Paired Bluetooth devices as seen by the Windows PnP tree (Classic and LE).

Windows stores the battery level that a headset sends over the Hands-Free profile, and
keeps it after the headset goes offline. Such a value is reported as STALE.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace

from ..identity import bluetooth_id
from ..models import Device, Kind, Reading, Stability, Status
from .base import kind_from_name, valid_percent


@dataclass(frozen=True)
class PnpNode:
    instance_id: str
    name: str = ""
    battery: int | None = None
    connected: bool | None = None


_ROOT = re.compile(r"^(BTHENUM|BTHLE)\\DEV_([0-9A-F]{12})\\", re.I)
_SERVICE_MAC = re.compile(r"[&_]([0-9A-F]{12})(?:_C[0-9A-F]{8}|\\)", re.I)
_SERVICE = re.compile(r"\\\{([0-9A-F]{8})-", re.I)
_PHONE_SERVICES = {"0000111f", "00001112", "0000112f", "00001132"}  # audio gateway, PBAP, MAP
_AUDIO_SERVICES = {"0000111e", "0000110b", "00001108"}  # hands-free unit, audio sink, headset


def _guess_kind(name: str, services: set[str]) -> Kind:
    if services & _PHONE_SERVICES:
        return Kind.PHONE
    if services & _AUDIO_SERVICES:
        return Kind.AUDIO
    return kind_from_name(name) or Kind.OTHER


def parse_nodes(nodes: list[PnpNode], now: float) -> list[Reading]:
    roots: dict[str, list[tuple[str, PnpNode]]] = {}
    children: dict[str, list[PnpNode]] = {}
    for node in nodes:
        if match := _ROOT.match(node.instance_id):
            roots.setdefault(match[2].lower(), []).append((match[1].upper(), node))
        elif match := _SERVICE_MAC.search(node.instance_id):
            children.setdefault(match[1].lower(), []).append(node)

    readings = []
    for mac, entries in roots.items():
        own = [node for _, node in entries]
        related = own + children.get(mac, [])
        classic = any(bus == "BTHENUM" for bus, _ in entries)
        services = {m[1].lower() for n in related if (m := _SERVICE.search(n.instance_id))}
        name = next((n.name for n in own if n.name), mac)
        device_id, stability = bluetooth_id(mac)
        if not classic:
            # The PnP tree does not say whether an LE address is public or random.
            stability = Stability.LIKELY
        device = Device(device_id, name, _guess_kind(name, services),
                        "bt_classic" if classic else "bt_le", stability)

        connected = any(n.connected for n in own)
        raw = [n.battery for n in related if n.battery is not None]
        percents = [p for p in map(valid_percent, raw) if p is not None]
        base = Reading(device, now, Status.UNSUPPORTED, "pnp")
        if percents:
            status = Status.OK if connected else Status.STALE
            detail = None if connected else "value cached by Windows, device is offline"
            readings.append(replace(base, status=status, percent=min(percents), detail=detail))
        elif raw:
            readings.append(replace(base, status=Status.ERROR, detail=f"invalid battery value {raw[0]}"))
        elif connected:
            readings.append(replace(base, detail="device does not report battery to Windows"))
        else:
            readings.append(replace(base, status=Status.DISCONNECTED))
    return readings


class PnpAdapter:
    name = "pnp"

    def __init__(self, backend: Callable[[], list[PnpNode]]):
        self._backend = backend

    def read(self, now: float) -> list[Reading]:
        return parse_nodes(self._backend(), now)
