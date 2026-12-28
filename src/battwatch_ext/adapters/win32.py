"""ctypes access to cfgmgr32, hid.dll and XInput. Read-only."""

from __future__ import annotations

import ctypes as C
import struct
import uuid
from functools import lru_cache
from ctypes import wintypes as W

from .base import AdapterError
from .gamepad import PadRecord
from .hid import BATTERY_USAGES, HidRecord, HidValue
from .pnp import PnpNode
from .usb import UsbBattery, UsbRecord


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

_SERVICE = _key("a45c254e-df1c-4efd-8020-67d146a850e0", 6)
_ADDRESS = _key("a45c254e-df1c-4efd-8020-67d146a850e0", 30)  # port number for USB devices
_BUS_NAME = _key("540b947e-8b40-45bc-a8a2-6a0b894cbda2", 4)
_BUILTIN = _key("8c7ed206-3f8a-4827-b3ab-ae9e1faefc6c", 4)
_PROBLEM = _key("4340a6c5-93fa-4706-972c-7b648008a5a7", 3)

_cfg = C.WinDLL("cfgmgr32")
_cfg.CM_Get_Parent.argtypes = [C.POINTER(W.DWORD), W.DWORD, W.ULONG]
_cfg.CM_Get_Device_IDW.argtypes = [W.DWORD, C.c_void_p, W.ULONG, W.ULONG]
_cfg.CM_Locate_DevNodeW.argtypes = [C.POINTER(W.DWORD), W.LPCWSTR, W.ULONG]
_cfg.CM_Get_DevNode_PropertyW.argtypes = [
    W.DWORD, C.POINTER(_PropKey), C.POINTER(W.ULONG), C.c_void_p, C.POINTER(W.ULONG), W.ULONG]
_cfg.CM_Get_Device_ID_List_SizeW.argtypes = [C.POINTER(W.ULONG), W.LPCWSTR, W.ULONG]
_cfg.CM_Get_Device_ID_ListW.argtypes = [W.LPCWSTR, C.c_void_p, W.ULONG, W.ULONG]
_cfg.CM_Get_Device_Interface_List_SizeW.argtypes = [C.POINTER(W.ULONG), C.POINTER(_GUID), W.LPCWSTR, W.ULONG]
_cfg.CM_Get_Device_Interface_ListW.argtypes = [C.POINTER(_GUID), W.LPCWSTR, C.c_void_p, W.ULONG, W.ULONG]

_FILTER_ENUMERATOR = 1
_FILTER_PRESENT = 0x100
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


def _text(raw: bytes | None) -> str:
    return raw.decode("utf-16-le").rstrip("\0") if raw else ""


def _container(node: int) -> str | None:
    raw = _property(node, _CONTAINER)
    return str(uuid.UUID(bytes_le=raw)) if raw and len(raw) == 16 else None


def _interfaces(guid: _GUID, instance_id: str | None = None) -> list[str]:
    return _multi_sz(
        lambda size: _cfg.CM_Get_Device_Interface_List_SizeW(size, C.byref(guid), instance_id, 0),
        lambda buf, n: _cfg.CM_Get_Device_Interface_ListW(C.byref(guid), instance_id, buf, n, 0))


def _interface_node(path: str) -> int | None:
    return _locate(path[4:].rsplit("#", 1)[0].replace("#", "\\"))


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
                _text(name),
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
    node = _interface_node(path)
    container = _container(node) if node is not None else None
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
    return [_hid_record(p) for p in _interfaces(guid) if "vid_" in p.lower() or "{0000" in p]


# --- USB -----------------------------------------------------------------------------

_BATTERY_INTERFACE = _GUID.of("72631e54-78a4-11d0-bcf7-00aa00b7b32a")
_HUB_INTERFACE = _GUID.of("f18a0e88-c30c-11d0-8815-00a0c906bed8")
_BATTERY_TAG, _BATTERY_INFO, _BATTERY_STATUS = 0x294040, 0x294044, 0x29404C
_HUB_GET_DESCRIPTOR = 0x220410
_GENERIC_READ = 0x80000000
_UNKNOWN = 0xFFFFFFFF
_CAPACITY_RELATIVE = 0x40000000
_DISCHARGING, _CHARGING = 2, 4

_k32.DeviceIoControl.argtypes = [W.HANDLE, W.DWORD, C.c_void_p, W.DWORD, C.c_void_p, W.DWORD,
                                 C.POINTER(W.DWORD), C.c_void_p]


