from __future__ import annotations

from collections import deque
import logging
from logging.handlers import RotatingFileHandler
import threading
from PySide6.QtCore import QObject, Signal

from config import BASE_DIR

LOG_PATH = BASE_DIR / "app.log"


class LogHub(QObject):
    log_appended = Signal(str)

    def __init__(self, maxlen: int = 400) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._lines: deque[str] = deque(maxlen=maxlen)

    def append(self, formatted: str) -> None:
        with self._lock:
            self._lines.append(formatted)
        self.log_appended.emit(formatted)

    def get_all(self) -> str:
        with self._lock:
            return "\n".join(self._lines)

    def clear(self) -> None:
        with self._lock:
            self._lines.clear()
        try:
            LOG_PATH.write_text("", encoding="utf-8")
        except Exception:
            pass


LOG_HUB = LogHub()


class _HubHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            LOG_HUB.append(msg)
        except Exception:
            pass


def mask_secret(secret: str) -> str:
    s = secret.strip()
    if not s:
        return "<empty>"
    if len(s) <= 10:
        return "*" * len(s)
    return f"{s[:4]}...{s[-4:]} (len={len(s)})"


def setup_logging() -> logging.Logger:
    logger = logging.getLogger("mumu_translate")
    if logger.handlers:
        return logger

    logger.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")

    file_handler = RotatingFileHandler(
        LOG_PATH, maxBytes=512 * 1024, backupCount=2, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)

    hub_handler = _HubHandler()
    hub_handler.setFormatter(fmt)

    logger.addHandler(file_handler)
    logger.addHandler(hub_handler)
    logger.propagate = False
    logger.info("=== Khoi dong MuMu Live Translate ===")
    return logger
