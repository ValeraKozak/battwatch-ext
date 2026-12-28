import csv
import io
import json
import sqlite3

import pytest

from battwatch_ext.models import Device, Kind, Reading, Stability, Status
from battwatch_ext.storage import (
    DeviceNotFound, Profile, Storage, StorageError, export_csv, export_json)

BUDS = Device("mac:02:00:00:00:00:01", "Demo Buds", Kind.AUDIO, "bt_classic")


def reading(ts, percent=50, status=Status.OK, device=BUDS, **kw):
    return Reading(device, ts, status, "test", percent=percent, **kw)


@pytest.fixture
def store():
    with Storage(":memory:") as storage:
        yield storage


def test_history_round_trip(store):
    store.record([reading(1, 50, charging=False), reading(2, 49)], usage_profile="anc")
    rows = store.history(BUDS.id)
    assert [(r["percent"], r["charging"], r["usage_profile"]) for r in rows] == [
        (50, False, "anc"), (49, None, "anc")]
    assert [r["percent"] for r in store.history(limit=1)] == [49]
    assert [r["percent"] for r in store.history(since=2)] == [49]


def test_unchanged_offline_status_is_stored_once(store):
    offline = [reading(t, 100, Status.STALE) for t in range(5)]
    assert store.record(offline) == 1
    assert store.record([reading(9, 90), reading(10, 100, Status.STALE)]) == 2


def test_ephemeral_device_is_not_stored_until_aliased(store):
    store.add_device(BUDS, 0)
    rotating = Device("mac:4a:00:00:00:00:01", "Demo Buds", stability=Stability.EPHEMERAL)
    assert store.record([reading(1, device=rotating)]) == 0
    store.add_alias(rotating.id, BUDS.id)
    assert store.record([reading(2, device=rotating)]) == 1
    assert store.history(BUDS.id)[0]["ts"] == 2
    assert [d.id for d in store.devices()] == [BUDS.id]
    assert store.devices()[0].stability is Stability.STABLE


def test_alias_moves_existing_history(store):
    old = Device("mac:02:00:00:00:00:02", "Old id")
    store.record([reading(1, device=old), reading(2)])
    store.add_alias(old.id, BUDS.id)
    assert len(store.history(BUDS.id)) == 2
    assert store.find(old.id).id == BUDS.id
    with pytest.raises(StorageError):
        store.add_alias(BUDS.id, BUDS.id)


def test_find_by_name_part_and_ambiguity(store):
    store.add_device(BUDS)
    store.add_device(Device("mac:02:00:00:00:00:02", "Demo Mouse"))
    assert store.find("buds") == BUDS
    with pytest.raises(DeviceNotFound, match="ambiguous"):
        store.find("demo")
    with pytest.raises(DeviceNotFound):
        store.find("nothing")


def test_known_kind_is_not_lost(store):
    store.add_device(BUDS)
    store.add_device(Device(BUDS.id, "Demo Buds", Kind.OTHER))
    assert store.devices()[0].kind is Kind.AUDIO


def test_profile_round_trip(store):
    store.add_device(BUDS)
    assert store.profile(BUDS.id) == Profile()
    store.save_profile(BUDS.id, Profile(rated_wh=37, low=30))
    assert store.profile(BUDS.id).rated_wh == 37


def test_cycle_lifecycle(store):
    store.add_device(BUDS)
    store.start_cycle(BUDS.id, "discharge", 100, 10)
    with pytest.raises(StorageError, match="open cycle"):
        store.start_cycle(BUDS.id, "discharge", 100, 11)
    cycle = store.finish_cycle(BUDS.id, 0, 20, 30.5, 22, "usb_meter")
    assert (cycle.depth, cycle.energy_wh, cycle.energy_source) == (100, 30.5, "usb_meter")
    assert not store.cancel_cycle(BUDS.id)


@pytest.mark.parametrize("percent,ts,energy", [(100, 20, 1), (0, 5, 1), (0, 20, 0), (120, 20, 1)])
def test_cycle_rejects_contradictions(store, percent, ts, energy):
    store.add_device(BUDS)
    store.start_cycle(BUDS.id, "discharge", 90, 10)
    with pytest.raises(StorageError):
        store.finish_cycle(BUDS.id, percent, ts, energy)
    assert store.cycles(BUDS.id)[0].ended is None


def test_alert_claim_is_shared_between_connections(tmp_path):
    with Storage(tmp_path / "h.db") as one, Storage(tmp_path / "h.db") as two:
        assert one.claim_alert("d", "level", 1, 0)
        assert not two.claim_alert("d", "level", 1, 10)
        assert two.claim_alert("d", "level", 2, 10)       # escalation
        assert not one.claim_alert("d", "level", 1, 20)
        assert one.claim_alert("d", "level", 2, 110, 100)  # reminder interval passed


def test_version_1_database_is_migrated(tmp_path):
    path = tmp_path / "h.db"
    with Storage(path) as storage:
        storage.record([reading(1, 70)])
    db = sqlite3.connect(path)
    db.execute("ALTER TABLE readings DROP COLUMN transport")
    db.execute("ALTER TABLE cycles DROP COLUMN energy_source")
    db.execute("INSERT INTO cycles (device_id, direction, started, start_percent) VALUES (?, 'charge', 1, 0)", (BUDS.id,))
    db.execute("PRAGMA user_version = 1")
    db.commit()
    db.close()
    for _ in range(2):  # the second opening must find nothing to migrate
        with Storage(path) as storage:
            assert [(r["percent"], r["transport"]) for r in storage.history()] == [(70, None)]
            assert storage.cycles()[0].energy_source is None
    with Storage(path) as storage:
        storage.record([reading(2, 69)])
        assert storage.history()[-1]["transport"] == "bt_classic"


def test_newer_schema_is_refused(tmp_path):
    path = tmp_path / "h.db"
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version = 99")
    db.close()
    with pytest.raises(StorageError, match="newer"):
        Storage(path)


def test_exports(store):
    evil = Device("mac:02:00:00:00:00:03", "=HYPERLINK(1)")
    store.record([reading(0, 50), reading(1, 40, device=evil)])
    out = io.StringIO()
    export_csv(store.history(), out)
    rows = list(csv.DictReader(io.StringIO(out.getvalue())))
    assert rows[0]["time"] == "1970-01-01T00:00:00+00:00"
    assert rows[1]["name"] == "'=HYPERLINK(1)"
    out = io.StringIO()
    export_json(store.history(), out)
    assert json.loads(out.getvalue())[1]["name"] == "=HYPERLINK(1)"
