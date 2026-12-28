# Architecture

```
OS / device ── backend (raw records) ── parser (pure) ── Reading ──┬─ storage (SQLite)
                     ▲                                             ├─ alerts ── CLI / tray
               mock fixtures                                       └─ wear, anomalies (on demand)
```

| Module | Responsibility |
|---|---|
| `models.py` | `Device`, `Reading`, statuses |
| `identity.py` | stable ids, MAC randomization |
| `adapters/` | one adapter per source; only `win32.py` and `winrt_backend.py` touch the OS |
| `storage.py` | history, device profiles, manual cycles, alert state, export |
| `meter.py` | import of measured cycles from CSV/JSON |
| `wear.py` | `wear_reported` / `wear_estimated` / `unavailable` |
| `anomalies.py` | jump detection, computed from history |
| `alerts.py` | thresholds, hysteresis, deduplication |
| `service.py` | one poll: read, merge, store, alert; shared by the CLI and the tray |
| `cli.py`, `tray.py` | interfaces; the CLI never imports GUI packages |

## Rules

- A percentage cached by the OS for an offline device is `stale`: displayed, but never
  used for trends, anomalies or alerts.
- Any connected state outranks `stale` when sources are merged, so a Bluetooth cache never
  hides or fills in the state of a wired link.
- Every reading stores its transport. Jumps and discharge sessions never span two transports.
- Schema changes are additive migrations keyed by `PRAGMA user_version`.
- Devices with an `ephemeral` id (rotating MAC, XInput slot) are displayed, not stored.
- Adapters only read. USB descriptors are standard requests made through the hub driver; no
  vendor-specific commands are ever sent to a device.
- An adapter failure becomes an error entry and does not stop the other adapters.