def _ioctl(path: str, calls):
    """Open `path`, run `calls(control)` and close it. OSError if any request fails."""
    handle = _k32.CreateFileW(path, _GENERIC_READ if "72631e54" in path.lower() else 0, 3, None, 3, 0, None)
    if handle in (None, W.HANDLE(-1).value):
        raise C.WinError(C.get_last_error())

    def control(code: int, data: bytes, size: int) -> bytes:
        out, returned = C.create_string_buffer(size), W.DWORD()
        if not _k32.DeviceIoControl(handle, code, data, len(data), out, size, C.byref(returned), None):
            raise C.WinError(C.get_last_error())
        return out.raw[: returned.value]
    try:
        return calls(control)
    finally:
        _k32.CloseHandle(handle)


def _read_battery(path: str) -> UsbBattery:
    def calls(control):
        tag = control(_BATTERY_TAG, struct.pack("<I", 0), 4)
        # BATTERY_QUERY_INFORMATION {tag, level, rate}; BATTERY_WAIT_STATUS with zero timeout.
        info = struct.unpack("<9I", control(_BATTERY_INFO, tag + bytes(8), 36))
        status = struct.unpack("<4I", control(_BATTERY_STATUS, tag + bytes(16), 16))
        return info, status
    info, status = _ioctl(path, calls)
    flags, design, full, cycles = info[0], info[3], info[4], info[8]
    state, capacity = status[0], status[1]
    known = lambda value: None if value == _UNKNOWN else value  # noqa: E731
    charging = True if state & _CHARGING else False if state & _DISCHARGING else None
    return UsbBattery(known(capacity), known(full), known(design), bool(flags & _CAPACITY_RELATIVE),
                      charging, known(cycles))


def _usb_batteries() -> dict[str, tuple[UsbBattery | None, str | None]]:
    """Batteries of external devices by container id; the internal one is on the ACPI bus."""
    result = {}
    for path in _interfaces(_BATTERY_INTERFACE):
        node = _interface_node(path) if "vid_" in path.lower() else None
        container = _container(node) if node is not None else None
        if container:
            try:
                result[container] = (_read_battery(path), None)
            except OSError as exc:
                result[container] = (None, str(exc))
    return result


@lru_cache(maxsize=256)
def _declared_power(instance_id: str) -> tuple[int, bool] | None:
    """(mA, self-powered) from the standard descriptors. Constant, so read once per process."""
    node, parent, port = _locate(instance_id), W.DWORD(), None
    if node is not None:
        port = _property(node, _ADDRESS)
    buffer = C.create_unicode_buffer(512)
    if not port or _cfg.CM_Get_Parent(C.byref(parent), node, 0) or _cfg.CM_Get_Device_IDW(parent, buffer, 512, 0):
        return None
    hubs = _interfaces(_HUB_INTERFACE, buffer.value)
    if not hubs:
        return None

    def calls(control):
        def descriptor(kind: int, size: int) -> bytes:
            head = port[:4] + struct.pack("<BBHHH", 0x80, 6, kind << 8, 0, size)
            return control(_HUB_GET_DESCRIPTOR, head + bytes(size), 12 + size)[12:]
        return descriptor(1, 18), descriptor(2, 9)
    try:
        device, config = _ioctl(hubs[0], calls)
    except OSError:
        return None  # optional information
    if len(device) < 4 or len(config) < 9:
        return None
    unit = 8 if device[3] >= 3 else 2  # bMaxPower is in 8 mA units from USB 3 on
    return config[8] * unit, bool(config[7] & 0x40)


def usb_records() -> list[UsbRecord]:
    batteries, records = _usb_batteries(), []
    flags = _FILTER_ENUMERATOR | _FILTER_PRESENT
    for instance_id in _multi_sz(
        lambda size: _cfg.CM_Get_Device_ID_List_SizeW(size, "USB", flags),
        lambda buf, n: _cfg.CM_Get_Device_ID_ListW("USB", buf, n, flags),
    ):
        node = _locate(instance_id)
        if node is None or "&MI_" in instance_id.upper():
            continue
        builtin = _property(node, _BUILTIN)
        problem = _property(node, _PROBLEM)
        container = _container(node)
        service = _text(_property(node, _SERVICE))
        external = not (builtin and builtin[0]) and not service.lower().startswith("usbhub")
        power = _declared_power(instance_id) if external else None
        battery, error = batteries.get(container, (None, None))
        records.append(UsbRecord(
            instance_id, _text(_property(node, _BUS_NAME)) or _text(_property(node, _NAME)), container,
            service, bool(builtin and builtin[0]), int.from_bytes(problem or b"", "little"),
            power[0] if power else None, power[1] if power else None, battery, error))
    return records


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
