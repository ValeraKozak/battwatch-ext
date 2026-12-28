"""ctypes access to cfgmgr32, hid.dll and XInput. Read-only."""

from __future__ import annotations

import ctypes as C
import uuid
from ctypes import wintypes as W

from .base import AdapterError
from .gamepad import PadRecord
from .hid import BATTERY_USAGES, HidRecord, HidValue
from .pnp import PnpNode


class _GUID(C.Structure):
    _fields_ = [("raw", C.c_ubyte * 16)]

    @classmethod
    def of(cls, text: str) -> _GUID:
        return cls((C.c_ubyte * 16)(*uuid.UUID(text).bytes_le))


class _PropKey(C.Structure):
    _fields_ = [("fmtid", _GUID), ("pid", C.c_ulong)]


def _key(fmtid: str, pid: int) -> _PropKey:
    return _PropKey(_GUID.of(fmtid), pid)


_BATTERY = _key("104ea319-6ee2-4701-bd47-8ddbf425bbe5", 2)
_CONNECTED = _key("83da6326-97a6-4088-9453-a1923f573b29", 15)
_NAME = _key("b725f130-47ef-101a-a5f1-02608c9eebac", 10)
_CONTAINER = _key("8c7ed206-3f8a-4827-b3ab-ae9e1faefc6c", 2)

_cfg = C.WinDLL("cfgmgr32")
_cfg.CM_Locate_DevNodeW.argtypes = [C.POINTER(W.DWORD), W.LPCWSTR, W.ULONG]
_cfg.CM_Get_DevNode_PropertyW.argtypes = [
    W.DWORD, C.POINTER(_PropKey), C.POINTER(W.ULONG), C.c_void_p, C.POINTER(W.ULONG), W.ULONG]
_cfg.CM_Get_Device_ID_List_SizeW.argtypes = [C.POINTER(W.ULONG), W.LPCWSTR, W.ULONG]
_cfg.CM_Get_Device_ID_ListW.argtypes = [W.LPCWSTR, C.c_void_p, W.ULONG, W.ULONG]
_cfg.CM_Get_Device_Interface_List_SizeW.argtypes = [C.POINTER(W.ULONG), C.POINTER(_GUID), W.LPCWSTR, W.ULONG]
_cfg.CM_Get_Device_Interface_ListW.argtypes = [C.POINTER(_GUID), W.LPCWSTR, C.c_void_p, W.ULONG, W.ULONG]

_FILTER_ENUMERATOR = 1
_LOCATE_PHANTOM = 1  # also resolve paired devices that are currently absent


def _multi_sz(size_call, list_call) -> list[str]:
    for _ in range(3):  # the list may grow between the two calls
        size = W.ULONG()
        if size_call(C.byref(size)):
            return []  # enumerator does not exist: no such devices
        buffer = C.create_unicode_buffer(size.value)
        code = list_call(buffer, size.value)
        if code == 0:
            return [item for item in buffer[:].split("\0") if item]
    raise AdapterError(f"device enumeration failed, CONFIGRET 0x{code:x}")


def _locate(instance_id: str) -> int | None:
    node = W.DWORD()
    code = _cfg.CM_Locate_DevNodeW(C.byref(node), instance_id, _LOCATE_PHANTOM)
    return None if code else node.value


def _property(node: int, key: _PropKey) -> bytes | None:
    buffer = C.create_string_buffer(1024)
    kind, size = W.ULONG(), W.ULONG(len(buffer))
    code = _cfg.CM_Get_DevNode_PropertyW(node, C.byref(key), C.byref(kind), buffer, C.byref(size), 0)
    return None if code or not size.value else buffer.raw[: size.value]


def bluetooth_nodes() -> list[PnpNode]:
    nodes = []
    for enumerator in ("BTHENUM", "BTHLE", "BTHLEDEVICE"):
        for instance_id in _multi_sz(
            lambda size: _cfg.CM_Get_Device_ID_List_SizeW(size, enumerator, _FILTER_ENUMERATOR),
            lambda buf, n: _cfg.CM_Get_Device_ID_ListW(enumerator, buf, n, _FILTER_ENUMERATOR),
        ):
            node = _locate(instance_id)
            if node is None:
                continue
            battery, connected, name = (_property(node, k) for k in (_BATTERY, _CONNECTED, _NAME))
            nodes.append(PnpNode(
                instance_id,
                name.decode("utf-16-le").rstrip("\0") if name else "",
                battery[0] if battery else None,
                bool(connected[0]) if connected else None))
    return nodes


# --- HID -----------------------------------------------------------------------------

class _Caps(C.Structure):
    _fields_ = [("usage", W.USHORT), ("usage_page", W.USHORT), ("input_len", W.USHORT),
                ("output_len", W.USHORT), ("feature_len", W.USHORT), ("reserved", W.USHORT * 17),
                ("link_nodes", W.USHORT), ("input_buttons", W.USHORT), ("input_values", W.USHORT),
                ("input_indices", W.USHORT), ("output_buttons", W.USHORT), ("output_values", W.USHORT),
                ("output_indices", W.USHORT), ("feature_buttons", W.USHORT),
                ("feature_values", W.USHORT), ("feature_indices", W.USHORT)]


class _ValueCaps(C.Structure):
    _fields_ = [("usage_page", W.USHORT), ("report_id", C.c_ubyte), ("is_alias", C.c_ubyte),
                ("bit_field", W.USHORT), ("link_collection", W.USHORT), ("link_usage", W.USHORT),
                ("link_usage_page", W.USHORT), ("flags", C.c_ubyte * 6), ("bit_size", W.USHORT),
                ("report_count", W.USHORT), ("reserved", W.USHORT * 5), ("units_exp", W.ULONG),
                ("units", W.ULONG), ("logical_min", W.LONG), ("logical_max", W.LONG),
                ("physical_min", W.LONG), ("physical_max", W.LONG), ("range", W.USHORT * 8)]


