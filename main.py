from __future__ import annotations

import ctypes
import logging
import sys
import time

import mss
import numpy as np
from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import QApplication

from app_logger import setup_logging
from config import AppConfig, load_glossary
from hotkeys import GlobalHotkeyManager
from ocr_engine import ChineseOcrEngine
from overlay import ControlBar, LogDialog, OverlayItem, OverlayWindow, RegionSelector, SettingsDialog
from translator import ApiTranslator
from window_tracker import (
    enable_dpi_awareness,
    find_emulator_window,
    get_foreground_target_window,
    get_window_region,
)

HOTKEY_TOGGLE_ID = 1
HOTKEY_REFRESH_ID = 2
HOTKEY_QUIT_ID = 3
logger = logging.getLogger("mumu_translate")


class LiveTranslateWorker(QThread):
    frame_translated = Signal(int, int, int, int, list)
    overlay_moved = Signal(int, int, int, int)
    status_changed = Signal(str, str)
    overlay_cleared = Signal()

    def __init__(self, config: AppConfig, ocr: ChineseOcrEngine, translator: ApiTranslator) -> None:
        super().__init__()
        self.config = config
        self.ocr = ocr
        self.translator = translator
        self.running = False
        self.stop_requested = False
        self.force_refresh = False
        self.custom_region: tuple[int, int, int, int] | None = None
        self.track_mode: str = "auto_emulator"  # "auto_emulator" | "active_window" | "pinned_hwnd" | "custom_region"
        self._tracked_hwnd: int | None = None
        self._prev_thumb: np.ndarray | None = None
        self._last_rect: tuple[int, int, int, int] | None = None
        self._last_text_sig: tuple[tuple[str, int, int], ...] | None = None
        self._last_had_error: bool = False
        self._empty_streak: int = 0
        self._run_gen: int = 0

    def set_running(self, state: bool) -> None:
        self._run_gen += 1
        self.running = state
        if state:
            self._empty_streak = 0
            self.force_refresh = True
        else:
            self._last_text_sig = None
            self._empty_streak = 0
            self.overlay_cleared.emit()
            self.status_changed.emit("Tạm dừng", "#94A3B8")

    def set_custom_region(self, rect: tuple[int, int, int, int] | None) -> None:
        self.custom_region = rect
        self.track_mode = "custom_region" if rect is not None else "auto_emulator"
        self._prev_thumb = None
        self._last_text_sig = None
        self._empty_streak = 0
        self.force_refresh = True

    def set_target_mode(self, mode: str, hwnd: int = 0) -> None:
        self.track_mode = mode
        self.custom_region = None
        self._tracked_hwnd = hwnd if mode == "pinned_hwnd" and hwnd else None
        self._prev_thumb = None
        self._last_text_sig = None
        self._empty_streak = 0
        self.force_refresh = True

    def trigger_refresh(self) -> None:
        self._prev_thumb = None
        self._last_text_sig = None
        self._empty_streak = 0
        self.force_refresh = True

    def _resolve_capture_rect(self) -> tuple[int, int, int, int] | None:
        if self.track_mode == "custom_region" and self.custom_region is not None:
            return self.custom_region

        if self.track_mode == "pinned_hwnd":
            if not self._tracked_hwnd:
                return None
            info = get_window_region(self._tracked_hwnd, self.config.exclude_top_px)
            return (info.left, info.top, info.width, info.height) if info else None

        if self.track_mode == "active_window":
            fg = get_foreground_target_window(self.config.exclude_top_px)
            if fg:
                self._tracked_hwnd = fg.hwnd
                return (fg.left, fg.top, fg.width, fg.height)
            if self._tracked_hwnd:
                info = get_window_region(self._tracked_hwnd, self.config.exclude_top_px)
                if info:
                    return (info.left, info.top, info.width, info.height)
            return None

        # Default: auto_emulator (MuMu, LDPlayer, BlueStacks, Nox, MEmu, GameLoop, scrcpy...)
        found = find_emulator_window(self.config.window_keywords, self.config.exclude_top_px)
        if found:
            self._tracked_hwnd = found.hwnd
            return (found.left, found.top, found.width, found.height)
        return None

    def _frame_changed(self, frame_bgr: np.ndarray) -> bool:
        # Downsample fast to 160x90 grayscale for instant diffing
        h, w, _ = frame_bgr.shape
        step_y = max(1, h // 90)
        step_x = max(1, w // 160)
        thumb = frame_bgr[::step_y, ::step_x, 1].astype(np.int16)
        if self._prev_thumb is None or self._prev_thumb.shape != thumb.shape or self.force_refresh:
            self._prev_thumb = thumb
            self.force_refresh = False
            return True

        diff = float(np.mean(np.abs(thumb - self._prev_thumb)))
        if diff >= self.config.diff_threshold:
            self._prev_thumb = thumb
            return True
        return False

    def run(self) -> None:
        mss_cls = getattr(mss, "MSS", mss.mss)
        with mss_cls() as sct:
            while not self.stop_requested:
                if not self.running:
                    time.sleep(0.1)
                    continue

                rect = self._resolve_capture_rect()
                if rect is None:
                    self._last_text_sig = None
                    self._empty_streak = 0
                    self.overlay_cleared.emit()
                    self.status_changed.emit("Chưa thấy cửa sổ mục tiêu", "#F59E0B")
                    time.sleep(0.6)
                    continue

                left, top, width, height = rect
                monitor = {"left": left, "top": top, "width": width, "height": height}
                try:
                    raw = sct.grab(monitor)
                    frame_bgr = np.asarray(raw, dtype=np.uint8)[:, :, :3]
                except Exception:
                    time.sleep(0.3)
                    continue

                cur_gen = self._run_gen
                was_forced = self.force_refresh
                if not self._frame_changed(frame_bgr):
                    if rect != self._last_rect and self._last_text_sig:
                        self.overlay_moved.emit(left, top, width, height)
                        self._last_rect = rect
                    time.sleep(self.config.scan_interval_ms / 1000.0)
                    continue

                self.status_changed.emit("Đang đọc...", "#38BDF8")
                t_ocr_start = time.perf_counter()
                blocks = self.ocr.detect_blocks(frame_bgr)
                ocr_ms = (time.perf_counter() - t_ocr_start) * 1000.0
                if not self.running or cur_gen != self._run_gen:
                    continue
                if not blocks:
                    self._empty_streak += 1
                    if self._empty_streak >= 2 or was_forced:
                        self._last_text_sig = None
                        self._last_had_error = False
                        self.overlay_cleared.emit()
                        self.status_changed.emit("Đang theo dõi", "#22C55E")
                    time.sleep(self.config.scan_interval_ms / 1000.0)
                    continue

                self._empty_streak = 0
                text_sig = tuple((b.text, b.x1 // 10, b.y1 // 10) for b in blocks)
                if not was_forced and not self._last_had_error and text_sig == self._last_text_sig:
                    if rect != self._last_rect:
                        self.overlay_moved.emit(left, top, width, height)
                        self._last_rect = rect
                    self.status_changed.emit("Live (không đổi · 0 token)", "#22C55E")
                    time.sleep(self.config.scan_interval_ms / 1000.0)
                    continue

                texts = [b.text for b in blocks]
                cached = self.translator.get_cached(texts)
                missing_count = len({t for t in texts if t not in cached})

                # Progressive render: show any cached blocks immediately before waiting on API
                if cached and missing_count > 0 and self.running and cur_gen == self._run_gen:
                    partial_items = [
                        OverlayItem(block=b, translated=cached[b.text])
                        for b in blocks
                        if b.text in cached
                    ]
                    self.frame_translated.emit(left, top, width, height, partial_items)

                t_api_start = time.perf_counter()
                if missing_count > 0:
                    self.status_changed.emit(f"Dịch {missing_count} mục mới...", "#A855F7")
                mapping, err = self.translator.translate_batch(texts, pre_cached=cached)
                api_ms = (time.perf_counter() - t_api_start) * 1000.0
                if not self.running or cur_gen != self._run_gen:
                    continue

                items = [
                    OverlayItem(block=b, translated=mapping[b.text])
                    for b in blocks
                    if b.text in mapping
                ]
                if items or not err:
                    self.frame_translated.emit(left, top, width, height, items)
                self._last_rect = rect
                self._last_text_sig = text_sig
                self._last_had_error = err is not None

                if err:
                    self.status_changed.emit(err, "#EF4444")
                else:
                    total_s = (ocr_ms + api_ms) / 1000.0
                    logger.info(
                        "[PERF] ocr=%.0fms api=%.0fms blocks=%d cached=%d new=%d",
                        ocr_ms,
                        api_ms,
                        len(blocks),
                        len(blocks) - missing_count,
                        missing_count,
                    )
                    self.status_changed.emit(f"Live ({len(items)} vùng · {total_s:.1f}s)", "#22C55E")

                time.sleep(self.config.scan_interval_ms / 1000.0)


def main() -> int:
    logger = setup_logging()
    enable_dpi_awareness()
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    config = AppConfig.load()
    glossary = load_glossary()
    ocr = ChineseOcrEngine(min_confidence=config.min_ocr_confidence)
    translator = ApiTranslator(config, glossary)

    overlay = OverlayWindow(config)
    bar = ControlBar(config)
    selector = RegionSelector()
    worker = LiveTranslateWorker(config, ocr, translator)
    log_dlg = LogDialog(bar)

    def on_frame_translated(left: int, top: int, width: int, height: int, items: list) -> None:
        if worker.running:
            overlay.update_overlay(left, top, width, height, items)

    worker.frame_translated.connect(on_frame_translated)
    worker.overlay_moved.connect(overlay.move_overlay)
    worker.overlay_cleared.connect(overlay.clear_overlay)
    worker.status_changed.connect(bar.set_status)

    def toggle_running() -> None:
        new_state = not worker.running
        worker.set_running(new_state)
        bar.set_running(new_state)
        if not new_state:
            overlay.clear_overlay()

    def select_region() -> None:
        if worker.running:
            worker.set_running(False)
            bar.set_running(False)
            overlay.clear_overlay()
        selector.start()

    def on_region_picked(x: int, y: int, w: int, h: int) -> None:
        worker.set_custom_region((x, y, w, h))
        bar.mode_btn.setText("📐 Vùng chọn ▾")
        worker.set_running(True)
        bar.set_running(True)

    def on_target_mode_changed(mode: str, hwnd: int, label: str) -> None:
        worker.set_target_mode(mode, hwnd)
        logger.info("[TARGET] mode=%s hwnd=%s label=%s", mode, hwnd, label)

    def on_lang_toggled(lang: str) -> None:
        config.target_lang = lang
        config.save()
        translator.update_settings(config, glossary)
        worker.trigger_refresh()

    def open_settings() -> None:
        dlg = SettingsDialog(
            config,
            bar,
            test_callback=lambda test_cfg: translator.test_connection(test_cfg),
        )
        hotkey_mgr.set_enabled(False)
        try:
            accepted = dlg.exec()
        finally:
            hotkey_mgr.set_enabled(True)

        if accepted:
            dlg.apply_to(config)
            config.save()
            latest_glossary = load_glossary()
            translator.update_settings(config, latest_glossary)
            apply_all_hotkeys()
            logger.info(
                "[CONFIG] Updated provider=%s model=%s base_url=%s hotkeys=(%s, %s, %s)",
                config.provider,
                config.model,
                config.api_base_url,
                config.hotkey_toggle,
                config.hotkey_refresh,
                config.hotkey_quit,
            )
            worker.trigger_refresh()

    def open_logs() -> None:
        log_dlg.show()
        log_dlg.raise_()
        log_dlg.activateWindow()

    def shutdown() -> None:
        hotkey_mgr.cleanup()
        worker.stop_requested = True
        worker.wait(1500)
        translator.close()
        log_dlg.close()
        overlay.close()
        bar.close()
        app.quit()

    bar.toggle_requested.connect(toggle_running)
    bar.refresh_requested.connect(worker.trigger_refresh)
    bar.region_requested.connect(select_region)
    bar.target_mode_changed.connect(on_target_mode_changed)
    bar.lang_toggled.connect(on_lang_toggled)
    bar.settings_requested.connect(open_settings)
    bar.log_requested.connect(open_logs)
    bar.quit_requested.connect(shutdown)
    selector.region_selected.connect(on_region_picked)

    bar.show()
    worker.start()

    hotkey_mgr = GlobalHotkeyManager(int(bar.winId()), app)

    def apply_all_hotkeys() -> None:
        hotkey_mgr.apply_hotkeys(
            {
                HOTKEY_TOGGLE_ID: (config.hotkey_toggle, toggle_running),
                HOTKEY_REFRESH_ID: (config.hotkey_refresh, worker.trigger_refresh),
                HOTKEY_QUIT_ID: (config.hotkey_quit, shutdown),
            }
        )
        bar.set_hotkeys(config.hotkey_toggle, config.hotkey_refresh, config.hotkey_quit)

    apply_all_hotkeys()

    # Prompt settings automatically on first run if no API key is configured
    if not config.api_key:
        bar.set_status("Chưa có API key", "#F59E0B")

    return app.exec()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        setup_logging().exception("Fatal startup error")
        ctypes.windll.user32.MessageBoxW(
            None,
            f"Khoi dong that bai: {exc}\nXem chi tiet trong app.log",
            "MuMu Live Translate",
            0x10,
        )
        raise SystemExit(1)
