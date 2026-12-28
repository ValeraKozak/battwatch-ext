"""SQLite history, device profiles, manual cycles and alert state."""

from __future__ import annotations

import csv
import json
import math
import os
import sqlite3
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import TextIO

from .models import Device, Kind, Reading, Stability, Status, iso

SCHEMA_VERSION = 2
_SCHEMA = """
CREATE TABLE devices (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, transport TEXT NOT NULL,
    stability TEXT NOT NULL, first_seen REAL NOT NULL, last_seen REAL NOT NULL);
CREATE TABLE aliases (alias TEXT PRIMARY KEY, device_id TEXT NOT NULL REFERENCES devices(id));
CREATE TABLE profiles (device_id TEXT PRIMARY KEY REFERENCES devices(id), data TEXT NOT NULL);
CREATE TABLE readings (
    id INTEGER PRIMARY KEY, device_id TEXT NOT NULL REFERENCES devices(id), ts REAL NOT NULL,
    status TEXT NOT NULL, source TEXT NOT NULL, percent INTEGER, level TEXT, charging INTEGER,
    health_percent REAL, full_mwh REAL, design_mwh REAL, cycle_count INTEGER,
    temperature_c REAL, usage_profile TEXT, detail TEXT, transport TEXT);
CREATE INDEX readings_by_device ON readings(device_id, ts);
CREATE TABLE cycles (
    id INTEGER PRIMARY KEY, device_id TEXT NOT NULL REFERENCES devices(id),
    direction TEXT NOT NULL, started REAL NOT NULL, start_percent REAL NOT NULL,
    ended REAL, end_percent REAL, energy_wh REAL, temperature_c REAL, note TEXT,
    energy_source TEXT);
CREATE TABLE alert_state (
    device_id TEXT NOT NULL, key TEXT NOT NULL, severity INTEGER NOT NULL, sent REAL NOT NULL,
    PRIMARY KEY (device_id, key));
"""
_MIGRATIONS = {  # from version -> statements that lead to the next one
    1: ("ALTER TABLE readings ADD COLUMN transport TEXT",
        "ALTER TABLE cycles ADD COLUMN energy_source TEXT"),
}
# Who measured the energy. Only an instrument supports high confidence.
ENERGY_SOURCES = ("usb_meter", "manual")


@dataclass
class Profile:
    """User-supplied facts about a device. None means unknown, never a guess."""

    kind: str | None = None
    rated_wh: float | None = None         # energy of the cells, from the label
    rated_output_wh: float | None = None  # guaranteed output energy, if the label states it
    meter_error_percent: float = 5.0      # accuracy of the USB meter
    critical: bool | None = None          # None: decided by the device kind
    low: int | None = None
    critical_level: int | None = None


@dataclass(frozen=True)
class Cycle:
    id: int
    device_id: str
    direction: str  # "discharge": energy delivered; "charge": energy taken
    started: float
    start_percent: float
    ended: float | None = None
    end_percent: float | None = None
    energy_wh: float | None = None
    temperature_c: float | None = None
    note: str | None = None
    energy_source: str | None = None  # None: recorded before sources were stored

    @property
    def depth(self) -> float | None:
        return None if self.end_percent is None else abs(self.start_percent - self.end_percent)


class StorageError(Exception):
    pass


class DeviceNotFound(StorageError):
    pass


@dataclass(frozen=True)
class NewCycle:
    direction: str
    started: float
    ended: float
    start_percent: float
    end_percent: float
    energy_wh: float | None = None
    temperature_c: float | None = None
    energy_source: str | None = None
    note: str | None = None

    def check(self) -> None:
        if self.direction not in ("charge", "discharge"):
            raise StorageError("direction must be charge or discharge")
        if not (0 <= self.start_percent <= 100 and 0 <= self.end_percent <= 100):
            raise StorageError("percent must be within 0..100")
        if self.energy_wh is not None and not (self.energy_wh > 0 and math.isfinite(self.energy_wh)):
            raise StorageError("energy must be positive")
        if self.energy_source is not None and self.energy_source not in ENERGY_SOURCES:
            raise StorageError(f"energy source must be one of: {', '.join(ENERGY_SOURCES)}")
        change = self.end_percent - self.start_percent
        if change == 0 or (change > 0) != (self.direction == "charge"):
            raise StorageError(f"end percent contradicts a {self.direction} from {self.start_percent:g}%")
        if self.ended <= self.started:
            raise StorageError("cycle must end after it starts")
        if self.ended > time.time() + 60:
            raise StorageError("cycle ends in the future")


