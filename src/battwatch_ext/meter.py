"""Import of charge cycles measured by an external instrument (CSV or JSON)."""

from __future__ import annotations

import csv
import json
import math
from datetime import datetime
from pathlib import Path

from .storage import NewCycle, StorageError

_FIELDS = {"started", "ended", "direction", "start_percent", "end_percent", "wh", "mah", "volts",
           "temperature_c", "source", "note"}


def energy_wh(wh: float | None, mah: float | None, volts: float | None) -> float:
    if (wh is None) == (mah is None):
        raise ValueError("give either wh or mah")
    if wh is not None:
        return wh
    if volts is None:
        raise ValueError("mah needs volts: it is not energy without a voltage")
    return mah * volts / 1000


def _number(row: dict, key: str, default: float | None = None) -> float | None:
    value = row.get(key)
    if value is None or value == "":
        return default
    try:
        number = float(str(value).strip().replace(",", "."))  # decimal comma of local spreadsheets
    except ValueError:
        raise ValueError(f"{key} is not a number: {value!r}") from None
    if not math.isfinite(number):
        raise ValueError(f"{key} is not a finite number")
    return number


def _time(row: dict, key: str) -> float:
    value = row.get(key)
    if not value:
        raise ValueError(f"{key} is missing")
    try:
        return datetime.fromisoformat(str(value).strip()).timestamp()  # no offset: local time
    except ValueError:
        raise ValueError(f"{key} is not an ISO 8601 time: {value!r}") from None


def _parse(row: dict, source: str) -> NewCycle:
    if unknown := {str(k) for k in row} - _FIELDS:
        raise ValueError(f"unknown columns: {', '.join(sorted(unknown))}")
    direction = str(row.get("direction") or "discharge").strip().lower()
    first, last = (100, 0) if direction == "discharge" else (0, 100)
    return NewCycle(
        direction=direction, started=_time(row, "started"), ended=_time(row, "ended"),
        start_percent=_number(row, "start_percent", first), end_percent=_number(row, "end_percent", last),
        energy_wh=energy_wh(_number(row, "wh"), _number(row, "mah"), _number(row, "volts")),
        temperature_c=_number(row, "temperature_c"),
        energy_source=str(row.get("source") or source).strip().lower(), note=row.get("note") or None)


def read_cycles(path: str | Path, source: str = "usb_meter") -> list[NewCycle]:
    text = Path(path).read_text(encoding="utf-8-sig")
    if Path(path).suffix.lower() == ".json":
        rows = json.loads(text)
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise StorageError("JSON file must contain a list of objects")
    else:
        header = text.split("\n", 1)[0]
        delimiter = max(";,\t", key=header.count)  # Excel uses ";" where the comma is decimal
        rows = [{(k or "").strip().lower(): v for k, v in r.items()}
                for r in csv.DictReader(text.splitlines(), delimiter=delimiter)]
    if not rows:
        raise StorageError("file contains no cycles")
    result = []
    for number, row in enumerate(rows, 1):
        try:
            cycle = _parse(row, source)
            cycle.check()
        except (ValueError, StorageError) as exc:
            raise StorageError(f"record {number}: {exc}") from None
        result.append(cycle)
    return result


