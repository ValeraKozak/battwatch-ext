import json

import pytest

from battwatch_ext.meter import read_cycles
from battwatch_ext.models import Device
from battwatch_ext.storage import Storage, StorageError

GOOD = {"started": "2026-11-01T10:00:00+00:00", "ended": "2026-11-01T15:00:00+00:00", "wh": 16}


def write(tmp_path, rows):
    path = tmp_path / "cycles.json"
    path.write_text(json.dumps(rows), encoding="utf-8")
    return path


def test_json_defaults_to_a_full_metered_discharge(tmp_path):
    [cycle] = read_cycles(write(tmp_path, [GOOD]))
    assert (cycle.direction, cycle.start_percent, cycle.end_percent) == ("discharge", 100, 0)
    assert (cycle.energy_wh, cycle.energy_source) == (16, "usb_meter")


def test_comma_separated_csv_with_bom(tmp_path):
    path = tmp_path / "c.csv"
    path.write_text("Started,Ended,mAh,Volts\n2026-11-01T10:00,2026-11-01T15:00,5000,5.0\n", encoding="utf-8-sig")
    assert read_cycles(path, "manual")[0].energy_wh == 25


@pytest.mark.parametrize("change,message", [
    ({"wh": None}, "either wh or mah"),
    ({"mah": 5000}, "either wh or mah"),
    ({"wh": None, "mah": 5000}, "needs volts"),
    ({"wh": "lots"}, "not a number"),
    ({"wh": "nan"}, "finite"),
    ({"wh": -1}, "positive"),
    ({"started": "yesterday"}, "ISO 8601"),
    ({"ended": None}, "missing"),
    ({"ended": "2026-10-01T10:00:00+00:00"}, "after it starts"),
    ({"ended": "2999-01-01T10:00:00+00:00"}, "future"),
    ({"end_percent": 100}, "contradicts"),
    ({"source": "guess"}, "energy source"),
    ({"watts": 5}, "unknown columns"),
])
def test_bad_record_is_named(tmp_path, change, message):
    with pytest.raises(StorageError, match=message) as error:
        read_cycles(write(tmp_path, [GOOD, {**GOOD, **change}]))
    assert "record 2" in str(error.value)


@pytest.mark.parametrize("content", [[], {}, [1]])
def test_wrong_shape(tmp_path, content):
    with pytest.raises(StorageError):
        read_cycles(write(tmp_path, content))


def test_import_is_repeatable(tmp_path):
    cycles = read_cycles(write(tmp_path, [GOOD]))
    with Storage(":memory:") as store:
        store.add_device(Device("manual:bank", "Bank"))
        assert store.import_cycles("manual:bank", cycles) == 1
        assert store.import_cycles("manual:bank", cycles) == 0
