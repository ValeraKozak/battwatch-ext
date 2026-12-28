"""One polling step shared by the CLI and the tray."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace

from .adapters import Adapter, AdapterIssue, collect, merge
from .alerts import Alert, evaluate
from .models import Kind, Reading, Status
from .storage import Storage

DEFAULT_INTERVAL = 120.0
MAX_INTERVAL = 900.0


@dataclass(frozen=True)
class PollResult:
    readings: list[Reading]
    issues: list[AdapterIssue]
    alerts: list[Alert]

    @property
    def online(self) -> bool:
        """At least one device currently delivers a live level."""
        return any(r.status is Status.OK for r in self.readings)


def localize(store: Storage, readings: Iterable[Reading]) -> list[Reading]:
    """Apply stored aliases and user-defined device kinds."""
    known = {d.id: d for d in store.devices()}
    result = []
    for reading in readings:
        device = reading.device
        canonical = store.canonical_id(device.id)
        if canonical != device.id and canonical in known:
            # Keep the actual transport: the stored one may belong to the other link.
            device = replace(known[canonical], transport=device.transport)
        if kind := store.profile(device.id).kind:
            device = replace(device, kind=Kind(kind))
        result.append(replace(reading, device=device))
    return merge(result)


def poll(adapters: Iterable[Adapter], store: Storage, now: float, usage_profile: str | None = None,
         save: bool = True, notify: bool = True) -> PollResult:
    raw, issues = collect(adapters, now)
    readings = localize(store, raw)
    if save:
        store.record(readings, usage_profile)
    alerts = []
    if notify:
        for reading in readings:
            alerts.extend(evaluate(store, reading, store.profile(reading.device.id), now))
    return PollResult(readings, issues, alerts)


class Pace:
    """Polling delay: constant while something is online, doubling up to a cap when idle."""

    def __init__(self, interval: float = DEFAULT_INTERVAL, maximum: float = MAX_INTERVAL):
        self.interval = interval
        self.maximum = max(interval, maximum)
        self.delay = interval

    def next(self, online: bool) -> float:
        current = self.interval if online else self.delay
        self.delay = self.interval if online else min(self.maximum, self.delay * 2)
        return current
