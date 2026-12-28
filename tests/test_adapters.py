from dataclasses import replace
from pathlib import Path

import pytest

from battwatch_ext.adapters import collect, load_mock
from battwatch_ext.adapters.base import merge
from battwatch_ext.adapters.gamepad import PadRecord, parse_pad
from battwatch_ext.adapters.gatt import (
    GattRecord, parse_health_status, parse_level, parse_level_status, parse_record)
from battwatch_ext.adapters.hid import HidRecord, HidValue, parse_records
from battwatch_ext.adapters.pnp import PnpNode, parse_nodes
from battwatch_ext.models import Device, Kind, Reading, Stability, Status

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def mixed():
    readings, issues = collect(load_mock(FIXTURES / "mixed.json"), 0)
    assert issues == []
    return {r.device.name: r for r in readings}


# --- PnP ---

def test_pnp_live_value_comes_from_the_service_node(mixed):
    buds = mixed["Demo Buds"]
    assert (buds.status, buds.percent, buds.device.kind) == (Status.OK, 70, Kind.AUDIO)


def test_pnp_cached_value_of_offline_device_is_stale(mixed):
    buds = mixed["Offline Buds"]
    assert (buds.status, buds.percent, buds.usable) == (Status.STALE, 100, False)


def test_pnp_offline_phone_without_value(mixed):
    assert mixed["Demo Phone"].status is Status.DISCONNECTED
    assert mixed["Demo Phone"].device.kind is Kind.PHONE


@pytest.mark.parametrize("battery,status", [(None, Status.UNSUPPORTED), (255, Status.ERROR), (0, Status.OK)])
def test_pnp_connected_edge_values(battery, status):
    node = PnpNode("BTHENUM\\DEV_020000000009\\1", "X", battery, True)
    assert parse_nodes([node], 0)[0].status is status


def test_pnp_le_only_address_is_not_claimed_stable():
    reading = parse_nodes([PnpNode("BTHLE\\DEV_020000000009\\1", "X", 5, True)], 0)[0]
    assert reading.device.stability is Stability.LIKELY


# --- GATT ---

def test_gatt_level_and_reported_health(mixed):
    mouse = mixed["LE Mouse"]
    assert (mouse.percent, mouse.health_percent, mouse.cycle_count) == (9, 91, 300)
    assert mouse.device.kind is Kind.MOUSE


def test_gatt_error_unsupported_disconnected(mixed):
    assert mixed["LE Keyboard"].status is Status.ERROR
    assert "0x0e" in mixed["LE Keyboard"].detail
    assert mixed["LE Beacon"].status is Status.UNSUPPORTED
    assert mixed["LE Pen"].status is Status.DISCONNECTED


def test_gatt_rotating_address_is_ephemeral(mixed):
    assert mixed["Rotating Tag"].device.stability is Stability.EPHEMERAL


@pytest.mark.parametrize("payload", [b"", b"\x65", b"\xff", b"\x10\x20"])
def test_gatt_invalid_level(payload):
    with pytest.raises(ValueError):
        parse_level(payload)


@pytest.mark.parametrize("payload,expected", [
    ("002100", (True, None)),       # battery present, charging
    ("024100" + "50", (False, 80)),  # discharging, level included
    ("03610001012a", (False, 42)),   # identifier shifts the level field
    ("000100", (None, None)),
])
def test_gatt_level_status(payload, expected):
    assert parse_level_status(bytes.fromhex(payload)) == expected


def test_gatt_health_fields_and_limits():
    assert parse_health_status(bytes.fromhex("0750e803f6")) == {
        "health_percent": 80, "cycle_count": 1000, "temperature_c": -10}
    assert "temperature_c" not in parse_health_status(bytes.fromhex("047f"))
    for bad in ("", "0165", "0201"):
        with pytest.raises(ValueError):
            parse_health_status(bytes.fromhex(bad))


def test_gatt_bad_optional_health_keeps_the_level():
    record = GattRecord("020000000001", connected=True, has_battery_service=True,
                        levels=[b"\x32"], health_status=b"\x01")
    reading = parse_record(record, 0)
    assert (reading.status, reading.percent, reading.health_percent) == (Status.OK, 50, None)
    assert "truncated" in reading.detail


def test_gatt_several_batteries_use_the_lowest():
    record = GattRecord("020000000001", connected=True, has_battery_service=True, levels=[b"\x32", b"\x14"])
    reading = parse_record(record, 0)
    assert reading.percent == 20
    assert reading.components == {"battery_1": 50, "battery_2": 20}


