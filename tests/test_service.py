from pathlib import Path

import pytest

from battwatch_ext.adapters import PnpAdapter, load_mock
from battwatch_ext.adapters.pnp import PnpNode
from battwatch_ext.models import Kind, Reading, Device, Status, Stability
from battwatch_ext.service import Pace, localize, poll
from battwatch_ext.storage import Profile, Storage

MIXED = Path(__file__).parent / "fixtures" / "mixed.json"
HEADSET = "usb:1234:0001:sn0001"


@pytest.fixture
def store():
    with Storage(":memory:") as storage:
        yield storage


def test_poll_stores_and_alerts_once(store):
    first = poll(load_mock(MIXED), store, 1000)
    second = poll(load_mock(MIXED), store, 1060)
    assert first.online
    assert {a.name for a in first.alerts} == {"LE Mouse", "XInput controller 1"}
    assert second.alerts == []
    assert "Rotating Tag" not in {d.name for d in store.devices()}


def test_poll_without_side_effects(store):
    result = poll(load_mock(MIXED), store, 0, save=False, notify=False)
    assert result.readings and not result.alerts
    assert store.devices() == []


def test_ok_to_stale_transition(store):
    def at(ts, connected):
        node = PnpNode("BTHENUM\\DEV_020000000001\\1", "Buds", 20, connected)
        return poll([PnpAdapter(lambda: [node])], store, ts)

    assert [a.severity for a in at(0, True).alerts] == ["low"]
    offline = [at(ts, False) for ts in (60, 120, 180)]
    assert all(not r.online and not r.alerts and r.readings[0].status is Status.STALE for r in offline)
    # One marker row records when the device went offline; repeats are not stored.
    assert [(r["ts"], r["status"]) for r in store.history()] == [(0, "ok"), (60, "stale")]
    assert at(240, True).alerts == []  # reconnecting does not repeat the alert


def test_user_defined_kind_wins(store):
    poll(load_mock(MIXED), store, 0)
    store.save_profile(HEADSET, Profile(kind="other"))
    kinds = {r.device.id: r.device.kind for r in poll(load_mock(MIXED), store, 1).readings}
    assert kinds[HEADSET] is Kind.OTHER


def test_alias_keeps_alerts_on_one_device(store):
    main = Device("mac:02:00:00:00:00:01", "Tag", Kind.AUDIO)
    rotating = Device("mac:4a:00:00:00:00:01", "Tag", stability=Stability.EPHEMERAL)
    store.add_device(main, 0)
    store.add_alias(rotating.id, main.id)
    [reading] = localize(store, [Reading(rotating, 0, Status.OK, "gatt", percent=5)])
    assert reading.device == main


def test_pace_backs_off_only_while_offline():
    pace = Pace(120, 900)
    assert [pace.next(False) for _ in range(5)] == [120, 240, 480, 900, 900]
    assert pace.next(True) == 120
    assert pace.next(False) == 120
    assert Pace(3600, 900).next(False) == 3600
