"""Adapter contract: a backend yields raw records, the adapter parses them purely."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Protocol

from ..models import Kind, Reading, Stability, Status


class AdapterError(Exception):
    """The source exists but the query failed."""


class AdapterUnavailable(AdapterError):
    """The source cannot be used here (other OS, optional package missing)."""


class Adapter(Protocol):
    name: str

    def read(self, now: float) -> list[Reading]: ...


@dataclass(frozen=True)
class AdapterIssue:
    adapter: str
    message: str
    unavailable: bool = False


def valid_percent(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 <= value <= 100 else None


_NAME_HINTS = (
    (Kind.POWERBANK, ("power bank", "powerbank", "повербанк")),
    (Kind.MOUSE, ("mouse", "миша")),
    (Kind.KEYBOARD, ("keyboard", "клавіатура")),
    (Kind.GAMEPAD, ("gamepad", "controller", "dualsense", "dualshock", "joy-con")),
    (Kind.AUDIO, ("buds", "headset", "headphone", "earphone", "airpods", "speaker")),
)


def kind_from_name(name: str) -> Kind | None:
    lowered = name.lower()
    for kind, hints in _NAME_HINTS:
        if any(hint in lowered for hint in hints):
            return kind
    return None


# Product lines whose names do not say what they are. Scoped by vendor id, because the same
# word means something else elsewhere (NZXT Kraken is a cooler, Razer Kraken a headset).
_VENDOR_LINES = {
    0x1532: (Kind.AUDIO, ("barracuda", "blackshark", "kraken", "hammerhead")),  # Razer
}


def kind_from_vendor(vid: int, name: str) -> Kind | None:
    kind, lines = _VENDOR_LINES.get(vid, (None, ()))
    return kind if any(line in name.lower() for line in lines) else None


# Any connected state outranks STALE: the cache of an offline Bluetooth link says nothing
# about a device that is plugged in by cable.
_ORDER = (Status.OK, Status.ERROR, Status.UNSUPPORTED, Status.STALE, Status.DISCONNECTED)


def _rank(reading: Reading) -> tuple[int, int]:
    detail = 0 if reading.percent is not None else 1 if reading.level is not None else 2
    return _ORDER.index(reading.status), detail if reading.status is Status.OK else 0


def _links(group: list[Reading]) -> dict[str, str]:
    links: dict[str, str] = {}
    for reading in group:
        for transport, status in (reading.links or {reading.device.transport: reading.status.value}).items():
            if transport not in links or _ORDER.index(Status(status)) < _ORDER.index(Status(links[transport])):
                links[transport] = status
    return links if len(links) > 1 else {}


def merge(readings: Iterable[Reading]) -> list[Reading]:
    """One reading per device: the most informative source wins."""
    groups: dict[str, list[Reading]] = {}
    for reading in readings:
        groups.setdefault(reading.device.id, []).append(reading)

    result = []
    for group in groups.values():
        best = min(group, key=_rank)
        devices = [r.device for r in group]
        kind = best.device.kind
        if kind is Kind.OTHER:
            kind = next((d.kind for d in devices if d.kind is not Kind.OTHER), kind)
        levels = {d.stability for d in devices}
        if Stability.EPHEMERAL in levels:
            stability = Stability.EPHEMERAL
        else:
            stability = Stability.STABLE if Stability.STABLE in levels else Stability.LIKELY
        extra = {"links": _links(group)}
        if not best.power:
            extra["power"] = next((r.power for r in group if r.power), {})
        if best.status is Status.OK:
            for name in ("health_percent", "charging", "cycle_count", "temperature_c"):
                if getattr(best, name) is None:
                    extra[name] = next(
                        (getattr(r, name) for r in group
                         if r.status is Status.OK and getattr(r, name) is not None), None)
        result.append(replace(best, device=replace(best.device, kind=kind, stability=stability), **extra))
    return result


def collect(adapters: Iterable[Adapter], now: float) -> tuple[list[Reading], list[AdapterIssue]]:
    """Read every adapter. A failing one is reported and does not affect the others."""
    readings: list[Reading] = []
    issues: list[AdapterIssue] = []
    for adapter in adapters:
        try:
            readings.extend(adapter.read(now))
        except AdapterUnavailable as exc:
            issues.append(AdapterIssue(adapter.name, str(exc), unavailable=True))
        except (AdapterError, OSError) as exc:
            issues.append(AdapterIssue(adapter.name, str(exc)))
    return merge(readings), issues
