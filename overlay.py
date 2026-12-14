from __future__ import annotations

from dataclasses import dataclass, replace
import os
from typing import Callable

from PySide6.QtCore import Qt, QRect, QPoint, Signal
from PySide6.QtGui import QPainter, QColor, QFont, QFontMetrics, QPen, QAction
from PySide6.QtWidgets import (
    QApplication,
    QWidget,
    QHBoxLayout,
    QVBoxLayout,
    QPushButton,
    QLabel,
    QDialog,
    QFormLayout,
    QLineEdit,
    QComboBox,
    QSpinBox,
    QDoubleSpinBox,
    QDialogButtonBox,
    QPlainTextEdit,
    QMenu,
    QTabWidget,
    QMessageBox,
)

from app_logger import LOG_HUB, LOG_PATH
from config import AppConfig, PROVIDER_PRESETS, infer_preset_id
from hotkeys import parse_hotkey, qt_key_event_to_hotkey
from ocr_engine import TextBlock
from window_tracker import exclude_window_from_capture, list_visible_windows, make_window_click_through


@dataclass
class OverlayItem:
    block: TextBlock
    translated: str


class OverlayWindow(QWidget):
    """Transparent click-through window placed directly over the MuMu capture area."""

    def __init__(self, config: AppConfig) -> None:
        super().__init__()
        self.config = config
        self.items: list[OverlayItem] = []
        self._bounds = QRect(0, 0, 100, 100)

        self.setWindowFlags(
            Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool
            | Qt.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        hwnd = int(self.winId())
        make_window_click_through(hwnd)
        exclude_window_from_capture(hwnd)

    def update_overlay(self, left: int, top: int, width: int, height: int, items: list[OverlayItem]) -> None:
        self._bounds = QRect(0, 0, width, height)
        if self.geometry() != QRect(left, top, width, height):
            self.setGeometry(left, top, width, height)
        self.items = items
        if not self.isVisible():
            self.show()
        self.update()

    def move_overlay(self, left: int, top: int, width: int, height: int) -> None:
        if self.items and self.geometry() != QRect(left, top, width, height):
            self.setGeometry(left, top, width, height)

    def clear_overlay(self) -> None:
        self.items = []
        self.update()
        self.hide()

    def paintEvent(self, _event) -> None:  # noqa: N802
        if not self.items:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.TextAntialiasing, True)

        w_max = self.width()
        h_max = self.height()

        for item in self.items:
            b = item.block
            text = item.translated.strip()
            if not text:
                continue

            # Expand short single-line boxes horizontally so Vietnamese fits comfortably
            if not b.is_paragraph:
                extra_w = max(44, int(b.width * 0.9))
                rx1 = max(2, b.x1 - 6)
                rx2 = min(w_max - 2, max(b.x2 + 6, b.x1 + b.width + extra_w))
                ry1 = max(2, b.y1 - 3)
                ry2 = min(h_max - 2, b.y2 + 6)
            else:
                rx1 = max(2, b.x1 - 6)
                rx2 = min(w_max - 2, b.x2 + 12)
                ry1 = max(2, b.y1 - 4)
                # Allow paragraph box to grow slightly downward if space allows
                ry2 = min(h_max - 2, b.y2 + int(b.avg_line_height * 0.9))

            rect = QRect(rx1, ry1, max(20, rx2 - rx1), max(16, ry2 - ry1))
            r, g, bl = b.bg_rgb
            bg = QColor(r, g, bl, self.config.overlay_opacity)

            painter.setPen(Qt.NoPen)
            painter.setBrush(bg)
            painter.drawRoundedRect(rect, 5, 5)

            luminance = 0.299 * r + 0.587 * g + 0.114 * bl
            painter.setPen(QColor("#111111") if luminance > 175 else QColor("#F5F7FA"))

            flags = (
                (Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap)
                if b.is_paragraph
                else (Qt.AlignLeft | Qt.AlignVCenter | Qt.TextWordWrap)
            )
            start_pt = min(self.config.max_font_size, max(self.config.min_font_size, int(b.avg_line_height * 0.62)))
            if b.is_paragraph:
                start_pt = min(start_pt, 14)

            font = QFont("Segoe UI", start_pt)
            chosen = start_pt
            while chosen >= self.config.min_font_size:
                font.setPointSize(chosen)
                fm = QFontMetrics(font)
                bound = fm.boundingRect(rect.adjusted(4, 2, -4, -2), flags, text)
                if bound.width() <= rect.width() - 4 and bound.height() <= rect.height() - 2:
                    break
                chosen -= 1

            painter.setFont(font)
            painter.drawText(rect.adjusted(4, 2, -4, -2), flags, text)