def test_gatt_unknown_address_type_is_not_claimed_stable():
    reading = parse_record(GattRecord("020000000001", random_address=None), 0)
    assert (reading.status, reading.device.stability) == (Status.DISCONNECTED, Stability.LIKELY)


def test_gatt_service_without_level_is_an_error():
    record = GattRecord("020000000001", connected=True, has_battery_service=True)
    assert parse_record(record, 0).status is Status.ERROR


# --- HID ---

def test_hid_standard_usages(mixed):
    ball = mixed["Smart Trackball"]
    assert (ball.percent, ball.health_percent, ball.device.kind) == (55, 90.0, Kind.MOUSE)


def test_hid_vendor_dongle_is_unsupported(mixed):
    headset = mixed["Wireless Headset"]
    assert headset.status is Status.UNSUPPORTED
    assert "vendor-specific" in headset.detail


@pytest.mark.parametrize("vid,name,expected", [
    ("1532", "Razer Barracuda X 2.4", Kind.AUDIO),
    ("1532", "Razer Viper", Kind.OTHER),
    ("1532", "Razer Kraken Mouse", Kind.MOUSE),  # an explicit word wins
    ("1e71", "NZXT Kraken X", Kind.OTHER),       # same word, another vendor
])
def test_hid_vendor_product_lines(vid, name, expected):
    record = HidRecord(rf"\\?\hid#vid_{vid}&pid_0001#1#{{g}}", name, "SN1", usage_page=0xFF00)
    assert parse_records([record], 0)[0].device.kind is expected


def _hid(values, path=r"\\?\hid#vid_1234&pid_0001#1#{g}"):
    return parse_records([HidRecord(path, "Dev", "SN1", values=values)], 0)[0]


def test_hid_strength_is_scaled_by_logical_range():
    assert _hid([HidValue(0x06, 0x20, 2, 0, 4)]).percent == 50
    assert _hid([HidValue(0x06, 0x20, 9, 0, 4)]).status is Status.ERROR


def test_hid_unreadable_report_and_percent_unit_capacity():
    assert _hid([HidValue(0x85, 0x64, None)]).status is Status.ERROR
    reading = _hid([HidValue(0x85, 0x64, 80), HidValue(0x85, 0x67, 100), HidValue(0x85, 0x83, 100)])
    assert reading.health_percent is None


def test_hid_over_bluetooth_shares_the_mac_id():
    path = r"\\?\hid#{00001812-0000-1000-8000-00805f9b34fb}_dev_vid&020001_pid&0001_rev&0001_020000000004&col01#1#{g}"
    assert _hid([], path).device.id == "mac:02:00:00:00:00:04"


# --- gamepads ---

def test_gamepad_battery_report(mixed):
    assert mixed["Demo Pad"].percent == 50
    assert mixed["Demo Pad"].design_mwh == 3200


def test_xinput_is_coarse_and_ephemeral(mixed):
    pad = mixed["XInput controller 1"]
    assert (pad.level, pad.percent) == ("low", None)
    assert pad.device.stability is Stability.EPHEMERAL


@pytest.mark.parametrize("record,status", [
    (PadRecord("xinput", "0", xinput_type=1, xinput_level=3), Status.UNSUPPORTED),
    (PadRecord("xinput", "0", xinput_type=255, xinput_level=0), Status.UNSUPPORTED),
    (PadRecord("wgi", "a"), Status.UNSUPPORTED),
    (PadRecord("wgi", "a", remaining_mwh=5, full_mwh=0), Status.UNSUPPORTED),
    (PadRecord("wgi", "a", error="gone"), Status.ERROR),
])
def test_gamepad_without_usable_battery(record, status):
    assert parse_pad(record, 0).status is status


# --- collection ---

def test_failing_adapters_do_not_stop_others():
    readings, issues = collect(load_mock(FIXTURES / "failures.json"), 0)
    assert [(i.adapter, i.unavailable) for i in issues] == [("pnp", False), ("gatt", True)]
    assert [(r.device.name, r.status) for r in readings] == [("Locked Mouse", Status.ERROR)]


def test_merge_prefers_live_value_and_known_kind():
    device = Device("mac:x", "X", Kind.OTHER)
    live = Reading(device, 0, Status.OK, "gatt", percent=40)
    cached = Reading(replace(device, kind=Kind.AUDIO), 0, Status.STALE, "pnp", percent=100)
    [merged] = merge([cached, live])
    assert (merged.percent, merged.source, merged.device.kind) == (40, "gatt", Kind.AUDIO)


def test_unknown_fixture_section(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text('{"nfc": []}')
    with pytest.raises(ValueError):
        load_mock(path)
