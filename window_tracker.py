from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import os

user32 = ctypes.windll.user32
dwmapi = ctypes.windll.dwmapi

DWMWA_EXTENDED_FRAME_BOUNDS = 9
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WDA_EXCLUDEFROMCAPTURE = 0x00000011
_OWN_PID = os.getpid()
_IGNORED_TITLES = {
    "Program Manager",
    "Windows Input Experience",
    "Microsoft Text Input Application",
    "Default IME",
    "MSCTFIME UI",
}


def enable_dpi_awareness() -> None:
    """Enable Per-Monitor V2 DPI awareness so screen capture and Qt overlay match 1:1."""
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass


def make_window_click_through(hwnd: int) -> None:
    """Apply WS_EX_LAYERED | WS_EX_TRANSPARENT so mouse clicks pass through to MuMu."""
    ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    user32.SetWindowLongW(
        hwnd,
        GWL_EXSTYLE,
        ex_style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW,
    )


def exclude_window_from_capture(hwnd: int) -> bool:
    """Hide window from screen capture (mss/BitBlt) while keeping it visible on monitor."""
    try:
        return bool(user32.SetWindowDisplayAffinity(wintypes.HWND(hwnd), WDA_EXCLUDEFROMCAPTURE))
    except Exception:
        return False


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    title: str
    left: int
    top: int
    width: int
    height: int


def _get_window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    rect = wintypes.RECT()
    hr = dwmapi.DwmGetWindowAttribute(
        wintypes.HWND(hwnd),
        wintypes.DWORD(DWMWA_EXTENDED_FRAME_BOUNDS),
        ctypes.byref(rect),
        ctypes.sizeof(rect),
    )
    if hr != 0:
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
    w = rect.right - rect.left
    h = rect.bottom - rect.top
    if w <= 50 or h <= 50:
        return None
    return rect.left, rect.top, w, h


def _get_window_pid(hwnd: int) -> int:
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def _get_window_title(hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def list_visible_windows(exclude_top_px: int = 38, min_width: int = 240, min_height: int = 160) -> list[WindowInfo]:
    """List all visible non-system desktop windows, excluding our own process."""
    windows: list[WindowInfo] = []
    fg_hwnd = int(user32.GetForegroundWindow())

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def enum_cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return True
        if _get_window_pid(hwnd) == _OWN_PID:
            return True
        title = _get_window_title(hwnd)
        if not title or title in _IGNORED_TITLES:
            return True
        bounds = _get_window_rect(hwnd)
        if not bounds:
            return True
        left, top, w, h = bounds
        if w < min_width or h < min_height:
            return True

        adj_top = top + max(0, exclude_top_px)
        adj_h = max(50, h - max(0, exclude_top_px))
        windows.append(
            WindowInfo(
                hwnd=int(hwnd),
                title=title,
                left=left,
                top=adj_top,
                width=w,
                height=adj_h,
            )
        )
        return True

    user32.EnumWindows(enum_cb, 0)
    # Put active foreground window first, then sort by area
    windows.sort(key=lambda m: (m.hwnd == fg_hwnd, m.width * m.height), reverse=True)
    return windows


def find_emulator_window(keywords: list[str], exclude_top_px: int = 38) -> WindowInfo | None:
    """Find the active or largest visible emulator window matching any keyword."""
    lowered = [kw.lower() for kw in keywords if kw.strip()]
    fg_hwnd = int(user32.GetForegroundWindow())
    matches = [
        win for win in list_visible_windows(exclude_top_px=exclude_top_px)
        if any(kw in win.title.lower() for kw in lowered)
    ]
    if not matches:
        return None
    matches.sort(key=lambda m: (m.hwnd == fg_hwnd, m.width * m.height), reverse=True)
    return matches[0]


def find_mumu_window(keywords: list[str], exclude_top_px: int = 38) -> WindowInfo | None:
    return find_emulator_window(keywords, exclude_top_px)


def get_foreground_target_window(exclude_top_px: int = 38) -> WindowInfo | None:
    """Return the currently focused user window (any app/emulator), ignoring our own overlay/bar."""
    fg_hwnd = int(user32.GetForegroundWindow())
    if not fg_hwnd or _get_window_pid(fg_hwnd) == _OWN_PID:
        return None
    info = get_window_region(fg_hwnd, exclude_top_px)
    if not info or not info.title or info.title in _IGNORED_TITLES:
        return None
    if info.width < 200 or info.height < 140:
        return None
    return info


def get_window_region(hwnd: int, exclude_top_px: int = 38) -> WindowInfo | None:
    if not user32.IsWindow(hwnd) or not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
        return None
    bounds = _get_window_rect(hwnd)
    if not bounds:
        return None
    left, top, w, h = bounds
    return WindowInfo(
        hwnd=hwnd,
        title=_get_window_title(hwnd),
        left=left,
        top=top + max(0, exclude_top_px),
        width=w,
        height=max(50, h - max(0, exclude_top_px)),
    )
