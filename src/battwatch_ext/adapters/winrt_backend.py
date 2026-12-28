"""WinRT access: Bluetooth LE GATT and Windows.Gaming.Input. Needs the `winrt` extra."""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from uuid import UUID

from ..identity import normalize_mac
from .base import AdapterError, AdapterUnavailable
from .gamepad import PadRecord
from .gatt import GattRecord

try:
    from winrt.windows.devices.bluetooth import (
        BluetoothAddressType, BluetoothCacheMode, BluetoothConnectionStatus, BluetoothLEDevice)
    from winrt.windows.devices.bluetooth.genericattributeprofile import GattCommunicationStatus
    from winrt.windows.devices.enumeration import DeviceInformation
    from winrt.windows.gaming.input import RawGameController
    from winrt.windows.system.power import BatteryStatus
    import winrt.windows.devices.power  # noqa: F401  (type projection of BatteryReport)
    import winrt.windows.foundation.collections  # noqa: F401
    import winrt.windows.storage.streams  # noqa: F401
except ImportError as exc:
    _IMPORT_ERROR: ImportError | None = exc
else:
    _IMPORT_ERROR = None

_TIMEOUT = 10.0


def _uuid(short: int) -> UUID:
    return UUID(f"0000{short:04x}-0000-1000-8000-00805f9b34fb")


_SERVICE, _LEVEL, _LEVEL_STATUS, _HEALTH = map(_uuid, (0x180F, 0x2A19, 0x2BED, 0x2BE9))


def _require() -> None:
    if _IMPORT_ERROR:
        raise AdapterUnavailable(f"optional WinRT packages are missing ({_IMPORT_ERROR.name})")


def _check(result, what: str) -> None:
    if result.status != GattCommunicationStatus.SUCCESS:
        code = result.protocol_error
        suffix = f", ATT error 0x{code:02x}" if code is not None else ""
        raise AdapterError(f"{what}: {GattCommunicationStatus(result.status).name.lower()}{suffix}")


async def _read_battery(device, record: GattRecord) -> GattRecord:
    result = await device.get_gatt_services_for_uuid_async(_SERVICE)
    _check(result, "service discovery")
    services = list(result.services)
    levels, optional = [], {}
    try:
        for service in services:
            found = await service.get_characteristics_async()
            _check(found, "characteristic discovery")
            for item in found.characteristics:
                if item.uuid not in (_LEVEL, _LEVEL_STATUS, _HEALTH):
                    continue
                value = await item.read_value_with_cache_mode_async(BluetoothCacheMode.UNCACHED)
                if item.uuid == _LEVEL:
                    _check(value, "battery level read")
                    levels.append(bytes(value.value))
                elif value.status == GattCommunicationStatus.SUCCESS:
                    optional.setdefault(item.uuid, bytes(value.value))
    finally:
        for service in services:
            service.close()
    return replace(record, has_battery_service=bool(services), levels=levels,
                   level_status=optional.get(_LEVEL_STATUS), health_status=optional.get(_HEALTH))


async def _read_device(device_id: str, name: str) -> GattRecord:
    device = await BluetoothLEDevice.from_id_async(device_id)
    if device is None:  # paired, but Windows cannot open it now; the id ends with its address
        return GattRecord(normalize_mac(device_id.rsplit("-", 1)[-1]), name, random_address=None)
    try:
        record = GattRecord(
            normalize_mac(device.bluetooth_address), name or device.name,
            random_address=device.bluetooth_address_type == BluetoothAddressType.RANDOM,
            connected=device.connection_status == BluetoothConnectionStatus.CONNECTED,
            appearance=device.appearance.raw_value)
        if not record.connected:
            return record  # a GATT query would wake the radio and force a connection
        try:
            return await asyncio.wait_for(_read_battery(device, record), _TIMEOUT)
        except TimeoutError:
            return replace(record, error="timeout")
        except (AdapterError, OSError) as exc:
            return replace(record, error=str(exc))
    finally:
        device.close()


async def _read_all() -> list[GattRecord]:
    selector = BluetoothLEDevice.get_device_selector_from_pairing_state(True)
    found = await asyncio.wait_for(DeviceInformation.find_all_async_aqs_filter(selector), _TIMEOUT)
    return list(await asyncio.gather(*(_read_device(i.id, i.name) for i in found)))


def gatt_records() -> list[GattRecord]:
    _require()
    try:
        return asyncio.run(_read_all())
    except TimeoutError as exc:
        raise AdapterError("Bluetooth LE enumeration timed out") from exc


_pads_ready = False


def gamepad_records() -> list[PadRecord]:
    global _pads_ready
    _require()
    pads = list(RawGameController.raw_game_controllers)
    deadline = time.monotonic() + 1.0
    while not pads and not _pads_ready and time.monotonic() < deadline:
        time.sleep(0.1)  # the list fills asynchronously after its first use in a process
        pads = list(RawGameController.raw_game_controllers)
    _pads_ready = True

    records = []
    for pad in pads:
        record = PadRecord("wgi", pad.non_roamable_id, pad.display_name or "Gamepad", pad.is_wireless)
        try:
            report = pad.try_get_battery_report()
        except OSError as exc:
            records.append(replace(record, error=str(exc)))
            continue
        if report is not None:
            charging = {BatteryStatus.CHARGING: True, BatteryStatus.DISCHARGING: False}.get(report.status)
            record = replace(record, charging=charging,
                             remaining_mwh=report.remaining_capacity_in_milliwatt_hours,
                             full_mwh=report.full_charge_capacity_in_milliwatt_hours,
                             design_mwh=report.design_capacity_in_milliwatt_hours)
        records.append(record)
    return records