def default_path() -> Path:
    if override := os.environ.get("BATTWATCH_DB"):
        return Path(override)
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) if base else Path.home() / ".local" / "share"
    return root / "battwatch-ext" / "history.db"


class Storage:
    def __init__(self, path: str | Path | None = None):
        target = str(path) if path is not None else str(default_path())
        if target != ":memory:":
            Path(target).parent.mkdir(parents=True, exist_ok=True)
        # Autocommit: transactions are opened explicitly by _write().
        self.db = sqlite3.connect(target, timeout=10, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.execute("PRAGMA journal_mode = WAL")
        with self._write():
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                for statement in filter(str.strip, _SCHEMA.split(";")):
                    self.db.execute(statement)
            else:
                for step in range(version, SCHEMA_VERSION):
                    for statement in _MIGRATIONS[step]:
                        self.db.execute(statement)
            if version < SCHEMA_VERSION:
                self.db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        if version > SCHEMA_VERSION:
            self.close()
            raise StorageError(f"database schema {version} is newer than this program supports")

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> Storage:
        return self

    def __exit__(self, *_) -> None:
        self.close()

    @contextmanager
    def _write(self) -> Iterator[None]:
        # IMMEDIATE: `watch` and `tray` may run together and must not send an alert twice.
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    # --- devices ---

    def _upsert(self, device: Device, ts: float) -> None:
        self.db.execute(
            """INSERT INTO devices VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET name = excluded.name, transport = excluded.transport,
                 kind = CASE excluded.kind WHEN 'other' THEN kind ELSE excluded.kind END,
                 stability = excluded.stability, last_seen = max(last_seen, excluded.last_seen)""",
            (device.id, device.name, device.kind, device.transport, device.stability, ts, ts))

    def add_device(self, device: Device, ts: float | None = None) -> None:
        with self._write():
            self._upsert(device, time.time() if ts is None else ts)

    def devices(self) -> list[Device]:
        return [Device(r["id"], r["name"], Kind(r["kind"]), r["transport"], Stability(r["stability"]))
                for r in self.db.execute("SELECT * FROM devices ORDER BY name, id")]

    def canonical_id(self, device_id: str) -> str:
        row = self.db.execute("SELECT device_id FROM aliases WHERE alias = ?", (device_id,)).fetchone()
        return row[0] if row else device_id

    def find(self, query: str) -> Device:
        """Exact id or alias first, then a unique part of the name or id."""
        devices = self.devices()
        wanted = self.canonical_id(query)
        for device in devices:
            if device.id == wanted:
                return device
        text = query.lower()
        found = [d for d in devices if text in d.name.lower() or text in d.id.lower()]
        if len(found) == 1:
            return found[0]
        if found:
            raise DeviceNotFound(f"{query!r} is ambiguous: " + ", ".join(d.id for d in found))
        raise DeviceNotFound(f"no stored device matches {query!r}")

    def add_alias(self, alias: str, device_id: str) -> None:
        """Attach another id (for example after a MAC change) to an existing device."""
        if alias == device_id or self.canonical_id(device_id) != device_id:
            raise StorageError("alias must point from a different id to a primary device id")
        with self._write():
            if self.db.execute("SELECT 1 FROM aliases WHERE device_id = ?", (alias,)).fetchone():
                raise StorageError(f"{alias} already has aliases of its own")
            if self.db.execute("SELECT 1 FROM profiles WHERE device_id = ?", (alias,)).fetchone():
                raise StorageError(f"{alias} has its own profile; clear it first")
            for table in ("readings", "cycles"):
                self.db.execute(f"UPDATE {table} SET device_id = ? WHERE device_id = ?", (device_id, alias))
            self.db.execute("DELETE FROM alert_state WHERE device_id = ?", (alias,))
            self.db.execute("DELETE FROM devices WHERE id = ?", (alias,))
            self.db.execute("INSERT OR REPLACE INTO aliases VALUES (?, ?)", (alias, device_id))

    # --- profiles ---

    def profile(self, device_id: str) -> Profile:
        row = self.db.execute("SELECT data FROM profiles WHERE device_id = ?", (device_id,)).fetchone()
        if not row:
            return Profile()
        known = {f.name for f in fields(Profile)}
        return Profile(**{k: v for k, v in json.loads(row[0]).items() if k in known})

    def save_profile(self, device_id: str, profile: Profile) -> None:
        with self._write():
            self.db.execute("INSERT OR REPLACE INTO profiles VALUES (?, ?)",
                            (device_id, json.dumps(asdict(profile))))

    def clear_profile(self, device_id: str) -> None:
        with self._write():
            self.db.execute("DELETE FROM profiles WHERE device_id = ?", (device_id,))

    # --- readings ---

    def record(self, readings: Iterable[Reading], usage_profile: str | None = None) -> int:
        """Store readings. Ephemeral ids are skipped, as are repeats without new information."""
        saved = 0
        with self._write():
            for r in readings:
                device_id = self.canonical_id(r.device.id)
                aliased = device_id != r.device.id
                if r.device.stability is Stability.EPHEMERAL and not aliased:
                    continue
                if aliased:
                    self.db.execute("UPDATE devices SET last_seen = max(last_seen, ?) WHERE id = ?",
                                    (r.ts, device_id))
                else:
                    self._upsert(r.device, r.ts)
                if r.status is not Status.OK:
                    last = self.db.execute(
                        "SELECT status, percent, transport FROM readings WHERE device_id = ? ORDER BY ts DESC, id DESC LIMIT 1",
                        (device_id,)).fetchone()
                    if last and tuple(last) == (r.status, r.percent, r.device.transport):
                        continue
                self.db.execute(
                    """INSERT INTO readings (device_id, ts, status, source, percent, level, charging,
                         health_percent, full_mwh, design_mwh, cycle_count, temperature_c,
                         usage_profile, detail, transport) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (device_id, r.ts, r.status, r.source, r.percent, r.level, r.charging,
                     r.health_percent, r.full_mwh, r.design_mwh, r.cycle_count, r.temperature_c,
                     usage_profile, r.detail, r.device.transport))
                saved += 1
        return saved

    def history(self, device_id: str | None = None, since: float | None = None,
                limit: int | None = None) -> list[dict]:
        """Rows in chronological order; `limit` keeps the newest ones."""
        rows = self.db.execute(
            """SELECT * FROM (
                 SELECT r.*, d.name FROM readings r JOIN devices d ON d.id = r.device_id
                 WHERE (:device IS NULL OR r.device_id = :device) AND (:since IS NULL OR r.ts >= :since)
                 ORDER BY r.ts DESC, r.id DESC LIMIT :limit) ORDER BY ts, id""",
            {"device": device_id, "since": since, "limit": -1 if limit is None else limit})
        result = []
        for row in rows:
            item = dict(row)
            del item["id"]
            item["charging"] = None if item["charging"] is None else bool(item["charging"])
            item["time"] = iso(item["ts"])
            result.append(item)
        return result

    # --- manual cycles ---

    def start_cycle(self, device_id: str, direction: str, percent: float, ts: float,
                    note: str | None = None) -> int:
        if direction not in ("charge", "discharge"):
            raise StorageError("direction must be charge or discharge")
        if not 0 <= percent <= 100:
            raise StorageError("percent must be within 0..100")
        with self._write():
            if self.db.execute("SELECT 1 FROM cycles WHERE device_id = ? AND ended IS NULL",
                               (device_id,)).fetchone():
                raise StorageError("this device already has an open cycle; finish or cancel it first")
            return self.db.execute(
                "INSERT INTO cycles (device_id, direction, started, start_percent, note) VALUES (?,?,?,?,?)",
                (device_id, direction, ts, percent, note)).lastrowid

    def finish_cycle(self, device_id: str, percent: float, ts: float, energy_wh: float | None = None,
                     temperature_c: float | None = None, energy_source: str = "manual") -> Cycle:
        source = energy_source if energy_wh is not None else None
        with self._write():
            row = self.db.execute("SELECT * FROM cycles WHERE device_id = ? AND ended IS NULL",
                                  (device_id,)).fetchone()
            if not row:
                raise StorageError("this device has no open cycle")
            NewCycle(row["direction"], row["started"], ts, row["start_percent"], percent,
                     energy_wh, temperature_c, source).check()
            self.db.execute(
                """UPDATE cycles SET ended = ?, end_percent = ?, energy_wh = ?, temperature_c = ?,
                     energy_source = ? WHERE id = ?""",
                (ts, percent, energy_wh, temperature_c, source, row["id"]))
        return next(c for c in self.cycles(device_id) if c.id == row["id"])

    def import_cycles(self, device_id: str, cycles: list[NewCycle]) -> int:
        """Add finished cycles, all or none. Already stored ones are skipped, so a file can be re-read."""
        added = 0
        for cycle in cycles:
            cycle.check()
        with self._write():
            for c in cycles:
                if self.db.execute(
                    "SELECT 1 FROM cycles WHERE device_id = ? AND direction = ? AND started = ? AND ended = ?",
                    (device_id, c.direction, c.started, c.ended)).fetchone():
                    continue
                self.db.execute(
                    """INSERT INTO cycles (device_id, direction, started, start_percent, ended, end_percent,
                         energy_wh, temperature_c, note, energy_source) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (device_id, c.direction, c.started, c.start_percent, c.ended, c.end_percent,
                     c.energy_wh, c.temperature_c, c.note, c.energy_source))
                added += 1
        return added

    def cancel_cycle(self, device_id: str) -> bool:
        with self._write():
            return self.db.execute("DELETE FROM cycles WHERE device_id = ? AND ended IS NULL",
                                   (device_id,)).rowcount > 0

    def cycles(self, device_id: str | None = None) -> list[Cycle]:
        return [Cycle(**dict(row)) for row in self.db.execute(
            "SELECT * FROM cycles WHERE ? IS NULL OR device_id = ? ORDER BY started, id",
            (device_id, device_id))]

    # --- alert state ---

    def claim_alert(self, device_id: str, key: str, severity: int, now: float,
                    repeat_after: float | None = None) -> bool:
        """Atomically decide whether this alert must be sent now."""
        with self._write():
            row = self.db.execute("SELECT severity, sent FROM alert_state WHERE device_id = ? AND key = ?",
                                  (device_id, key)).fetchone()
            if row and severity <= row["severity"]:
                if repeat_after is None or now - row["sent"] < repeat_after:
                    return False
            self.db.execute("INSERT OR REPLACE INTO alert_state VALUES (?, ?, ?, ?)",
                            (device_id, key, severity, now))
            return True

    def reset_alert(self, device_id: str, key: str) -> None:
        with self._write():
            self.db.execute("DELETE FROM alert_state WHERE device_id = ? AND key = ?", (device_id, key))


EXPORT_FIELDS = ("time", "ts", "device_id", "name", "status", "source", "percent", "level", "charging",
                 "health_percent", "full_mwh", "design_mwh", "cycle_count", "temperature_c",
                 "usage_profile", "detail", "transport")


def _spreadsheet_safe(value):
    # Device names come from outside; a leading "=" would run as a formula in Excel.
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def export_csv(rows: Iterable[dict], stream: TextIO) -> None:
    writer = csv.DictWriter(stream, EXPORT_FIELDS, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    writer.writerows({k: _spreadsheet_safe(v) for k, v in row.items()} for row in rows)


def export_json(rows: Iterable[dict], stream: TextIO) -> None:
    json.dump([{k: row.get(k) for k in EXPORT_FIELDS} for row in rows], stream,
              ensure_ascii=False, indent=2)
    stream.write("\n")