assert C.sizeof(_Caps) == 64 and C.sizeof(_ValueCaps) == 72

_hid = C.WinDLL("hid")
_hid.HidD_GetPreparsedData.argtypes = [W.HANDLE, C.POINTER(C.c_void_p)]
_hid.HidD_FreePreparsedData.argtypes = [C.c_void_p]
_hid.HidP_GetCaps.argtypes = [C.c_void_p, C.POINTER(_Caps)]
_hid.HidP_GetValueCaps.argtypes = [C.c_int, C.c_void_p, C.POINTER(W.USHORT), C.c_void_p]
_hid.HidP_GetUsageValue.argtypes = [C.c_int, W.USHORT, W.USHORT, W.USHORT, C.POINTER(W.ULONG),
                                    C.c_void_p, C.c_void_p, W.ULONG]
for _f in ("HidD_GetProductString", "HidD_GetSerialNumberString", "HidD_GetInputReport", "HidD_GetFeature"):
    getattr(_hid, _f).argtypes = [W.HANDLE, C.c_void_p, W.ULONG]
    getattr(_hid, _f).restype = C.c_ubyte
_hid.HidD_GetPreparsedData.restype = C.c_ubyte

_k32 = C.WinDLL("kernel32", use_last_error=True)
_k32.CreateFileW.argtypes = [W.LPCWSTR, W.DWORD, W.DWORD, C.c_void_p, W.DWORD, W.DWORD, W.HANDLE]
_k32.CreateFileW.restype = W.HANDLE
_k32.CloseHandle.argtypes = [W.HANDLE]

_HIDP_SUCCESS = 0x00110000
_INPUT, _FEATURE = 0, 2


def _hid_string(function, handle) -> str | None:
    buffer = C.create_unicode_buffer(127)
    return buffer.value.strip() or None if function(handle, buffer, C.sizeof(buffer)) else None


def _battery_values(handle, preparsed, caps: _Caps) -> list[HidValue]:
    result = []
    for report_type, count, length, read in (
        (_INPUT, caps.input_values, caps.input_len, _hid.HidD_GetInputReport),
        (_FEATURE, caps.feature_values, caps.feature_len, _hid.HidD_GetFeature),
    ):
        if not count:
            continue
        items, number = (_ValueCaps * count)(), W.USHORT(count)
        if _hid.HidP_GetValueCaps(report_type, items, C.byref(number), preparsed) != _HIDP_SUCCESS:
            continue
        for item in items[: number.value]:
            usage = item.range[0]
            if (item.usage_page, usage) not in BATTERY_USAGES:
                continue
            report = C.create_string_buffer(length)
            report[0] = item.report_id
            raw, value = W.ULONG(), None
            if read(handle, report, length) and _hid.HidP_GetUsageValue(
                    report_type, item.usage_page, item.link_collection, usage,
                    C.byref(raw), preparsed, report, length) == _HIDP_SUCCESS:
                value = raw.value
            result.append(HidValue(item.usage_page, usage, value, item.logical_min, item.logical_max))
    return result


def _hid_record(path: str) -> HidRecord:
    instance_id = path[4:].rsplit("#", 1)[0].replace("#", "\\")
    node = _locate(instance_id)
    raw = _property(node, _CONTAINER) if node is not None else None
    container = str(uuid.UUID(bytes_le=raw)) if raw and len(raw) == 16 else None
    # Zero access rights: enough for queries, and works for devices opened by the system.
    handle = _k32.CreateFileW(path, 0, 3, None, 3, 0, None)
    if handle in (None, W.HANDLE(-1).value):
        return HidRecord(path, container=container,
                         error=f"cannot open HID device, error {C.get_last_error()}")
    preparsed = C.c_void_p()
    try:
        product = _hid_string(_hid.HidD_GetProductString, handle) or ""
        serial = _hid_string(_hid.HidD_GetSerialNumberString, handle)
        if not _hid.HidD_GetPreparsedData(handle, C.byref(preparsed)):
            return HidRecord(path, product, serial, container, error="no HID report descriptor")
        caps = _Caps()
        _hid.HidP_GetCaps(preparsed, C.byref(caps))
        return HidRecord(path, product, serial, container, caps.usage_page, caps.usage,
                         _battery_values(handle, preparsed, caps))
    finally:
        if preparsed:
            _hid.HidD_FreePreparsedData(preparsed)
        _k32.CloseHandle(handle)


def hid_records() -> list[HidRecord]:
    guid = _GUID()
    _hid.HidD_GetHidGuid(C.byref(guid))
    paths = _multi_sz(
        lambda size: _cfg.CM_Get_Device_Interface_List_SizeW(size, C.byref(guid), None, 0),
        lambda buf, n: _cfg.CM_Get_Device_Interface_ListW(C.byref(guid), None, buf, n, 0))
    return [_hid_record(p) for p in paths if "vid_" in p.lower() or "{0000" in p]


# --- XInput --------------------------------------------------------------------------

class _XBattery(C.Structure):
    _fields_ = [("type", C.c_ubyte), ("level", C.c_ubyte)]


def xinput_records() -> list[PadRecord]:
    try:
        query = C.WinDLL("xinput1_4").XInputGetBatteryInformation
    except OSError as exc:
        raise AdapterError(f"XInput is not available: {exc}") from exc
    records = []
    for slot in range(4):
        info = _XBattery()
        if query(slot, 0, C.byref(info)) == 0 and info.type != 0:
            records.append(PadRecord("xinput", str(slot), f"XInput controller {slot + 1}",
                                     info.type != 1, xinput_type=info.type, xinput_level=info.level))
    return records