class RegionSelector(QWidget):
    """Fullscreen dimmed overlay for dragging a custom screen region."""

    region_selected = Signal(int, int, int, int)
    cancelled = Signal()

    def __init__(self) -> None:
        super().__init__()
        self._origin: QPoint | None = None
        self._current: QPoint | None = None
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setCursor(Qt.CrossCursor)

    def start(self) -> None:
        screen_geo = self.screen().virtualGeometry()
        self.setGeometry(screen_geo)
        self._origin = None
        self._current = None
        self.show()
        self.activateWindow()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._origin = event.globalPosition().toPoint()
            self._current = self._origin
            self.update()
        elif event.button() == Qt.RightButton:
            self.hide()
            self.cancelled.emit()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._origin is not None:
            self._current = event.globalPosition().toPoint()
            self.update()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton and self._origin and self._current:
            rect = QRect(self._origin, self._current).normalized()
            self.hide()
            if rect.width() > 30 and rect.height() > 20:
                self.region_selected.emit(rect.x(), rect.y(), rect.width(), rect.height())
            else:
                self.cancelled.emit()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key_Escape:
            self.hide()
            self.cancelled.emit()

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 95))
        if self._origin and self._current:
            local_rect = QRect(
                self.mapFromGlobal(self._origin),
                self.mapFromGlobal(self._current),
            ).normalized()
            painter.setCompositionMode(QPainter.CompositionMode_Clear)
            painter.fillRect(local_rect, Qt.transparent)
            painter.setCompositionMode(QPainter.CompositionMode_SourceOver)
            painter.setPen(QPen(QColor("#F97316"), 2))
            painter.drawRect(local_rect)


