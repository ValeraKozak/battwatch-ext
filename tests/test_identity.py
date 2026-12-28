import pytest

from battwatch_ext.identity import (
    bluetooth_id, is_real_serial, mac_stability, manual_id, normalize_mac, usb_id,
)
from battwatch_ext.models import Stability


@pytest.mark.parametrize("raw", ["AA:BB:CC:00:11:22", "aa-bb-cc-00-11-22", "AABBCC001122", 0xAABBCC001122])
def test_normalize_mac(raw):
    assert normalize_mac(raw) == "aa:bb:cc:00:11:22"


def test_normalize_mac_rejects_garbage():
    with pytest.raises(ValueError):
        normalize_mac("12:34")


@pytest.mark.parametrize("mac,random,expected", [
    ("4a:00:00:00:00:01", False, Stability.STABLE),
    ("c0:00:00:00:00:01", True, Stability.LIKELY),     # static random
    ("4a:00:00:00:00:01", True, Stability.EPHEMERAL),  # resolvable private
    ("0a:00:00:00:00:01", True, Stability.EPHEMERAL),  # non-resolvable private
])
def test_random_mac_classes(mac, random, expected):
    assert mac_stability(mac, random) is expected


def test_classic_and_le_share_an_id():
    assert bluetooth_id("AABBCC001122")[0] == bluetooth_id(0xAABBCC001122)[0]


def test_usb_id_prefers_serial_then_container_then_path():
    assert usb_id(1, 2, "SN42", "{C}", "p") == ("usb:0001:0002:sn42", Stability.STABLE)
    assert usb_id(1, 2, "0000", "{C}", "p") == ("usb:0001:0002:c", Stability.LIKELY)
    assert usb_id(1, 2, None, None, "p")[1] is Stability.EPHEMERAL


def test_placeholder_serials():
    assert not is_real_serial("00000000")
    assert not is_real_serial(None)
    assert is_real_serial("A1B2")


def test_manual_id():
    assert manual_id(" Anker 737! ") == "manual:anker-737"
    with pytest.raises(ValueError):
        manual_id("!!!")
