"""Command line interface. GUI packages are imported only by the `tray` command."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from dataclasses import replace
from enum import IntEnum

from . import __version__
from .adapters import collect, default_adapters, load_mock
from .alerts import severity
from .anomalies import detect
from .identity import manual_id
from .meter import energy_wh, read_cycles
from .models import Device, Kind, Reading, Status, iso
from .service import DEFAULT_INTERVAL, Pace, poll
from .storage import (
    ENERGY_SOURCES, DeviceNotFound, Profile, Storage, StorageError, export_csv, export_json)
from .wear import Assessment, Wear, assess


class Exit(IntEnum):
    OK = 0
    ERROR = 1
    USAGE = 2           # also used by argparse
    NO_DEVICES = 3
    NO_DATA = 4         # devices found, none delivers a live level
    SOURCE_FAILED = 5   # a source or a device query failed; other data is still printed
    NOT_FOUND = 6
    MISSING_PACKAGE = 7
    CRITICAL = 10       # only with `scan --check`


def _emit(args, data: dict, text: str) -> None:
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=None if args.command == "watch" else 2), flush=True)
    elif text:
        print(text, flush=True)


def _table(header: tuple[str, ...], rows: list[tuple]) -> str:
    cells = [header, *(tuple("-" if c is None else str(c) for c in row) for row in rows)]
    widths = [max(len(row[i]) for row in cells) for i in range(len(header))]
    return "\n".join("  ".join(c.ljust(w) for c, w in zip(row, widths)).rstrip() for row in cells)


def _level(percent, level) -> str:
    return f"{percent}%" if percent is not None else level or "-"


def _reading_table(readings: list[Reading]) -> str:
    return _table(("DEVICE", "KIND", "TRANSPORT", "STATUS", "LEVEL", "SOURCE", "DETAIL"), [
        (r.device.name, r.device.kind, r.connection, r.state, _level(r.percent, r.level), r.source, r.detail)
        for r in readings])


def _issues_text(issues) -> str:
    return "".join(f"\n{'note' if i.unavailable else 'error'}: {i.adapter}: {i.message}" for i in issues)


def _poll_dict(result) -> dict:
    return {"devices": [r.to_dict() for r in result.readings],
            "issues": [vars(i) for i in result.issues],
            "alerts": [a.to_dict() for a in result.alerts]}


def _adapters(args):
    return load_mock(args.mock) if args.mock else default_adapters()


def _result_code(readings: list[Reading], issues) -> Exit:
    if any(not i.unavailable for i in issues) or any(r.status is Status.ERROR for r in readings):
        return Exit.SOURCE_FAILED
    if not readings:
        return Exit.NO_DEVICES
    return Exit.OK if any(r.status is Status.OK for r in readings) else Exit.NO_DATA


# --- commands ---

def cmd_diagnose(args) -> Exit:
    """Show what every source sees. Neither reads nor writes the database."""
    sources, texts, everything, problems = [], [], [], []
    for adapter in _adapters(args):
        began = time.perf_counter()
        readings, issues = collect([adapter], time.time())
        elapsed = round(1000 * (time.perf_counter() - began))
        everything += readings
        problems += issues
        sources.append({"adapter": adapter.name, "milliseconds": elapsed,
                        "devices": [r.to_dict() for r in readings], "issues": [vars(i) for i in issues]})
        body = _reading_table(readings) if readings else "no devices"
        texts.append(f"[{adapter.name}] {elapsed} ms\n{body}{_issues_text(issues)}")
    _emit(args, {"sources": sources}, "\n\n".join(texts))
    return _result_code(everything, problems)


def cmd_scan(args) -> Exit:
    with Storage(args.db) as store:
        result = poll(_adapters(args), store, time.time(), args.usage_profile, save=not args.no_save, notify=False)
        critical = [r for r in result.readings if severity(r, store.profile(r.device.id)) == 2]
    body = _reading_table(result.readings) if result.readings else "no external devices found"
    _emit(args, _poll_dict(result), body + _issues_text(result.issues))
    if args.check and critical:
        return Exit.CRITICAL
    return _result_code(result.readings, result.issues)


def cmd_watch(args) -> Exit:
    adapters, pace, done = _adapters(args), Pace(args.interval), 0
    with Storage(args.db) as store:
        while True:
            result = poll(adapters, store, time.time(), args.usage_profile)
            live = ", ".join(f"{r.device.name} {_level(r.percent, r.level)} {r.state} ({r.connection})"
                             for r in result.readings if r.status is Status.OK)
            _emit(args, {"time": iso(time.time()), **_poll_dict(result)},
                  f"{time.strftime('%H:%M:%S')}  {live or 'no live battery data'}{_issues_text(result.issues)}")
            for alert in result.alerts:
                print(f"ALERT [{alert.severity}] {alert.message}", file=sys.stderr, flush=True)
            done += 1
            if args.count and done >= args.count:
                return _result_code(result.readings, result.issues)
            time.sleep(pace.next(result.online))


def _selected(store: Storage, query: str | None) -> list[Device]:
    return [store.find(query)] if query else store.devices()


def cmd_devices(args) -> Exit:
    with Storage(args.db) as store:
        devices = store.devices()
    _emit(args, {"devices": [vars(d) for d in devices]},
          _table(("ID", "NAME", "KIND", "ID STABILITY"), [(d.id, d.name, d.kind, d.stability) for d in devices]))
    return Exit.OK if devices else Exit.NO_DEVICES


def _since(args) -> float | None:
    return time.time() - args.days * 86400 if args.days is not None else None


def cmd_history(args) -> Exit:
    with Storage(args.db) as store:
        device = store.find(args.device) if args.device else None
        rows = store.history(device.id if device else None, _since(args), args.limit)
    _emit(args, {"readings": rows}, _table(("TIME", "DEVICE", "TRANSPORT", "STATUS", "LEVEL", "PROFILE"), [
        (r["time"], r["name"], r["transport"], r["status"], _level(r["percent"], r["level"]), r["usage_profile"]) for r in rows]))
    return Exit.OK if rows else Exit.NO_DATA


def cmd_anomalies(args) -> Exit:
    found = []
    with Storage(args.db) as store:
        for device in _selected(store, args.device):
            found += [{"device_id": device.id, "name": device.name, **a.to_dict()}
                      for a in detect(store.history(device.id, _since(args)))]
    _emit(args, {"anomalies": found}, _table(("TIME", "DEVICE", "KIND", "CHANGE", "EXPLANATION"), [
        (a["time"], a["name"], a["kind"], f"{a['before']}% -> {a['after']}%", a["explanation"])
        for a in found]) if found else "no jumps found")
    return Exit.OK


def _wear_text(name: str, result: Assessment) -> str:
    lines = [f"{name}: {result.status} (confidence: {result.confidence})"]

    def add(label: str, wear: Wear | None) -> None:
        if wear:
            span = f", plausible range {wear.low:g}-{wear.high:g}%" if wear.low is not None else ""
            lines.append(f"  {label}: {wear.percent:g}% wear{span}; {wear.method}, "
                         f"{wear.samples} sample(s), confidence {wear.confidence}")
            lines.extend(f"    - {note}" for note in wear.notes)

    add("reported", result.wear_reported)
    add("estimated", result.wear_estimated)
    if result.status == "unavailable":
        lines += [f"    - {reason}" for reason in result.reasons]
    return "\n".join(lines)


def cmd_wear(args) -> Exit:
    with Storage(args.db) as store:
        results = [(d, assess(store.history(d.id), store.cycles(d.id), store.profile(d.id)))
                   for d in _selected(store, args.device)]
    _emit(args, {"devices": [{"device_id": d.id, "name": d.name, **a.to_dict()} for d, a in results]},
          "\n".join(_wear_text(d.name, a) for d, a in results))
    if not results:
        return Exit.NO_DEVICES
    return Exit.OK if any(a.status != "unavailable" for _, a in results) else Exit.NO_DATA


def cmd_device(args) -> Exit:
    with Storage(args.db) as store:
        if args.action == "add":
            device = Device(manual_id(args.name), args.name, Kind(args.kind), "manual")
            store.add_device(device)
        else:
            device = store.find(args.device)
            try:
                other = store.find(args.alias).id
            except DeviceNotFound:
                if not args.alias.lower().startswith(("mac:", "usb:", "gamepad:")):
                    raise
                other = args.alias.lower()  # an id that is not stored, such as a rotating address
            store.add_alias(other, device.id)
    _emit(args, {"device": vars(device)}, f"{device.id}  {device.name}")
    return Exit.OK


def cmd_profile(args) -> Exit:
    with Storage(args.db) as store:
        device = store.find(args.device)
        profile = store.profile(device.id)
        if args.action == "clear":
            store.clear_profile(device.id)
            profile = Profile()
        elif args.action == "set":
            changes = {k: getattr(args, k) for k in ("kind", "rated_wh", "rated_output_wh", "meter_error_percent",
                                                     "critical", "low", "critical_level")
                       if getattr(args, k) is not None}
            if args.rated_mah is not None:
                changes["rated_wh"] = round(args.rated_mah * args.cell_volts / 1000, 3)
            profile = replace(profile, **changes)
            store.save_profile(device.id, profile)
    _emit(args, {"device_id": device.id, "profile": vars(profile)},
          "\n".join([device.name, *(f"  {k}: {'-' if v is None else v}" for k, v in vars(profile).items())]))
    return Exit.OK


def cmd_cycle(args) -> Exit:
    with Storage(args.db) as store:
        device = store.find(args.device) if args.device else None
        if args.action == "start":
            percent = args.percent if args.percent is not None else (100 if args.direction == "discharge" else 0)
            store.start_cycle(device.id, args.direction, percent, time.time(), args.note)
        elif args.action == "finish":
            opened = next((c for c in store.cycles(device.id) if c.ended is None), None)
            percent = args.percent if args.percent is not None else (
                100 if opened and opened.direction == "charge" else 0)
            measured = args.wh is not None or args.mah is not None
            store.finish_cycle(device.id, percent, time.time(),
                               energy_wh(args.wh, args.mah, args.volts) if measured else None,
                               args.temperature, args.source)
        elif args.action == "import":
            found = read_cycles(args.file, args.source)
            added = store.import_cycles(device.id, found)
            print(f"{added} cycles added, {len(found) - added} already stored", file=sys.stderr)
        elif args.action == "cancel" and not store.cancel_cycle(device.id):
            raise StorageError("this device has no open cycle")
        cycles = store.cycles(device.id if device else None)
    # Discharged points only: counting the matching charge as well would double the number.
    full = round(sum(c.depth or 0 for c in cycles if c.direction == "discharge") / 100, 2)
    _emit(args, {"cycles": [{**vars(c), "depth": c.depth} for c in cycles], "equivalent_full_cycles": full},
          _table(("STARTED", "DEVICE ID", "DIRECTION", "FROM", "TO", "WH", "TEMP C", "ENERGY FROM"), [
              (iso(c.started), c.device_id, c.direction, f"{c.start_percent:g}%",
               "open" if c.end_percent is None else f"{c.end_percent:g}%",
               None if c.energy_wh is None else f"{c.energy_wh:.2f}", c.temperature_c,
               c.energy_source) for c in cycles])
          + f"\nequivalent full discharge cycles: {full:g}")
    return Exit.OK


def cmd_export(args) -> Exit:
    with Storage(args.db) as store:
        device = store.find(args.device) if args.device else None
        rows = store.history(device.id if device else None, _since(args))
    write = export_csv if args.format == "csv" else export_json
    if args.output:
        # The BOM lets Excel recognise UTF-8 device names.
        encoding = "utf-8-sig" if args.format == "csv" else "utf-8"
        with open(args.output, "w", encoding=encoding, newline="") as stream:
            write(rows, stream)
        print(f"{len(rows)} readings written to {args.output}", file=sys.stderr)
    else:
        write(rows, sys.stdout)
    return Exit.OK if rows else Exit.NO_DATA


def cmd_tray(args) -> Exit:
    try:
        from .tray import run
    except ImportError as exc:
        print(f"error: tray needs the optional packages ({exc.name}): pip install \"battwatch-ext[tray]\"",
              file=sys.stderr)
        return Exit.MISSING_PACKAGE
    if not run(_adapters(args), args.db, args.interval, args.usage_profile):
        print("error: the tray is already running", file=sys.stderr)
        return Exit.ERROR
    return Exit.OK


# --- parser ---

def _number(low: float, high: float, kind=float):
    def parse(text: str):
        value = kind(text)
        if not low <= value <= high:
            raise argparse.ArgumentTypeError(f"must be within {low:g}..{high:g}")
        return value
    return parse


_PERCENT = _number(0, 100, int)
_POSITIVE = _number(0.001, 1e6)


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="machine-readable output")
    common.add_argument("--db", metavar="PATH", help="history database (default: %%LOCALAPPDATA%%\\battwatch-ext)")
    source = argparse.ArgumentParser(add_help=False)
    source.add_argument("--mock", metavar="FILE", help="read a JSON fixture instead of real devices")
    label = argparse.ArgumentParser(add_help=False)
    label.add_argument("--usage-profile", metavar="NAME", help="label of the current load, e.g. anc-vol50")
    label.add_argument("--interval", type=_number(10, 3600), default=DEFAULT_INTERVAL,
                       help="seconds between polls (default: %(default)g); grows while devices are offline")
    period = argparse.ArgumentParser(add_help=False)
    period.add_argument("--days", type=_number(0, 36500), help="only the last N days")

    parser = argparse.ArgumentParser(
        prog="battwatch-ext", description="Battery level and wear monitor for external devices",
        epilog="exit codes: " + ", ".join(f"{e.value} {e.name.lower()}" for e in Exit))
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name: str, handler, text: str, *parents):
        sub = commands.add_parser(name, help=text, description=text, parents=[common, *parents])
        sub.set_defaults(handler=handler)
        return sub

    add("diagnose", cmd_diagnose, "show what each source sees, without touching the database", source)
    scan = add("scan", cmd_scan, "read all devices once and store the result; sends no alerts, see watch --once", source)
    scan.add_argument("--no-save", action="store_true", help="do not store the readings")
    scan.add_argument("--check", action="store_true", help="exit with 10 if a device is at its critical level")
    scan.add_argument("--usage-profile", metavar="NAME", help="label of the current load")
    watch = add("watch", cmd_watch, "poll continuously and print alerts to stderr", source, label)
    limit = watch.add_mutually_exclusive_group()
    limit.add_argument("--count", type=_number(1, 1e9, int), help="stop after N polls")
    limit.add_argument("--once", dest="count", action="store_const", const=1,
                       help="poll once, store, send due alerts and exit; suits Task Scheduler")
    add("tray", cmd_tray, "run the tray icon", source, label)
    add("devices", cmd_devices, "list stored devices")
    history = add("history", cmd_history, "show stored readings", period)
    history.add_argument("device", nargs="?", help="id, alias or a unique part of the name")
    history.add_argument("--limit", type=_number(1, 1e9, int), default=50)
    add("anomalies", cmd_anomalies, "find level jumps in history", period).add_argument("device", nargs="?")
    add("wear", cmd_wear, "assess battery wear").add_argument("device", nargs="?")
    export = add("export", cmd_export, "export history", period)
    export.add_argument("device", nargs="?")
    export.add_argument("--format", choices=("csv", "json"), default="csv")
    export.add_argument("--output", "-o", metavar="FILE")

    def actions(name: str, handler, text: str):
        group = commands.add_parser(name, help=text, description=text)
        subs = group.add_subparsers(dest="action", required=True)

        def add_action(action: str, info: str, device: str | None = "required"):
            sub = subs.add_parser(action, help=info, description=info, parents=[common])
            sub.set_defaults(handler=handler, device=None)
            if device:
                sub.add_argument("device", nargs=None if device == "required" else "?")
            return sub
        return add_action

    action = actions("device", cmd_device, "add a device by hand or join two ids")
    new = action("add", "register a device without telemetry, such as a power bank", None)
    new.add_argument("name")
    new.add_argument("--kind", choices=[k.value for k in Kind], default="powerbank")
    action("alias", "treat another device, such as its wired mode, as this one").add_argument(
        "alias", help="id or a unique part of the name")

    action = actions("profile", cmd_profile, "declared capacity and alert thresholds")
    action("show", "show the profile")
    action("clear", "delete the profile")
    edit = action("set", "change the profile")
    edit.add_argument("--kind", choices=[k.value for k in Kind])
    rating = edit.add_mutually_exclusive_group()
    rating.add_argument("--rated-wh", type=_POSITIVE, help="energy of the cells")
    rating.add_argument("--rated-mah", type=_POSITIVE, help="capacity of the cells, see --cell-volts")
    edit.add_argument("--cell-volts", type=_number(1, 60), default=3.7, help="cell voltage for --rated-mah")
    edit.add_argument("--rated-output-wh", type=_POSITIVE, help="declared output energy, preferred if known")
    edit.add_argument("--meter-error-percent", type=_number(0, 50))
    edit.add_argument("--critical", action=argparse.BooleanOptionalAction, default=None,
                      help="use the earlier thresholds of critical peripherals")
    edit.add_argument("--low", type=_PERCENT, help="low threshold, percent")
    edit.add_argument("--critical-level", type=_PERCENT, help="critical threshold, percent")

    action = actions("cycle", cmd_cycle, "manual charge and discharge cycles")
    start = action("start", "take the starting snapshot")
    start.add_argument("--direction", choices=("discharge", "charge"), default="discharge")
    start.add_argument("--percent", type=_number(0, 100), help="default: 100 for discharge, 0 for charge")
    start.add_argument("--note")
    finish = action("finish", "take the final snapshot")
    finish.add_argument("--percent", type=_number(0, 100), help="default: 0 for discharge, 100 for charge")
    energy = finish.add_mutually_exclusive_group()
    energy.add_argument("--wh", type=_POSITIVE, help="measured energy")
    energy.add_argument("--mah", type=_POSITIVE, help="measured charge, needs --volts")
    finish.add_argument("--volts", type=_number(1, 60), help="average voltage at the meter")
    finish.add_argument("--temperature", type=_number(-40, 90), help="ambient temperature, C")
    finish.add_argument("--source", choices=ENERGY_SOURCES, default="manual",
                        help="who measured the energy; only usb_meter allows high confidence (default: %(default)s)")
    load = action("import", "add finished cycles from a CSV or JSON file")
    load.add_argument("file")
    load.add_argument("--source", choices=ENERGY_SOURCES, default="usb_meter",
                      help="for records without their own source (default: %(default)s)")
    action("cancel", "drop the open cycle")
    action("list", "list cycles", "optional")
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):  # None under pythonw
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "mah", None) is not None and args.volts is None:
        parser.error("--mah needs --volts: mAh has no meaning as energy without a voltage")
    try:
        return int(args.handler(args))
    except KeyboardInterrupt:
        return Exit.OK
    except BrokenPipeError:
        return Exit.ERROR
    except (StorageError, sqlite3.Error, OSError, ValueError) as exc:
        if args.json:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return Exit.NOT_FOUND if isinstance(exc, DeviceNotFound) else Exit.ERROR


if __name__ == "__main__":
    raise SystemExit(main())
