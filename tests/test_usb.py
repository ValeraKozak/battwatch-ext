from pathlib import Path

import pytest

from battwatch_ext.adapters import collect, load_mock
from battwatch_ext.adapters.usb import UsbBattery, UsbRecord, parse_usb
from battwatch_ext.models import Kind, Stability, Status
from battwatch_ext.service import poll
from battwatch_ext.storage import Storage

FIXTURE = Path(__file__).parent / "fixtures" / "usb.json"
BT, USB = "mac:02:00:00:00:00:11", "usb:1234:0010:sn10"


@pytest.fixture
def seen():
    readings, issues = collect(load_mock(FIXTURE), 0)
    assert issues == []
    return {r.device.name: r for r in readings}


def test_only_external_whole_devices_are_listed(seen):
    assert not {"Built-in reader", "Hub", "Function of a composite device"} & set(seen)


def test_plain_power_bank_has_no_invented_level(seen):
    bank = seen["Demo Power Bank"]
    assert (bank.status, bank.percent, bank.charging) == (Status.UNSUPPORTED, None, None)
    assert bank.device.kind is Kind.POWERBANK
    assert "meter" in bank.detail
    assert bank.power == {"declared_max_ma": 100}


def test_real_battery_interface(seen):
    bank = seen["Smart Power Bank"]
    assert (bank.state, bank.percent, bank.full_mwh, bank.design_mwh, bank.cycle_count) == (
        "charging", 50, 90000, 100000, 12)


def test_charging_flag_without_level(seen):
    flag = seen["Charge flag only"]
    assert (flag.status, flag.state, flag.percent, flag.usable) == (Status.OK, "charging", None, False)


@pytest.mark.parametrize("name,status,text", [
    ("Silent battery", Status.UNSUPPORTED, "no data"),
    ("Locked battery", Status.ERROR, "access denied"),
    ("Unknown USB Device (Device Descriptor Request Failed)", Status.ERROR, "code 43"),
    ("Driverless", Status.UNSUPPORTED, "no driver"),
])
def test_problem_states(seen, name, status, text):
    assert seen[name].status is status and text in seen[name].detail


def test_failed_device_is_not_stored(seen):
    assert seen["Unknown USB Device (Device Descriptor Request Failed)"].device.stability is Stability.EPHEMERAL


@pytest.mark.parametrize("battery,percent", [
    (UsbBattery(80, 100), 80), (UsbBattery(None, 100, charging=False), None), (UsbBattery(50, 0, charging=False), None),
    (UsbBattery(300, 100, charging=False), None),  # contradictory answer
])
def test_level_needs_consistent_capacities(battery, percent):
    reading = parse_usb(UsbRecord("USB\\VID_1234&PID_0001\\S1", "X", battery=battery), 0)
    assert (reading.percent, reading.full_mwh, reading.state) == (percent, None, "ok")


def test_hid_and_usb_views_are_one_device(seen):
    dongle = seen["Demo Dongle Mouse"]
    assert (dongle.source, dongle.connection) == ("hid", "usb_hid")
    assert dongle.power == {"declared_max_ma": 100}


def test_stale_bluetooth_cache_does_not_leak_into_wired_state():
    with Storage(":memory:") as store:
        poll(load_mock(FIXTURE), store, 0)
        store.add_alias(USB, BT)
        result = poll(load_mock(FIXTURE), store, 60)
        [headset] = [r for r in result.readings if r.device.id == BT]
        assert (headset.status, headset.percent, headset.source) == (Status.UNSUPPORTED, None, "usb")
        assert headset.links == {"bt_classic": "stale", "usb": "unsupported"}
        assert (headset.device.transport, headset.connection) == ("usb", "usb")
        last = store.history(BT)[-1]
        assert (last["status"], last["percent"], last["transport"]) == ("unsupported", None, "usb")

        unplugged = [a for a in load_mock(FIXTURE) if a.name != "usb"]
        [headset] = [r for r in poll(unplugged, store, 120).readings if r.device.id == BT]
        assert (headset.status, headset.percent, headset.connection) == (Status.STALE, 100, "bt_classic")


def test_tray_shows_transport():
    pytest.importorskip("pystray")
    from battwatch_ext.tray import summary
    with Storage(":memory:") as store:
        poll(load_mock(FIXTURE), store, 0)
        store.add_alias(USB, BT)
        tooltip, lines, level = summary(poll(load_mock(FIXTURE), store, 60))
    assert "Demo Headset BT: connected, level unknown (USB)" in lines
    assert "Smart Power Bank: 50%, charging (USB)" in lines
    assert "Charge flag only: level unknown, charging (USB)" in lines
    assert (tooltip, level) == ("Smart Power Bank: 50%", 50)
