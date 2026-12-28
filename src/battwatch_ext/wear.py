"""Wear assessment that keeps reported, estimated and unknown apart.

A battery percentage is relative to the present full charge, so no number of percentage
snapshots alone says anything about lost capacity. See docs/WEAR_MODEL.md.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass, field
from statistics import median

from .anomalies import DROP_THRESHOLD
from .storage import Cycle, Profile

MIN_DEPTH = 90.0             # percent points; a shallow cycle depends on gauge linearity
TEMPERATURE_RANGE = (10.0, 40.0)
RECENT_CYCLES = 5
MIN_REPORTED_SPAN = 86400    # seconds
# Typical boost-converter efficiency of a power bank. Assumed, hence the wide range.
EFFICIENCY = (0.80, 0.87, 0.94)

MAX_GAP = 30 * 60            # seconds; a longer silence ends a discharge session
MIN_SESSION_DROP = 30
SESSIONS_PER_SIDE = 3
MIN_BASELINE_AGE = 30 * 86400


@dataclass(frozen=True)
class Wear:
    percent: float
    low: float | None   # bounds of the plausible range, None if the source gives no error
    high: float | None
    confidence: str     # high / medium / low
    method: str
    samples: int
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Assessment:
    status: str  # wear_reported / wear_estimated / unavailable
    wear_reported: Wear | None
    wear_estimated: Wear | None
    confidence: str
    reasons: list[str]  # why something could not be calculated

    def to_dict(self) -> dict:
        return asdict(self)


def _wear(health: float) -> float:
    return round(min(100.0, max(0.0, 100 - health)), 1)


def _live(rows: list[dict]) -> list[dict]:
    return [r for r in rows if r["status"] == "ok"]


def reported(rows: list[dict]) -> Wear | None:
    capacity, summary = [], []
    for row in _live(rows):
        if row["full_mwh"] and row["design_mwh"]:
            capacity.append((row["ts"], 100 * row["full_mwh"] / row["design_mwh"]))
        elif row["health_percent"] is not None:
            (capacity if row["source"] == "hid" else summary).append((row["ts"], row["health_percent"]))
    samples = capacity or summary
    if not samples:
        return None
    # Readings taken within one day repeat the same gauge state, they do not confirm it.
    span = samples[-1][0] - samples[0][0]
    values = [value for _, value in samples[-5:]]

    health, spread = median(values), max(values) - min(values)
    notes = ["self-reported by the device, not verified independently"]
    if spread > 10:
        confidence = "low"
        notes.append("reported values disagree with each other")
    elif capacity and health == 100:
        confidence = "low"
        notes.append("full and design capacity are identical, which is often a placeholder")
    elif capacity and len(values) >= 3 and spread <= 3 and span >= MIN_REPORTED_SPAN:
        confidence = "high"
    else:
        confidence = "medium"
    if not capacity:
        notes.append("manufacturer health index: 0% means end of life, not zero capacity")
    if health > 100:
        notes.append("reported capacity exceeds the design value")
    return Wear(_wear(health), None, None, confidence,
                "reported_capacity" if capacity else "reported_health_index", len(values), notes)


def from_capacity(cycles: list[Cycle], profile: Profile) -> tuple[Wear | None, str | None]:
    """Delivered energy of full discharges against the declared energy."""
    if profile.rated_output_wh:
        rated, efficiency = profile.rated_output_wh, (1.0, 1.0, 1.0)
    elif profile.rated_wh:
        rated, efficiency = profile.rated_wh, EFFICIENCY
    else:
        return None, "capacity: rated energy is not set in the device profile"

    def usable(c: Cycle) -> bool:
        cold_or_hot = c.temperature_c is not None and not (
            TEMPERATURE_RANGE[0] <= c.temperature_c <= TEMPERATURE_RANGE[1])
        return (c.direction == "discharge" and c.energy_wh is not None
                and c.depth is not None and c.depth >= MIN_DEPTH and not cold_or_hot)

    good = [c for c in cycles if usable(c)][-RECENT_CYCLES:]
    if not good:
        return None, (f"capacity: no finished discharge of at least {MIN_DEPTH:g} points with measured "
                      f"energy at {TEMPERATURE_RANGE[0]:g}-{TEMPERATURE_RANGE[1]:g} C")

    full = [c.energy_wh * 100 / c.depth for c in good]
    middle = median(full)
    error = profile.meter_error_percent / 100
    health = 100 * middle / (rated * efficiency[1])
    health_low = 100 * min(full) * (1 - error) / (rated * efficiency[2])
    health_high = 100 * max(full) * (1 + error) / (rated * efficiency[0])
    spread = (max(full) - min(full)) / middle

    notes = [f"meter error of {profile.meter_error_percent:g}% is included in the range"]
    metered = sum(c.energy_source == "usb_meter" for c in good)
    notes.append(f"energy source: usb_meter in {metered} of {len(good)} cycles")
    if (len(good) >= 3 and spread <= 0.05 and profile.rated_output_wh and error <= 0.05
            and metered == len(good)):
        confidence = "high"
    elif len(good) >= 2 and spread <= 0.10:
        confidence = "medium"
    else:
        confidence = "low"
    if not profile.rated_output_wh:
        notes.append(f"converter efficiency is assumed to be {EFFICIENCY[0]:.0%}-{EFFICIENCY[2]:.0%}")
    if any(c.temperature_c is None for c in good):
        notes.append("temperature was not recorded for every cycle")
    if health > 110:
        confidence = "low"
        notes.append("measured energy exceeds the rating: check the profile and the meter")
    return Wear(_wear(health), _wear(health_high), _wear(health_low), confidence,
                "delivered_energy", len(good), notes), None


@dataclass(frozen=True)
class Session:
    started: float
    hours_per_100: float
    error: float  # relative timing error caused by polling


def discharge_sessions(rows: list[dict]) -> list[Session]:
    """Continuous discharges of one usage profile (rows must be chronological)."""
    sessions: list[Session] = []
    run: list[dict] = []

    def close() -> None:
        # Measure between level changes: how long the first level had already lasted is unknown.
        marks = [b for a, b in zip(run, run[1:]) if b["percent"] < a["percent"]]
        if len(marks) >= 2:
            drop = marks[0]["percent"] - marks[-1]["percent"]
            seconds = marks[-1]["ts"] - marks[0]["ts"]
            if drop >= MIN_SESSION_DROP and seconds > 0:
                gap = max(b["ts"] - a["ts"] for a, b in zip(run, run[1:]))
                sessions.append(Session(run[0]["ts"], seconds / 36 / drop, gap / seconds))
        run.clear()

    for row in rows:
        live = row["status"] == "ok" and row["percent"] is not None and row["charging"] is not True
        if not live:
            close()
            continue
        if run:
            change = row["percent"] - run[-1]["percent"]
            if (change > 0 or change <= -DROP_THRESHOLD or row["ts"] - run[-1]["ts"] > MAX_GAP
                    or row.get("transport") != run[-1].get("transport")):
                close()
        run.append(row)
    close()
    return sessions


def from_runtime(rows: list[dict]) -> tuple[Wear | None, str | None]:
    """Recent running time against the oldest recorded one, same usage profile only."""
    groups: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        if row["usage_profile"]:
            groups[row["usage_profile"]].append(row)
    if not groups:
        return None, "runtime: no history recorded with a usage profile label"

    name, sessions = max(((n, discharge_sessions(r)) for n, r in groups.items()), key=lambda g: len(g[1]))
    if len(sessions) < 2 * SESSIONS_PER_SIDE:
        return None, (f"runtime: {len(sessions)} usable discharge sessions for profile {name!r}, "
                      f"{2 * SESSIONS_PER_SIDE} needed")
    old, new = sessions[:SESSIONS_PER_SIDE], sessions[-SESSIONS_PER_SIDE:]
    age = median(s.started for s in new) - median(s.started for s in old)
    if age < MIN_BASELINE_AGE:
        return None, "runtime: baseline and recent sessions are less than 30 days apart"

    before, after = [s.hours_per_100 for s in old], [s.hours_per_100 for s in new]
    error = max(s.error for s in old) + max(s.error for s in new)
    health = 100 * median(after) / median(before)
    low = _wear(100 * max(after) / min(before) * (1 + error))
    high = _wear(100 * min(after) / max(before) * max(0.0, 1 - error))
    notes = [f"relative to the first {SESSIONS_PER_SIDE} sessions of profile {name!r}, not to a new battery",
             "volume, codec, distance and temperature also change the running time"]
    if low == 0:
        notes.append("the change is within measurement noise")
    # Never "high": the load of the device is assumed, not measured.
    confidence = "medium" if high - low <= 15 else "low"
    return Wear(_wear(health), low, high, confidence, "runtime_trend", len(sessions), notes), None


def assess(rows: list[dict], cycles: list[Cycle], profile: Profile) -> Assessment:
    own = reported(rows)
    estimate, capacity_reason = from_capacity(cycles, profile)
    reasons = [capacity_reason] if capacity_reason else []
    if estimate is None:
        estimate, runtime_reason = from_runtime(rows)
        if runtime_reason:
            reasons.append(runtime_reason)
    if own is None:
        reasons.insert(0, "reported: the device exposes no health or capacity data")
    main = own or estimate
    status = "wear_reported" if own else "wear_estimated" if estimate else "unavailable"
    return Assessment(status, own, estimate, main.confidence if main else "none", reasons)
