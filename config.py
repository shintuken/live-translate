from __future__ import annotations

import json
from dataclasses import dataclass, asdict, field
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
GLOSSARY_PATH = BASE_DIR / "glossary.json"
CACHE_DB_PATH = BASE_DIR / "translation_cache.db"

PROVIDER_PRESETS: dict[str, dict] = {
    "gemini": {
        "label": "Google Gemini",
        "protocol": "gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "models": [
            "gemini-flash-latest",
            "gemini-flash-lite-latest",
            "gemini-3.5-flash-lite",
        ],
    },
    "openai": {
        "label": "OpenAI",
        "protocol": "openai_compatible",
        "base_url": "https://api.openai.com/v1",
        "models": [
            "gpt-4o-mini",
            "gpt-4.1-mini",
            "gpt-4.1-nano",
        ],
    },
    "anthropic": {
        "label": "Anthropic (Claude)",
        "protocol": "anthropic",
        "base_url": "https://api.anthropic.com/v1",
        "models": [
            "claude-3-5-haiku-latest",
            "claude-sonnet-4-20250514",
        ],
    },
    "deepseek": {
        "label": "DeepSeek",
        "protocol": "openai_compatible",
        "base_url": "https://api.deepseek.com/v1",
        "models": [
            "deepseek-chat",
        ],
    },
    "groq": {
        "label": "Groq (Siêu nhanh)",
        "protocol": "openai_compatible",
        "base_url": "https://api.groq.com/openai/v1",
        "models": [
            "llama-3.3-70b-versatile",
            "qwen/qwen3-32b",
        ],
    },
    "custom": {
        "label": "Custom / Proxy (OpenAI-Compatible)",
        "protocol": "openai_compatible",
        "base_url": "",
        "models": [
            "gpt-4o-mini",
            "deepseek-chat",
        ],
    },
}


def infer_preset_id(provider: str, base_url: str) -> str:
    if provider in PROVIDER_PRESETS:
        return provider
    url_l = base_url.lower()
    if "generativelanguage.googleapis.com" in url_l:
        return "gemini"
    if "anthropic.com" in url_l:
        return "anthropic"
    if "deepseek.com" in url_l:
        return "deepseek"
    if "groq.com" in url_l:
        return "groq"
    if "api.openai.com" in url_l:
        return "openai"
    return "custom"


@dataclass
class AppConfig:
    provider: str = "gemini"  # preset key in PROVIDER_PRESETS
    api_base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    api_key: str = ""
    model: str = "gemini-flash-latest"
    target_lang: str = "vi"  # "vi" | "en"
    scan_interval_ms: int = 250
    diff_threshold: float = 3.2
    min_ocr_confidence: float = 0.60
    exclude_top_px: int = 38
    window_keywords: list[str] = field(
        default_factory=lambda: [
            "MuMu",
            "模拟器",
            "MuMuPlayer",
            "LDPlayer",
            "雷电",
            "BlueStacks",
            "Nox",
            "夜神",
            "MEmu",
            "逍遥",
            "GameLoop",
            "scrcpy",
        ]
    )
    overlay_opacity: int = 238
    max_font_size: int = 16
    min_font_size: int = 9
    request_timeout_sec: float = 20.0
    hotkey_toggle: str = "F8"
    hotkey_refresh: str = "F9"
    hotkey_quit: str = "F3"

    @classmethod
    def load(cls, path: Path = CONFIG_PATH) -> "AppConfig":
        if not path.exists():
            cfg = cls()
            cfg.save(path)
            return cfg
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            valid_fields = {f for f in cls.__dataclass_fields__}
            filtered = {k: v for k, v in data.items() if k in valid_fields}
            return cls(**filtered)
        except Exception:
            return cls()

    def save(self, path: Path = CONFIG_PATH) -> None:
        path.write_text(
            json.dumps(asdict(self), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


def load_glossary(path: Path = GLOSSARY_PATH) -> dict[str, str]:
    if not path.exists():
        default_glossary = {
            "峨眉派": "Nga Mi Phái",
            "华山派": "Hoa Sơn Phái",
            "武林": "Võ Lâm",
        }
        path.write_text(
            json.dumps(default_glossary, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return default_glossary
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items()}
    except Exception:
        pass
    return {}
