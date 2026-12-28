import pytest

from battwatch_ext.storage import Cycle, Profile
from battwatch_ext.wear import assess, discharge_sessions, from_capacity, from_runtime, reported
from helpers import discharge, row

DAY = 86400


def cycle(energy, start=100, end=0, direction="discharge", temp=22.0, n=1, source="usb_meter"):
    return Cycle(n, "d", direction, n * DAY, start, n * DAY + 9000, end, energy, temp, None, source)


def test_percent_alone_is_never_wear():
    for rows in ([], [row(0, 5)], [row(i * 60, 100 - i) for i in range(90)]):
        result = assess(rows, [], Profile())
        assert (result.status, result.confidence) == ("unavailable", "none")
        assert result.wear_reported is result.wear_estimated is None
        assert len(result.reasons) == 3


# --- reported ---

def test_reported_capacity():
    wear = reported([row(i * DAY, 50, full_mwh=2400, design_mwh=3000) for i in range(3)])
    assert (wear.percent, wear.confidence, wear.method) == (20, "high", "reported_capacity")
    assert wear.low is None


def test_reported_capacity_repeated_within_a_day_is_not_high():
    rows = [row(i * 60, 50, full_mwh=2400, design_mwh=3000) for i in range(100)]
    assert reported(rows).confidence == "medium"


def test_reported_index_is_capped_at_medium():
    wear = reported([row(i, 50, health_percent=91, source="gatt") for i in range(5)])
    assert (wear.percent, wear.confidence, wear.method) == (9, "medium", "reported_health_index")


def test_reported_placeholder_and_noise_have_low_confidence():
    assert reported([row(i, 50, full_mwh=3000, design_mwh=3000) for i in range(3)]).confidence == "low"
    noisy = [row(i, 50, health_percent=h) for i, h in enumerate((90, 60, 85))]
    assert reported(noisy).confidence == "low"


def test_reported_ignores_offline_rows():
    assert reported([row(0, 50, status="stale", health_percent=80)]) is None


def test_reported_and_estimated_stay_separate():
    result = assess([row(0, 50, health_percent=95)], [cycle(16)], Profile(rated_output_wh=20))
    assert result.status == "wear_reported"
    assert (result.wear_reported.percent, result.wear_estimated.percent) == (5, 20)


# --- delivered energy ---

def test_capacity_with_rated_output():
    wear, reason = from_capacity([cycle(16, n=i) for i in (1, 2, 3)], Profile(rated_output_wh=20))
    assert reason is None
    assert (wear.percent, wear.low, wear.high, wear.confidence) == (20, 16, 24, "high")


def test_capacity_with_assumed_efficiency_is_wider_and_not_high():
    wear, _ = from_capacity([cycle(25.75, n=i) for i in (1, 2, 3)], Profile(rated_wh=37))
    assert wear.low < wear.percent < wear.high
    assert wear.high - wear.low > 15
    assert wear.confidence == "medium"


@pytest.mark.parametrize("source", ["manual", None])
def test_only_metered_energy_allows_high_confidence(source):
    cycles = [cycle(16, n=1), cycle(16, n=2), cycle(16, n=3, source=source)]
    wear, _ = from_capacity(cycles, Profile(rated_output_wh=20))
    assert (wear.percent, wear.confidence) == (20, "medium")
    assert "energy source: usb_meter in 2 of 3 cycles" in wear.notes


def test_single_cycle_is_low_confidence():
    assert from_capacity([cycle(16)], Profile(rated_output_wh=20))[0].confidence == "low"


@pytest.mark.parametrize("bad", [
    cycle(8, 100, 50),                 # shallow
    cycle(25, 0, 100, "charge"),       # includes charging losses
    cycle(16, temp=-5.0),
    cycle(None),
    Cycle(1, "d", "discharge", 0, 100),  # still open
])
def test_unusable_cycles(bad):
    wear, reason = from_capacity([bad], Profile(rated_output_wh=20))
    assert wear is None and reason


def test_capacity_needs_a_rating():
    assert "not set" in from_capacity([cycle(16)], Profile())[1]


def test_energy_above_rating_is_flagged_not_negative():
    wear, _ = from_capacity([cycle(30, n=i) for i in (1, 2, 3)], Profile(rated_output_wh=20))
    assert (wear.percent, wear.confidence) == (0, "low")
    assert any("exceeds" in n for n in wear.notes)


# --- runtime ---

def sessions(hours, first_day):
    return [r for i, h in enumerate(hours) for r in discharge((first_day + i) * DAY, h, step=2)]


def test_runtime_trend():
    rows = sessions([10, 10, 10], 0) + sessions([8, 8, 8], 90)
    wear, _ = from_runtime(rows)
    assert wear.percent == pytest.approx(20, abs=0.2)
    assert wear.low < 20 < wear.high
    assert wear.confidence != "high"


def test_runtime_noise_is_declared():
    wear, _ = from_runtime(sessions([10, 8, 9], 0) + sessions([9, 10, 8], 90))
    assert wear.low == 0
    assert any("noise" in n for n in wear.notes)


def test_runtime_requirements():
    assert "label" in from_runtime(discharge(0, 5, profile=None))[1]
    assert "6 needed" in from_runtime(sessions([10], 0))[1]
    assert "30 days" in from_runtime(sessions([10] * 6, 0))[1]


def test_runtime_does_not_mix_profiles():
    rows = sessions([10] * 3, 0) + [dict(r, usage_profile="quiet") for r in sessions([5] * 3, 90)]
    assert from_runtime(rows)[0] is None


def test_session_measures_between_level_changes():
    rows = [row(-1000, 100)] + discharge(0, 5)
    [session] = discharge_sessions(rows)
    assert session.hours_per_100 == pytest.approx(5)


def test_session_does_not_continue_over_another_transport():
    rows = discharge(0, 5, top=100, bottom=60)
    assert len(discharge_sessions(rows)) == 1
    mixed = [dict(r, transport="bt_le" if i < 3 else "usb_hid") for i, r in enumerate(rows)]
    assert discharge_sessions(mixed) == []


@pytest.mark.parametrize("broken", [
    [row(0, 100), row(60, 60), row(120, 59), row(180, 20)],               # jumps
    [row(0, 100), row(4000, 90), row(8000, 80), row(12000, 50)],          # gaps
    [row(i * 600, 100 - i * 10, charging=True) for i in range(9)],
])
def test_broken_sessions_are_rejected(broken):
    assert discharge_sessions(broken) == []
