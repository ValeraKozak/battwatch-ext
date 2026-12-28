# battwatch-ext

Battery level monitor and wear estimator for **external** devices on Windows: Bluetooth
headsets and HID, USB HID, gamepads and power banks. It says "unavailable" when the data does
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
battwatch-ext tray                     # same polling with a tray icon
battwatch-ext history buds --days 7
battwatch-ext anomalies
battwatch-ext wear
battwatch-ext export --format csv -o history.csv
```

Thresholds: mice, keyboards and headsets warn at 25% and 10%, other devices at 15% and 5%.
Change them with `profile set DEVICE --low 30 --critical-level 15` or `--critical/--no-critical`.
Each level is reported once until the battery recovers; critical repeats every 6 hours.

### Power bank: measure the real capacity

Ordinary power banks send no telemetry, so use a USB meter:

```powershell
battwatch-ext device add "My Power Bank"
battwatch-ext profile set "My Power Bank" --rated-mah 10000   # or --rated-output-wh from the label
battwatch-ext cycle start "My Power Bank"                     # fully charged
battwatch-ext cycle finish "My Power Bank" --wh 25.7 --temperature 22   # after it switched off
battwatch-ext wear "My Power Bank"
```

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
| Power bank, USB-PD | none | manual cycles |

- Windows keeps showing the last percentage of a disconnected headset. It is marked `stale` and
  is not used for alerts, jumps or wear.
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
