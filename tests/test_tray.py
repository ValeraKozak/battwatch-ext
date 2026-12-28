from pathlib import Path

import pytest

pytest.importorskip("PIL")
pytest.importorskip("pystray")

from battwatch_ext.adapters import load_mock
from battwatch_ext.service import poll
from battwatch_ext.storage import Storage
from battwatch_ext.tray import draw_icon, summary

FIXTURES = Path(__file__).parent / "fixtures"


def result(name):
    with Storage(":memory:") as store:
        return poll(load_mock(FIXTURES / name), store, 0)


def test_summary_shows_lowest_live_level():
    tooltip, lines, level = summary(result("mixed.json"))
    assert level == 9
    assert tooltip.startswith("LE Mouse: 9%") and len(tooltip) <= 127
    assert "Offline Buds: offline, last known 100%" in lines
    assert "Offline" not in tooltip  # cached values appear only in the menu
    assert not any("Beacon" in line for line in lines)


def test_summary_without_data():
    assert summary(None)[2] is None
    assert summary(result("failures.json")) == ("No live battery data", ["Locked Mouse: read error"], None)


@pytest.mark.parametrize("level", [None, 0, 10, 25, 100])
def test_icon_is_drawn_for_every_level(level):
    assert draw_icon(level).size == (64, 64)
