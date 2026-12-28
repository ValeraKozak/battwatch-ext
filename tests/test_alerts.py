import pytest

from battwatch_ext.alerts import evaluate, thresholds
from battwatch_ext.models import Device, Kind, Reading, Status
from battwatch_ext.storage import Profile, Storage

MOUSE = Device("mac:02:00:00:00:00:01", "Mouse", Kind.MOUSE)
HOUR = 3600


@pytest.fixture
def store():
    with Storage(":memory:") as storage:
        yield storage


def step(store, ts, percent=None, status=Status.OK, profile=Profile(), device=MOUSE, **kw):
    reading = Reading(device, ts, status, "test", percent=percent, **kw)
    store.record([reading])
    return [a.severity for a in evaluate(store, reading, profile, ts)]


def test_critical_peripherals_warn_earlier():
    assert thresholds(Kind.MOUSE, Profile()) == thresholds(Kind.AUDIO, Profile()) == (25, 10)
    assert thresholds(Kind.POWERBANK, Profile()) == (15, 5)
    assert thresholds(Kind.POWERBANK, Profile(critical=True)) == (25, 10)
    assert thresholds(Kind.MOUSE, Profile(critical=False)) == (15, 5)
    assert thresholds(Kind.MOUSE, Profile(low=8)) == (8, 8)
    assert thresholds(Kind.MOUSE, Profile(low=0, critical_level=0)) == (0, 0)


def test_each_severity_is_sent_once(store):
    levels = [30, 25, 24, 20, 11, 10, 9]
    sent = [step(store, i * 600, p) for i, p in enumerate(levels)]
    assert sent == [[], ["low"], [], [], [], ["critical"], []]


def test_flapping_around_threshold_is_quiet(store):
    sent = [step(store, i * 600, p) for i, p in enumerate([25, 26, 25, 27, 25])]
    assert sent == [["low"], [], [], [], []]


def test_alert_returns_after_recharge(store):
    assert step(store, 0, 20) == ["low"]
    assert step(store, 2 * HOUR, 90) == []
    assert step(store, 9 * HOUR, 20) == ["low"]


def test_critical_is_repeated_after_six_hours(store):
    assert step(store, 0, 5) == ["critical"]
    assert step(store, 5 * HOUR, 5) == []
    assert step(store, 6 * HOUR, 4) == ["critical"]


def test_charging_device_is_not_reported(store):
    assert step(store, 0, 5, charging=True) == []
    assert step(store, 600, 5, charging=False) == ["critical"]


@pytest.mark.parametrize("status", [Status.STALE, Status.DISCONNECTED, Status.ERROR, Status.UNSUPPORTED])
def test_non_live_status_neither_raises_nor_resets(store, status):
    assert step(store, 0, 20) == ["low"]
    assert step(store, 600, 100, status) == []
    assert step(store, 1200, 1, status) == []
    assert step(store, 1800, 20) == []


def test_jump_alert_is_rate_limited(store):
    assert step(store, 0, 90) == []
    assert step(store, 60, 50) == ["jump"]
    assert step(store, 120, 30) == []
    assert step(store, 180, 5) == ["critical"]


def test_coarse_level(store):
    pad = Device("xinput:slot0", "Pad", Kind.GAMEPAD)
    sent = [step(store, i, level=level, device=pad) for i, level in enumerate(["full", "low", "low", "empty", "medium", "low"])]
    assert sent == [[], ["low"], [], ["critical"], [], ["low"]]
