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


def _rank(reading: Reading) -> int:
    if reading.status is Status.OK:
        return 0 if reading.percent is not None else 1
    order = (Status.ERROR, Status.STALE, Status.UNSUPPORTED, Status.DISCONNECTED)
    return 2 + order.index(reading.status)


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
        extra = {}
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