class LogDialog(QDialog):
    """Live error & diagnostic log viewer."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Nhật ký lỗi & Chẩn đoán ({LOG_PATH.name})")
        self.resize(700, 420)

        layout = QVBoxLayout(self)
        self.text_edit = QPlainTextEdit()
        self.text_edit.setReadOnly(True)
        self.text_edit.setStyleSheet(
            "background-color: #0F172A; color: #E2E8F0; font-family: Consolas, monospace; font-size: 12px;"
        )
        self.text_edit.setPlainText(LOG_HUB.get_all())
        layout.addWidget(self.text_edit)

        btn_row = QHBoxLayout()
        copy_btn = QPushButton("Copy Log")
        open_btn = QPushButton("Mở file app.log")
        clear_btn = QPushButton("Xóa Log")
        close_btn = QPushButton("Đóng")

        copy_btn.clicked.connect(self._copy_all)
        open_btn.clicked.connect(self._open_file)
        clear_btn.clicked.connect(self._clear)
        close_btn.clicked.connect(self.close)

        for b in (copy_btn, open_btn, clear_btn):
            btn_row.addWidget(b)
        btn_row.addStretch(1)
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

        LOG_HUB.log_appended.connect(self._on_log_appended)
        self._scroll_bottom()

    def _on_log_appended(self, line: str) -> None:
        self.text_edit.appendPlainText(line)
        self._scroll_bottom()

    def _scroll_bottom(self) -> None:
        sb = self.text_edit.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _copy_all(self) -> None:
        QApplication.clipboard().setText(self.text_edit.toPlainText())

    def _open_file(self) -> None:
        if LOG_PATH.exists():
            os.startfile(str(LOG_PATH))

    def _clear(self) -> None:
        LOG_HUB.clear()
        self.text_edit.clear()


class HotkeyCaptureButton(QPushButton):
    """Button that captures a keyboard shortcut when clicked."""

    def __init__(self, initial_key: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._key_spec = initial_key.strip() or "F8"
        self._listening = False
        self.setCheckable(True)
        self.setMinimumWidth(180)
        self._refresh_label()
        self.clicked.connect(self._start_listening)

    @property
    def key_spec(self) -> str:
        return self._key_spec

    def set_key_spec(self, spec: str) -> None:
        self._key_spec = spec.strip()
        self._listening = False
        self.setChecked(False)
        self._refresh_label()

    def _refresh_label(self) -> None:
        if self._listening:
            self.setText("Nhấn phím muốn gán... (Esc hủy)")
        else:
            self.setText(f"[ {self._key_spec} ]  — bấm để đổi")

    def _start_listening(self) -> None:
        self._listening = True
        self.setChecked(True)
        self._refresh_label()
        self.setFocus()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if not self._listening:
            super().keyPressEvent(event)
            return
        if event.key() == Qt.Key_Escape:
            self._listening = False
            self.setChecked(False)
            self._refresh_label()
            return
        captured = qt_key_event_to_hotkey(event)
        if captured:
            self._key_spec = captured
            self._listening = False
            self.setChecked(False)
            self._refresh_label()

    def focusOutEvent(self, event) -> None:  # noqa: N802
        if self._listening:
            self._listening = False
            self.setChecked(False)
            self._refresh_label()
        super().focusOutEvent(event)


class SettingsDialog(QDialog):
    def __init__(
        self,
        config: AppConfig,
        parent: QWidget | None = None,
        test_callback: Callable[[AppConfig], tuple[bool, str]] | None = None,
    ) -> None:
        super().__init__(parent)
        self._base_config = config
        self._test_callback = test_callback
        self.setWindowTitle("Cấu hình Dịch Live & Phím tắt")
        self.setMinimumWidth(510)

        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)

        # --- Tab 1: API & Quet man hinh ---
        api_tab = QWidget()
        api_layout = QVBoxLayout(api_tab)
        form = QFormLayout()

        self.provider_combo = QComboBox()
        for preset_id, meta in PROVIDER_PRESETS.items():
            self.provider_combo.addItem(meta["label"], preset_id)

        current_preset = infer_preset_id(config.provider, config.api_base_url)
        idx = self.provider_combo.findData(current_preset)
        if idx >= 0:
            self.provider_combo.setCurrentIndex(idx)

        self.base_url_edit = QLineEdit(config.api_base_url)
        self.base_url_edit.setPlaceholderText("Tự điền theo Provider hoặc nhập URL proxy...")

        key_row = QHBoxLayout()
        key_row.setContentsMargins(0, 0, 0, 0)
        self.api_key_edit = QLineEdit(config.api_key)
        self.api_key_edit.setEchoMode(QLineEdit.Password)
        self.api_key_edit.setPlaceholderText("Dán API Key của bạn vào đây...")
        self.show_key_btn = QPushButton("👁")
        self.show_key_btn.setCheckable(True)
        self.show_key_btn.setFixedWidth(34)
        self.show_key_btn.setToolTip("Hiện / Ẩn API Key để kiểm tra")
        self.show_key_btn.toggled.connect(
            lambda checked: self.api_key_edit.setEchoMode(
                QLineEdit.Normal if checked else QLineEdit.Password
            )
        )
        key_row.addWidget(self.api_key_edit)
        key_row.addWidget(self.show_key_btn)
        key_widget = QWidget()
        key_widget.setLayout(key_row)

        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        self._populate_models(current_preset, selected_model=config.model)

        self.interval_spin = QSpinBox()
        self.interval_spin.setRange(150, 3000)
        self.interval_spin.setSingleStep(50)
        self.interval_spin.setValue(config.scan_interval_ms)

        self.diff_spin = QDoubleSpinBox()
        self.diff_spin.setRange(0.5, 25.0)
        self.diff_spin.setSingleStep(0.5)
        self.diff_spin.setValue(config.diff_threshold)
        self.diff_spin.setToolTip(
            "Mức thay đổi tối thiểu của ảnh để chạy lại OCR & API (cao hơn = đỡ tốn token khi nền động nhẹ)"
        )

        self.top_crop_spin = QSpinBox()
        self.top_crop_spin.setRange(0, 120)
        self.top_crop_spin.setValue(config.exclude_top_px)

        form.addRow("Provider:", self.provider_combo)
        form.addRow("API Base URL:", self.base_url_edit)
        form.addRow("API Key:", key_widget)
        form.addRow("Model (gợi ý / tự nhập):", self.model_combo)
        form.addRow("Chu kỳ quét (ms):", self.interval_spin)
        form.addRow("Ngưỡng đổi khung hình:", self.diff_spin)
        form.addRow("Cắt thanh tiêu đề cửa sổ (px):", self.top_crop_spin)
        api_layout.addLayout(form)

        self.test_output = QPlainTextEdit()
        self.test_output.setReadOnly(True)
        self.test_output.setMaximumHeight(105)
        self.test_output.setPlaceholderText("Bấm 'Test API' để kiểm tra kết nối và xem chi tiết lỗi (nếu có)...")
        self.test_output.setStyleSheet(
            "background-color: #0F172A; color: #CBD5E1; font-family: Consolas, monospace; font-size: 11px;"
        )
        api_layout.addWidget(self.test_output)

        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)
        self.tabs.addTab(api_tab, "⚙ API & Quét")

        # --- Tab 2: Phim tat ---
        hk_tab = QWidget()
        hk_layout = QVBoxLayout(hk_tab)
        hk_form = QFormLayout()

        self.hk_toggle_btn = HotkeyCaptureButton(config.hotkey_toggle)
        self.hk_refresh_btn = HotkeyCaptureButton(config.hotkey_refresh)
        self.hk_quit_btn = HotkeyCaptureButton(config.hotkey_quit)

        hk_form.addRow("Bật / Tắt dịch:", self.hk_toggle_btn)
        hk_form.addRow("Refresh (Dịch lại ngay):", self.hk_refresh_btn)
        hk_form.addRow("Tắt ứng dụng:", self.hk_quit_btn)
        hk_layout.addLayout(hk_form)

        hk_note = QLabel(
            "• Bấm vào từng nút rồi nhấn phím muốn gán (VD: F8, F9, F3, Insert, Ctrl+F8...).\n"
            "• Phím tắt hoạt động toàn cục ở mọi cửa sổ (kể cả khi đang chơi trong giả lập)."
        )
        hk_note.setStyleSheet("color: #64748B; font-size: 11px; padding-top: 6px;")
        hk_note.setWordWrap(True)
        hk_layout.addWidget(hk_note)

        reset_hk_btn = QPushButton("↺ Khôi phục mặc định (F8 / F9 / F3)")
        reset_hk_btn.clicked.connect(self._reset_default_hotkeys)
        hk_layout.addWidget(reset_hk_btn)
        hk_layout.addStretch(1)

        self.tabs.addTab(hk_tab, "⌨ Phím tắt")

        btn_row = QHBoxLayout()
        self.test_btn = QPushButton("🧪 Test API")
        self.test_btn.clicked.connect(self._run_test)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        btn_row.addWidget(self.test_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(buttons)
        layout.addLayout(btn_row)

    def _reset_default_hotkeys(self) -> None:
        self.hk_toggle_btn.set_key_spec("F8")
        self.hk_refresh_btn.set_key_spec("F9")
        self.hk_quit_btn.set_key_spec("F3")

    def _on_accept(self) -> None:
        specs = [
            ("Bật / Tắt dịch", self.hk_toggle_btn.key_spec),
            ("Refresh", self.hk_refresh_btn.key_spec),
            ("Tắt ứng dụng", self.hk_quit_btn.key_spec),
        ]
        seen: dict[tuple[int, int], str] = {}
        for name, spec in specs:
            parsed = parse_hotkey(spec)
            if not parsed:
                QMessageBox.warning(self, "Phím tắt không hợp lệ", f"Phím của mục '{name}' không hợp lệ: {spec}")
                self.tabs.setCurrentIndex(1)
                return
            if parsed in seen:
                QMessageBox.warning(
                    self,
                    "Trùng phím tắt",
                    f"'{name}' đang trùng phím [{spec}] với '{seen[parsed]}'. Hãy chọn phím khác!",
                )
                self.tabs.setCurrentIndex(1)
                return
            seen[parsed] = name
        self.accept()

    def _run_test(self) -> None:
        if not self._test_callback:
            return
        self.test_btn.setEnabled(False)
        self.test_output.setPlainText("Đang gửi request kiểm tra...")
        QApplication.processEvents()
        try:
            temp_cfg = self.apply_to(replace(self._base_config))
            ok, msg = self._test_callback(temp_cfg)
            color = "#4ADE80" if ok else "#F87171"
            self.test_output.setStyleSheet(
                f"background-color: #0F172A; color: {color}; font-family: Consolas, monospace; font-size: 11px;"
            )
            self.test_output.setPlainText(msg)
        finally:
            self.test_btn.setEnabled(True)

    def _populate_models(self, preset_id: str, selected_model: str | None = None) -> None:
        models = list(PROVIDER_PRESETS.get(preset_id, {}).get("models", []))
        self.model_combo.clear()
        for m in models:
            self.model_combo.addItem(m)
        if selected_model and selected_model not in models:
            self.model_combo.insertItem(0, selected_model)
        target = selected_model or (models[0] if models else "")
        if target:
            self.model_combo.setCurrentText(target)

    def _on_provider_changed(self) -> None:
        preset_id = self.provider_combo.currentData()
        meta = PROVIDER_PRESETS.get(preset_id, {})
        default_url = meta.get("base_url", "")
        if default_url:
            self.base_url_edit.setText(default_url)
        elif preset_id == "custom" and any(
            self.base_url_edit.text().strip() == p.get("base_url", "")
            for p in PROVIDER_PRESETS.values()
        ):
            self.base_url_edit.clear()
        self._populate_models(preset_id, selected_model=None)

    def apply_to(self, config: AppConfig) -> AppConfig:
        config.provider = self.provider_combo.currentData()
        config.api_base_url = self.base_url_edit.text().strip()
        config.api_key = self.api_key_edit.text().strip()
        config.model = self.model_combo.currentText().strip()
        config.scan_interval_ms = self.interval_spin.value()
        config.diff_threshold = self.diff_spin.value()
        config.exclude_top_px = self.top_crop_spin.value()
        config.hotkey_toggle = self.hk_toggle_btn.key_spec
        config.hotkey_refresh = self.hk_refresh_btn.key_spec
        config.hotkey_quit = self.hk_quit_btn.key_spec
        return config


class ControlBar(QWidget):
    """Compact draggable floating toolbar to control live translation."""

    toggle_requested = Signal()
    refresh_requested = Signal()
    region_requested = Signal()
    dialogue_toggled = Signal(bool)
    target_mode_changed = Signal(str, int, str)
    lang_toggled = Signal(str)
    settings_requested = Signal()
    log_requested = Signal()
    quit_requested = Signal()

    def __init__(self, config: AppConfig) -> None:
        super().__init__()
        self._drag_pos: QPoint | None = None
        self._running = False
        self._hk_toggle = config.hotkey_toggle
        self._hk_refresh = config.hotkey_refresh
        self._hk_quit = config.hotkey_quit
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setStyleSheet(
            """
            QWidget#Bar {
                background-color: rgba(20, 28, 36, 235);
                border: 1px solid #3B4C5A;
                border-radius: 8px;
                color: #E2E8F0;
                font-family: 'Segoe UI';
                font-size: 12px;
            }
            QPushButton {
                background-color: #2A3945;
                color: #F1F5F9;
                border: none;
                border-radius: 5px;
                padding: 5px 9px;
            }
            QPushButton:hover { background-color: #3A4E5E; }
            QPushButton:checked { background-color: #0284C7; font-weight: 600; }
            QPushButton#Primary { background-color: #EA580C; font-weight: 600; }
            QPushButton#Primary:hover { background-color: #F97316; }
            """
        )
        self.setObjectName("Bar")

        row = QHBoxLayout(self)
        row.setContentsMargins(8, 6, 8, 6)
        row.setSpacing(6)

        self.status_label = QLabel("● Chờ")
        self.status_label.setStyleSheet("color: #94A3B8; font-weight: 600; padding-right: 4px;")

        self.toggle_btn = QPushButton(f"▶ Bật ({self._hk_toggle})")
        self.toggle_btn.setObjectName("Primary")
        self.toggle_btn.clicked.connect(self.toggle_requested)

        self.mode_btn = QPushButton("🪟 Auto Giả lập ▾")
        self.mode_btn.setToolTip("Chọn giả lập hoặc bất kỳ cửa sổ nào đang mở")
        self.mode_btn.clicked.connect(self._open_window_menu)

        self.region_btn = QPushButton("Chọn vùng")
        self.region_btn.clicked.connect(self.region_requested)

        self.dialogue_btn = QPushButton("💬 Thoại")
        self.dialogue_btn.setCheckable(True)
        self.dialogue_btn.setToolTip("Chỉ quét 36% đáy cửa sổ (siêu nhạy & nhanh gấp 3x cho hội thoại)")
        self.dialogue_btn.toggled.connect(self.dialogue_toggled)

        self.lang_btn = QPushButton("→ VI" if config.target_lang == "vi" else "→ EN")
        self.lang_btn.clicked.connect(self._on_lang_click)

        self.refresh_btn = QPushButton(f"↻ ({self._hk_refresh})")
        self.refresh_btn.clicked.connect(self.refresh_requested)

        self.settings_btn = QPushButton("⚙ Cài đặt")
        self.settings_btn.clicked.connect(self.settings_requested)

        self.log_btn = QPushButton("📋 Log")
        self.log_btn.setToolTip("Xem nhật ký lỗi và chi tiết API")
        self.log_btn.clicked.connect(self.log_requested)

        self.quit_btn = QPushButton(f"✕ ({self._hk_quit})")
        self.quit_btn.setToolTip(f"Tắt ứng dụng ({self._hk_quit})")
        self.quit_btn.clicked.connect(self.quit_requested)

        for w in [
            self.status_label,
            self.toggle_btn,
            self.mode_btn,
            self.region_btn,
            self.dialogue_btn,
            self.lang_btn,
            self.refresh_btn,
            self.settings_btn,
            self.log_btn,
            self.quit_btn,
        ]:
            row.addWidget(w)

        self.move(24, 24)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        exclude_window_from_capture(int(self.winId()))

    def _open_window_menu(self) -> None:
        menu = QMenu(self)
        menu.setStyleSheet(
            """
            QMenu {
                background-color: #1E293B;
                color: #F1F5F9;
                border: 1px solid #3B4C5A;
                padding: 4px;
            }
            QMenu::item { padding: 6px 12px; border-radius: 4px; }
            QMenu::item:selected { background-color: #EA580C; }
            """
        )

        act_auto = QAction("🔄 Auto Giả lập (MuMu / LD / BlueStacks / Nox...)", menu)
        act_auto.triggered.connect(
            lambda: self._select_target("auto_emulator", 0, "🪟 Auto Giả lập ▾")
        )
        menu.addAction(act_auto)

        act_active = QAction("👆 Theo cửa sổ đang thao tác (Bất kỳ app nào)", menu)
        act_active.triggered.connect(
            lambda: self._select_target("active_window", 0, "👆 Cửa sổ Active ▾")
        )
        menu.addAction(act_active)

        menu.addSeparator()
        header = QAction("— Chọn cửa sổ đang mở —", menu)
        header.setEnabled(False)
        menu.addAction(header)

        windows = list_visible_windows(exclude_top_px=0)
        if not windows:
            empty_act = QAction("(Không tìm thấy cửa sổ nào)", menu)
            empty_act.setEnabled(False)
            menu.addAction(empty_act)
        else:
            for w in windows[:15]:
                short_title = w.title if len(w.title) <= 38 else f"{w.title[:35]}..."
                act = QAction(f"[{w.width}×{w.height}] {short_title}", menu)
                btn_label = short_title if len(short_title) <= 16 else f"{short_title[:14]}…"
                act.triggered.connect(
                    lambda _checked=False, hwnd=w.hwnd, lbl=f"🪟 {btn_label} ▾": self._select_target(
                        "pinned_hwnd", hwnd, lbl
                    )
                )
                menu.addAction(act)

        pos = self.mode_btn.mapToGlobal(QPoint(0, self.mode_btn.height() + 4))
        menu.exec(pos)

    def _select_target(self, mode: str, hwnd: int, button_label: str) -> None:
        self.mode_btn.setText(button_label)
        self.target_mode_changed.emit(mode, hwnd, button_label)

    def _on_lang_click(self) -> None:
        new_lang = "en" if "VI" in self.lang_btn.text() else "vi"
        self.lang_btn.setText("→ VI" if new_lang == "vi" else "→ EN")
        self.lang_toggled.emit(new_lang)

    def set_hotkeys(self, toggle_key: str, refresh_key: str, quit_key: str) -> None:
        self._hk_toggle = toggle_key
        self._hk_refresh = refresh_key
        self._hk_quit = quit_key
        self.set_running(self._running)
        self.refresh_btn.setText(f"↻ ({self._hk_refresh})")
        self.quit_btn.setText(f"✕ ({self._hk_quit})")
        self.quit_btn.setToolTip(f"Tắt ứng dụng ({self._hk_quit})")

    def set_running(self, running: bool) -> None:
        self._running = running
        self.toggle_btn.setText(
            f"⏸ Tạm dừng ({self._hk_toggle})" if running else f"▶ Bật ({self._hk_toggle})"
        )

    def set_status(self, text: str, color: str = "#38BDF8") -> None:
        short = text if len(text) <= 32 else f"{text[:29]}..."
        self.status_label.setText(f"● {short}")
        self.status_label.setToolTip(text)
        self.status_label.setStyleSheet(f"color: {color}; font-weight: 600; padding-right: 4px;")

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_pos is not None and event.buttons() & Qt.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    def mouseReleaseEvent(self, _event) -> None:  # noqa: N802
        self._drag_pos = None
