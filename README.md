# battwatch-ext

Battery level monitor and wear estimator for **external** devices on Windows: Bluetooth
headsets and HID, USB devices, gamepads and power banks. It says "unavailable" when the data does
not allow a conclusion.

## Install

Python 3.12 or newer, Windows 10/11.

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[winrt,tray,dev]"
```

`winrt` enables Bluetooth LE GATT and per-controller gamepad data, `tray` the tray icon. The
CLI also works without both.

## Use

```powershell
battwatch-ext diagnose                 # what each source sees; no database access
battwatch-ext scan --json              # one reading, stored in history
battwatch-ext watch --usage-profile anc-vol50
battwatch-ext watch --once             # one poll with storage and alerts, for Task Scheduler
battwatch-ext tray                     # same polling with a tray icon
battwatch-ext history buds --days 7
battwatch-ext anomalies
battwatch-ext wear
battwatch-ext export --format csv -o history.csv
```

Thresholds: mice, keyboards and headsets warn at 25% and 10%, other devices at 15% and 5%.
Change them with `profile set DEVICE --low 30 --critical-level 15` or `--critical/--no-critical`.
`watch` (also with `--once`) and `tray` send alerts; `scan` only reads and stores.
The CLI prints alerts to stderr; only the tray shows Windows notifications. In Task Scheduler,
redirect stderr to a file and expect exit code 4 whenever all devices are offline.
Each level is reported once until the battery recovers; critical repeats every 6 hours.

### Power bank: measure the real capacity

Ordinary power banks send no telemetry, so use a USB meter:

```powershell
battwatch-ext device add "My Power Bank"
battwatch-ext profile set "My Power Bank" --rated-mah 10000   # or --rated-output-wh from the label
battwatch-ext cycle start "My Power Bank"                     # fully charged
battwatch-ext cycle finish "My Power Bank" --wh 25.7 --source usb_meter --temperature 22
battwatch-ext wear "My Power Bank"
```

Finish the cycle after the bank has switched off. `--source usb_meter` states that an instrument
measured the energy; the default `manual` limits confidence to `medium`.

Cycles recorded elsewhere can be loaded from CSV (`,` or `;`) or a JSON list. Reading the same
file again adds nothing, and one bad record rejects the whole file:

```powershell
battwatch-ext cycle import "My Power Bank" cycles.csv
```

```csv
started;ended;start_percent;end_percent;wh;mah;volts;temperature_c;source
2026-11-01T10:00;2026-11-01T15:00;100;0;25,7;;;22;usb_meter
2026-11-08T10:00;2026-11-08T15:00;100;0;;5150;5,0;21;
```

Give either `wh`, or `mah` with `volts`. Without `source` the record counts as `usb_meter`.
This is a table of finished cycles, not the raw voltage/current log of a meter.

### Wired and wireless modes

The TRANSPORT column (`connection` in JSON) shows the link in use: `bt_classic`, `bt_le`,
`usb_hid`, `usb`, or several joined with `+`. A headset has different ids over Bluetooth and
over cable. Run `scan` once in each mode, then join them:

```powershell
battwatch-ext device alias "My Headset" "My Headset USB"
```

This merges their history and cannot be undone. While the cable is connected, the cached
Bluetooth level is not shown; `links` in JSON lists the state of each link. A level change
between two transports is not treated as a jump.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | success |
| 1 | error |
| 2 | wrong arguments |
| 3 | no devices |
| 4 | no usable data (offline, only a percentage for `wear`, empty history) |
| 5 | a source or device query failed; the remaining data is still printed |
| 6 | no such stored device |
| 7 | optional package is missing |
| 10 | `scan --check`: a device is at its critical level |

## What to expect

| Device | Level | Health |
|---|---|---|
| Bluetooth headset (Hands-Free) | percent, often in steps of 10 | none, runtime trend only |
| Bluetooth LE with Battery Service | percent | only if the optional 0x2BE9 characteristic exists |
| USB HID with standard battery usages | percent | sometimes full/design capacity |
| Wireless dongle with a vendor protocol | unsupported | none |
| Gamepad | percent, or four coarse levels in XInput | sometimes full/design capacity |
| Other USB devices | only with a Windows battery interface | sometimes full/design capacity |
| Power bank, USB-PD | none | measured cycles |

- The `usb` source shows that a device is connected, not that it is charging: Windows does not
  report this for ordinary devices. `charging` appears only if the device itself says so.
  `declared_max_ma` in JSON is the limit from the USB descriptor, not a measured current.
- For a wireless dongle, `usb_hid` describes the dongle, not the headset or mouse behind it.
- A charge-only cable, or a power bank without a data connection, is invisible to Windows.
- Windows keeps showing the last percentage of a disconnected headset. It is marked `stale` and
  is not used for alerts, jumps, wear or the tray tooltip. History and exports keep one `stale`
  row per disconnection as a marker, so filter by `status = ok` when analysing exported data.
- `ok` means that the device is connected. Windows does not say when the headset last sent its
  level, so right after connecting the value may still be the previous one.
- A device type that was guessed wrong can be set by hand: `profile set DEVICE --kind audio`.
- While everything is offline the polling delay grows to 15 minutes, so a reconnected device may
  appear with that delay. "Refresh now" in the tray menu reads at once.
- History is stored in `%LOCALAPPDATA%\battwatch-ext\history.db` (`--db` or `BATTWATCH_DB`
  override it). It contains device names and MAC addresses; so do exports.
- If a device changes its address, join both ids: `battwatch-ext device alias DEVICE OTHER_ID`.

The wear formulas and their limits are described in [docs/WEAR_MODEL.md](docs/WEAR_MODEL.md),
the code layout in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Tests

```powershell
python -m pytest
battwatch-ext scan --mock tests/fixtures/mixed.json --db "$env:TEMP\battwatch-demo.db"
```

Tests use JSON fixtures and need no hardware.
