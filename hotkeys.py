from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import time
from typing import Callable

from PySide6.QtCore import QAbstractNativeEventFilter, QObject, QTimer, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication

logger = logging.getLogger("mumu_translate")

WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000

VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12

_SPECIAL_VK: dict[str, int] = {
    **{f"F{i}": 0x6F + i for i in range(1, 13)},
    "INSERT": 0x2D,
    "INS": 0x2D,
    "DELETE": 0x2E,
    "DEL": 0x2E,
    "HOME": 0x24,
    "END": 0x23,
    "PAGEUP": 0x21,
    "PGUP": 0x21,
    "PAGEDOWN": 0x22,
    "PGDN": 0x22,
    "PAUSE": 0x13,
    "SPACE": 0x20,
    "TAB": 0x09,
    "ENTER": 0x0D,
    "ESC": 0x1B,
    "`": 0xC0,
    "TILDE": 0xC0,
}

_QT_KEY_NAMES: dict[int, str] = {
    **{getattr(Qt, f"Key_F{i}"): f"F{i}" for i in range(1, 13)},
    Qt.Key_Insert: "Insert",
    Qt.Key_Delete: "Delete",
    Qt.Key_Home: "Home",
    Qt.Key_End: "End",
    Qt.Key_PageUp: "PageUp",
    Qt.Key_PageDown: "PageDown",
    Qt.Key_Pause: "Pause",
    Qt.Key_Space: "Space",
    Qt.Key_Tab: "Tab",
    Qt.Key_QuoteLeft: "`",
}


def parse_hotkey(spec: str) -> tuple[int, int] | None:
    """Convert a hotkey string like 'F8' or 'Ctrl+Shift+F3' into (win32_mod_mask, vk_code)."""
    clean = spec.strip()
    if not clean:
        return None
    parts = [p.strip().upper() for p in clean.split("+") if p.strip()]
    if not parts:
        return None

    mods = 0
    key_token = parts[-1]
    for mod in parts[:-1]:
        if mod in ("CTRL", "CONTROL"):
            mods |= MOD_CONTROL
        elif mod == "ALT":
            mods |= MOD_ALT
        elif mod == "SHIFT":
            mods |= MOD_SHIFT
        else:
            return None

    if key_token in _SPECIAL_VK:
        return mods, _SPECIAL_VK[key_token]
    if len(key_token) == 1 and ("A" <= key_token <= "Z" or "0" <= key_token <= "9"):
        return mods, ord(key_token)
    return None


def qt_key_event_to_hotkey(event: QKeyEvent) -> str | None:
    """Convert a Qt key press event into a normalized hotkey string, or None if modifier-only."""
    key = event.key()
    if key in (Qt.Key_Control, Qt.Key_Shift, Qt.Key_Alt, Qt.Key_Meta, Qt.Key_unknown):
        return None

    if key in _QT_KEY_NAMES:
        base_name = _QT_KEY_NAMES[key]
    elif Qt.Key_A <= key <= Qt.Key_Z or Qt.Key_0 <= key <= Qt.Key_9:
        base_name = chr(key)
    else:
        return None

    mods = event.modifiers()
    parts: list[str] = []
    if mods & Qt.ControlModifier:
        parts.append("Ctrl")
    if mods & Qt.AltModifier:
        parts.append("Alt")
    if mods & Qt.ShiftModifier:
        parts.append("Shift")
    parts.append(base_name)
    spec = "+".join(parts)
    return spec if parse_hotkey(spec) is not None else None


class _HotkeyNativeFilter(QAbstractNativeEventFilter):
    def __init__(self, on_hotkey_id: Callable[[int], None]) -> None:
        super().__init__()
        self._on_hotkey_id = on_hotkey_id

    def nativeEventFilter(self, event_type, message):  # noqa: N802
        if event_type in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_HOTKEY:
                self._on_hotkey_id(int(msg.wParam))
        return False, 0


class GlobalHotkeyManager(QObject):
    """Registers and polls global hotkeys (works even when focus is inside MuMu/games)."""

    def __init__(self, hwnd: int, app: QApplication) -> None:
        super().__init__()
        self._hwnd = hwnd
        self._app = app
        self._bindings: dict[int, tuple[int, int, str, Callable[[], None]]] = {}
        self._last_fire: dict[int, float] = {}
        self._prev_down: dict[int, bool] = {}
        self._enabled: bool = True

        self._filter = _HotkeyNativeFilter(self._fire_by_id)
        self._app.installNativeEventFilter(self._filter)

        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._poll_async_keys)
        self._timer.start()

    def apply_hotkeys(self, mapping: dict[int, tuple[str, Callable[[], None]]]) -> None:
        self._unregister_all()
        self._bindings.clear()
        self._prev_down.clear()

        for hk_id, (spec, cb) in mapping.items():
            parsed = parse_hotkey(spec)
            if not parsed:
                logger.warning("[HOTKEY] Bo qua phim tat khong hop le id=%d spec=%r", hk_id, spec)
                continue
            mods, vk = parsed
            ok = bool(
                ctypes.windll.user32.RegisterHotKey(
                    self._hwnd, hk_id, mods | MOD_NOREPEAT, vk
                )
            )
            self._bindings[hk_id] = (mods, vk, spec, cb)
            self._prev_down[hk_id] = False
            logger.info("[HOTKEY] id=%d spec=%s RegisterHotKey=%s", hk_id, spec, ok)

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = enabled
        self._prev_down.clear()

    def _fire_by_id(self, hk_id: int) -> None:
        if not self._enabled:
            return
        entry = self._bindings.get(hk_id)
        if not entry:
            return
        now = time.monotonic()
        if now - self._last_fire.get(hk_id, 0.0) < 0.28:
            return
        self._last_fire[hk_id] = now
        entry[3]()

    def _is_mod_down(self, vk: int) -> bool:
        return bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)

    def _poll_async_keys(self) -> None:
        ctrl = self._is_mod_down(VK_CONTROL)
        alt = self._is_mod_down(VK_MENU)
        shift = self._is_mod_down(VK_SHIFT)

        for hk_id, (mods, vk, _spec, _cb) in list(self._bindings.items()):
            key_down = bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)
            mods_match = (
                ctrl == bool(mods & MOD_CONTROL)
                and alt == bool(mods & MOD_ALT)
                and shift == bool(mods & MOD_SHIFT)
            )
            now_active = key_down and mods_match
            if now_active and not self._prev_down.get(hk_id, False):
                self._fire_by_id(hk_id)
            self._prev_down[hk_id] = now_active

    def _unregister_all(self) -> None:
        for hk_id in list(self._bindings.keys()):
            ctypes.windll.user32.UnregisterHotKey(self._hwnd, hk_id)

    def cleanup(self) -> None:
        self._timer.stop()
        self._unregister_all()
        self._app.removeNativeEventFilter(self._filter)
