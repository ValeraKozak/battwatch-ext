"""Detection of battery level jumps in stored history."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from functools import reduce
from math import gcd

from .models import iso

WINDOW = 10 * 60       # seconds between compared readings; longer gaps prove nothing
DROP_THRESHOLD = 15    # percent points
DROP_RATE = 2.0        # points per minute
RISE_RATE = 5.0        # above any realistic charging speed
RECOVERY_MARGIN = 10


@dataclass(frozen=True)
class Anomaly:
    kind: str  # sudden_drop / glitch / unexplained_rise
    ts: float
    seconds: float
    before: int
    after: int
    explanation: str

    def to_dict(self) -> dict:
        return {**asdict(self), "time": iso(self.ts)}


_TEXT = {
    "sudden_drop": "possible degraded cell or badly calibrated gauge",
    "glitch": "level dropped and recovered: more likely a gauge or read error than a worn cell",
    "unexplained_rise": "gauge recalibration, replaced battery or a wrong earlier value",
}


def _threshold(percents: list[int]) -> float:
    """Many headsets report in steps of 10, 20 or 25; one normal step is not a jump."""
    step = reduce(gcd, percents, 0)
    coarse = step in (10, 20, 25, 50) and len(set(percents)) >= 3
    return max(DROP_THRESHOLD, 1.5 * step) if coarse else DROP_THRESHOLD


def detect(rows: list[dict]) -> list[Anomaly]:
    """`rows`: chronological history of one device. Cached offline values are ignored."""
    live = [r for r in rows if r["status"] == "ok" and r["percent"] is not None]
    limit = _threshold([r["percent"] for r in live])
    found: list[Anomaly] = []
    skip_until = float("-inf")

    for index, (a, b) in enumerate(zip(live, live[1:])):
        seconds = b["ts"] - a["ts"]
        change = b["percent"] - a["percent"]
        if a.get("transport") != b.get("transport"):
            continue  # wired and wireless links may use different gauges
        if not 0 < seconds <= WINDOW or abs(change) < limit or b["ts"] <= skip_until:
            continue
        rate = abs(change) * 60 / seconds
        if change < 0 and rate >= DROP_RATE:
            recovery = next((r for r in live[index + 2 :] if r["ts"] - b["ts"] <= WINDOW
                             and r["charging"] is not True
                             and r["percent"] >= a["percent"] - RECOVERY_MARGIN), None)
            if recovery:
                skip_until = recovery["ts"]
            kind = "glitch" if recovery else "sudden_drop"
        elif change > 0 and rate >= RISE_RATE and b["charging"] is not True:
            kind = "unexplained_rise"
        else:
            continue
        found.append(Anomaly(kind, b["ts"], seconds, a["percent"], b["percent"], _TEXT[kind]))
    return found
