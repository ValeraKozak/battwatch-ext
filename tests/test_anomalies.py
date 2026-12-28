from battwatch_ext.anomalies import detect
from helpers import discharge, row


def kinds(rows):
    return [a.kind for a in detect(rows)]


def test_sudden_drop():
    [found] = detect([row(0, 41), row(60, 40), row(120, 5), row(180, 5)])
    assert (found.kind, found.before, found.after, found.seconds) == ("sudden_drop", 40, 5, 60)


def test_drop_to_zero_and_back_is_one_glitch():
    assert kinds([row(0, 80), row(60, 0), row(120, 79), row(180, 79)]) == ["glitch"]


def test_recovery_by_charging_is_not_a_glitch():
    assert kinds([row(0, 40), row(60, 5), row(120, 35, charging=True)]) == ["sudden_drop"]


def test_reset_to_full():
    assert kinds([row(0, 12), row(60, 100)]) == ["unexplained_rise"]
    assert kinds([row(0, 12), row(60, 100, charging=True)]) == []


def test_normal_discharge_and_long_gaps():
    assert kinds(discharge(0, 5)) == []
    assert kinds([row(0, 90), row(7200, 20)]) == []


def test_offline_cached_values_are_ignored():
    assert kinds([row(0, 40), row(30, 100, status="stale"), row(60, 40)]) == []


def test_one_coarse_step_is_normal():
    assert kinds([row(0, 100), row(60, 75), row(3600, 50), row(7200, 25)]) == []
    assert kinds([row(0, 100), row(3600, 75), row(3660, 25)]) == ["sudden_drop"]


def test_switching_transport_is_not_a_jump():
    rows = [row(0, 90, transport="bt_classic"), row(60, 40, transport="usb_hid"), row(120, 10, transport="usb_hid")]
    assert [(a.before, a.after) for a in detect(rows)] == [(40, 10)]


def test_empty_history():
    assert detect([]) == []
    assert detect([row(0, 50)]) == []
