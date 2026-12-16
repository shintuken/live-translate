from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import sys
import time

import cv2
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
VK_LBUTTON = 0x01
VK_RETURN = 0x0D
VK_SPACE = 0x20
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
        self.dialogue_mode: bool = False
        self._tracked_hwnd: int | None = None
        self._prev_thumb: np.ndarray | None = None
        self._last_boxes_thumb: list[tuple[int, int, int, int]] = []
        self._last_rect: tuple[int, int, int, int] | None = None
        self._last_text_sig: tuple[tuple[str, int, int], ...] | None = None
        self._last_had_error: bool = False
        self._empty_streak: int = 0
        self._run_gen: int = 0
        # Stability debounce & click/Space event trigger state
        self._pending_ocr: bool = False
        self._first_change_ts: float = 0.0
        self._last_change_ts: float = 0.0
        self._input_trigger_at: float = 0.0
        self._prev_inputs: dict[int, bool] = {VK_LBUTTON: False, VK_SPACE: False, VK_RETURN: False}

    def _reset_detection_state(self) -> None:
        self._prev_thumb = None
        self._last_boxes_thumb = []
        self._last_text_sig = None
        self._empty_streak = 0
        self._pending_ocr = False
        self._input_trigger_at = 0.0

    def set_running(self, state: bool) -> None:
        self._run_gen += 1
        self.running = state
        if state:
            self._empty_streak = 0
            self._pending_ocr = False
            self._input_trigger_at = 0.0
            self.force_refresh = True
        else:
            self._reset_detection_state()
            self.overlay_cleared.emit()
            self.status_changed.emit("Tạm dừng", "#94A3B8")

    def set_custom_region(self, rect: tuple[int, int, int, int] | None) -> None:
        self.custom_region = rect
        self.track_mode = "custom_region" if rect is not None else "auto_emulator"
        if rect is not None:
            self.dialogue_mode = False
        self._reset_detection_state()
        self.force_refresh = True

    def set_dialogue_mode(self, enabled: bool) -> None:
        self.dialogue_mode = enabled
        if enabled and self.track_mode == "custom_region":
            self.custom_region = None
            self.track_mode = "auto_emulator"
        self._reset_detection_state()
        self.force_refresh = True

    def set_target_mode(self, mode: str, hwnd: int = 0) -> None:
        self.track_mode = mode
        self.custom_region = None
        self._tracked_hwnd = hwnd if mode == "pinned_hwnd" and hwnd else None
        self._reset_detection_state()
        self.force_refresh = True

    def trigger_refresh(self) -> None:
        self._reset_detection_state()
        self.force_refresh = True

    def _apply_dialogue_crop(self, rect: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
        if not self.dialogue_mode:
            return rect
        left, top, width, height = rect
        ratio = max(0.18, min(0.75, float(self.config.dialogue_bottom_ratio)))
        crop_h = max(80, int(height * ratio))
        return (left, top + (height - crop_h), width, crop_h)

    def _resolve_capture_rect(self) -> tuple[int, int, int, int] | None:
        if self.track_mode == "custom_region" and self.custom_region is not None:
            return self.custom_region

        if self.track_mode == "pinned_hwnd":
            if not self._tracked_hwnd:
                return None
            info = get_window_region(self._tracked_hwnd, self.config.exclude_top_px)
            return self._apply_dialogue_crop((info.left, info.top, info.width, info.height)) if info else None

        if self.track_mode == "active_window":
            fg = get_foreground_target_window(self.config.exclude_top_px)
            if fg:
                self._tracked_hwnd = fg.hwnd
                return self._apply_dialogue_crop((fg.left, fg.top, fg.width, fg.height))
            if self._tracked_hwnd:
                info = get_window_region(self._tracked_hwnd, self.config.exclude_top_px)
                if info:
                    return self._apply_dialogue_crop((info.left, info.top, info.width, info.height))
            return None

        # Default: auto_emulator (MuMu, LDPlayer, BlueStacks, Nox, MEmu, GameLoop, scrcpy...)
        found = find_emulator_window(self.config.window_keywords, self.config.exclude_top_px)
        if found:
            self._tracked_hwnd = found.hwnd
            return self._apply_dialogue_crop((found.left, found.top, found.width, found.height))
        return None

    def _poll_user_input(self, rect: tuple[int, int, int, int]) -> None:
        """Detect Left-Click / Space / Enter inside target window to trigger a check after dialogue advances."""
        u32 = ctypes.windll.user32
        lbtn = bool(u32.GetAsyncKeyState(VK_LBUTTON) & 0x8000)
        space = bool(u32.GetAsyncKeyState(VK_SPACE) & 0x8000)
        enter = bool(u32.GetAsyncKeyState(VK_RETURN) & 0x8000)

        clicked = lbtn and not self._prev_inputs[VK_LBUTTON]
        key_adv = (space and not self._prev_inputs[VK_SPACE]) or (enter and not self._prev_inputs[VK_RETURN])
        self._prev_inputs[VK_LBUTTON] = lbtn
        self._prev_inputs[VK_SPACE] = space
        self._prev_inputs[VK_RETURN] = enter

        if not (clicked or key_adv):
            return

        fg = int(u32.GetForegroundWindow())
        in_target = bool(self._tracked_hwnd and fg == self._tracked_hwnd)
        if not in_target and clicked:
            pt = wintypes.POINT()
            if u32.GetCursorPos(ctypes.byref(pt)):
                left, top, width, height = rect
                in_target = (left <= pt.x <= left + width) and (top <= pt.y <= top + height)

        if in_target:
            # Schedule a lightweight OCR verification ~340ms after user advances dialogue
            self._input_trigger_at = time.monotonic() + 0.34

    def _frame_changed(self, frame_bgr: np.ndarray) -> bool:
        """Detect both whole-screen changes and localized single-line text changes (8x6 grid + active text ROIs)."""
        thumb = cv2.resize(frame_bgr[:, :, 1], (160, 96), interpolation=cv2.INTER_AREA).astype(np.int16)
        if self._prev_thumb is None or self._prev_thumb.shape != thumb.shape or self.force_refresh:
            self._prev_thumb = thumb
            self.force_refresh = False
            return True

        abs_diff = np.abs(thumb - self._prev_thumb)
        global_diff = float(abs_diff.mean())
        max_tile_diff = float(abs_diff.reshape(6, 16, 8, 20).mean(axis=(1, 3)).max())

        roi_diff = 0.0
        for tx1, ty1, tx2, ty2 in self._last_boxes_thumb:
            patch = abs_diff[ty1:ty2, tx1:tx2]
            if patch.size > 0:
                d = float(patch.mean())
                if d > roi_diff:
                    roi_diff = d

        tile_thresh = max(5.0, self.config.diff_threshold * 2.2)
        roi_thresh = max(4.0, self.config.diff_threshold * 1.4)

        if global_diff >= self.config.diff_threshold or max_tile_diff >= tile_thresh or roi_diff >= roi_thresh:
            self._prev_thumb = thumb
            return True
        return False

    def _store_text_rois(self, blocks: list, frame_w: int, frame_h: int) -> None:
        if frame_w <= 0 or frame_h <= 0:
            self._last_boxes_thumb = []
            return
        sx = 160.0 / frame_w
        sy = 96.0 / frame_h
        rois: list[tuple[int, int, int, int]] = []
        for b in blocks:
            tx1 = max(0, int(b.x1 * sx) - 1)
            ty1 = max(0, int(b.y1 * sy) - 1)
            tx2 = min(160, max(tx1 + 2, int(b.x2 * sx) + 2))
            ty2 = min(96, max(ty1 + 2, int(b.y2 * sy) + 2))
            rois.append((tx1, ty1, tx2, ty2))
        self._last_boxes_thumb = rois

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
                now = time.monotonic()
                self._poll_user_input(rect)
                input_due = self._input_trigger_at > 0.0 and now >= self._input_trigger_at
                if input_due:
                    self._input_trigger_at = 0.0

                changed = self._frame_changed(frame_bgr)
                settle_sec = max(0.0, self.config.settle_delay_ms / 1000.0)

                if not was_forced:
                    if changed:
                        if not self._pending_ocr:
                            self._pending_ocr = True
                            self._first_change_ts = now
                        self._last_change_ts = now
                        # Wait briefly so typewriter text finishes before running OCR/API (capped at 0.9s)
                        if settle_sec > 0.0 and (now - self._first_change_ts) < 0.90:
                            time.sleep(min(0.09, settle_sec / 2.0))
                            continue
                    elif self._pending_ocr:
                        if (now - self._last_change_ts) < settle_sec and (now - self._first_change_ts) < 0.90:
                            time.sleep(0.08)
                            continue
                    elif not input_due:
                        if rect != self._last_rect and self._last_text_sig:
                            self.overlay_moved.emit(left, top, width, height)
                            self._last_rect = rect
                        time.sleep(min(0.10, self.config.scan_interval_ms / 1000.0))
                        continue

                self._pending_ocr = False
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
                        self._last_boxes_thumb = []
                        self._last_had_error = False
                        self.overlay_cleared.emit()
                        self.status_changed.emit("Đang theo dõi", "#22C55E")
                    time.sleep(self.config.scan_interval_ms / 1000.0)
                    continue

                self._empty_streak = 0
                self._store_text_rois(blocks, width, height)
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
                    # Back off briefly on rate-limit/overload errors to avoid hammering the API
                    if "HTTP 429" in err or "HTTP 503" in err:
                        time.sleep(1.5)
                        continue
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
        bar.dialogue_btn.blockSignals(True)
        bar.dialogue_btn.setChecked(False)
        bar.dialogue_btn.blockSignals(False)
        worker.set_custom_region((x, y, w, h))
        bar.mode_btn.setText("📐 Vùng chọn ▾")
        worker.set_running(True)
        bar.set_running(True)

    def on_dialogue_toggled(enabled: bool) -> None:
        worker.set_dialogue_mode(enabled)
        logger.info("[DIALOGUE] bottom_only=%s", enabled)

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
    bar.dialogue_toggled.connect(on_dialogue_toggled)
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
