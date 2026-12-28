"""Tray icon. Sleeps between polls; polls less often while all devices are offline."""

from __future__ import annotations

import ctypes
import sys
import threading
import time

import pystray
from PIL import Image, ImageDraw

from .adapters import Adapter
from .models import Status
from .service import DEFAULT_INTERVAL, Pace, PollResult, poll
from .storage import Storage

_COLORS = {"ok": "#2e9e5b", "low": "#e0a100", "critical": "#d13438", "none": "#8a8a8a"}
_LEVELS = {"empty": 5, "low": 25, "medium": 60, "full": 100}


_LINKS = {"bt_classic": "Bluetooth", "bt_le": "Bluetooth LE", "usb": "USB", "usb_hid": "USB"}


def _via(reading) -> str:
    names = dict.fromkeys(_LINKS.get(t, t) for t in reading.connection.split("+"))
    return " + ".join(names)


def summary(result: PollResult | None) -> tuple[str, list[str], int | None]:
    """Return (tooltip, menu lines, lowest live level)."""
    if result is None:
        return "battwatch-ext: starting", ["Reading devices..."], None
    lines, live = [], []
    for r in result.readings:
        value = f"{r.percent}%" if r.percent is not None else r.level or "level unknown"
        if r.status is Status.OK:
            if r.percent is not None or r.level:
                live.append((r.percent if r.percent is not None else _LEVELS.get(r.level, 100), r.device.name, value))
            lines.append(f"{r.device.name}: {value}{', charging' if r.charging else ''} ({_via(r)})")
        elif r.status is Status.STALE:
            lines.append(f"{r.device.name}: offline, last known {value}")
        elif r.status is Status.DISCONNECTED:
            lines.append(f"{r.device.name}: offline")
        elif r.status is Status.ERROR:
            lines.append(f"{r.device.name}: read error")
        elif r.status is Status.UNSUPPORTED and r.links and "stale" in r.links.values():
            lines.append(f"{r.device.name}: connected, level unknown ({_via(r)})")
        # Other unsupported devices would only add noise here; `scan` lists them.
    live.sort()
    tooltip = "\n".join(f"{name}: {value}" for _, name, value in live) or "No live battery data"
    return tooltip[:127], lines or ["No battery devices"], live[0][0] if live else None


def draw_icon(level: int | None) -> Image.Image:
    state = "none" if level is None else "critical" if level <= 10 else "low" if level <= 25 else "ok"
    image = Image.new("RGBA", (64, 64))
    pen = ImageDraw.Draw(image)
    pen.rounded_rectangle((12, 10, 52, 62), 8, fill="#202020", outline="white", width=4)
    pen.rectangle((24, 2, 40, 10), fill="white")
    if level is None:
        pen.line((22, 36, 42, 36), fill=_COLORS[state], width=6)
    else:
        pen.rectangle((18, 56 - round(40 * max(level, 5) / 100), 46, 56), fill=_COLORS[state])
    return image


class TrayApp:
    def __init__(self, adapters: list[Adapter], db: str | None = None,
                 interval: float = DEFAULT_INTERVAL, usage_profile: str | None = None):
        self._adapters, self._db, self._usage = adapters, db, usage_profile
        self._pace = Pace(interval)
        self._wake, self._stopping = threading.Event(), False
        self._lines, self._shown = summary(None)[1], None
        self.polls = 0
        self.icon = pystray.Icon("battwatch-ext", draw_icon(None), summary(None)[0],
                                 pystray.Menu(self._menu))

    def _menu(self):
        for line in self._lines:
            yield pystray.MenuItem(line.replace("&", "&&"), None, enabled=False)
        yield pystray.Menu.SEPARATOR
        yield pystray.MenuItem("Refresh now", lambda: self._wake.set(), default=True)
        yield pystray.MenuItem("Quit", lambda: self.stop())

    def _show(self, result: PollResult) -> None:
        tooltip, lines, level = summary(result)
        if (tooltip, lines, level) == self._shown:
            return  # nothing changed: no redraw
        self._shown, self._lines = (tooltip, lines, level), lines
        self.icon.icon, self.icon.title = draw_icon(level), tooltip
        self.icon.update_menu()

    def _loop(self, icon) -> None:
        icon.visible = True
        try:
            with Storage(self._db) as store:  # SQLite connections belong to one thread
                while not self._stopping:
                    self._wake.clear()
                    delay = self._pace.interval
                    try:
                        result = poll(self._adapters, store, time.time(), self._usage)
                    except Exception as exc:  # keep the icon alive, show the problem
                        self._lines, self._shown = [f"Error: {exc}"], None
                        icon.title = f"battwatch-ext error: {exc}"[:127]
                        icon.update_menu()
                    else:
                        delay = self._pace.next(result.online)
                        self._show(result)
                        for alert in result.alerts:
                            icon.notify(alert.message[:255], "Battery")
                    self.polls += 1
                    if not self._stopping:
                        self._wake.wait(delay)
        except Exception as exc:
            icon.title = f"battwatch-ext error: {exc}"[:127]
            self._lines = [f"Error: {exc}"]
            icon.update_menu()

    def stop(self) -> None:
        self._stopping = True
        self._wake.set()
        self.icon.stop()

    def run(self) -> None:
        self.icon.run(setup=self._loop)


def _single_instance():
    """Return a mutex handle, or None if another tray already holds it."""
    if sys.platform != "win32":
        return True
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.restype = ctypes.c_void_p
    handle = kernel.CreateMutexW(None, False, "Local\\battwatch-ext-tray")
    return None if ctypes.get_last_error() == 183 else handle  # ERROR_ALREADY_EXISTS


def run(adapters: list[Adapter], db: str | None, interval: float, usage_profile: str | None) -> bool:
    if _single_instance() is None:
        return False
    TrayApp(adapters, db, interval, usage_profile).run()
    return True
