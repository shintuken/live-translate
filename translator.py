from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
from pathlib import Path

import httpx

from app_logger import mask_secret
from config import AppConfig, CACHE_DB_PATH, PROVIDER_PRESETS

logger = logging.getLogger("mumu_translate")
GEMINI_FALLBACK_MODELS = (
    "gemini-3.5-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-flash-latest",
    "gemma-4-26b-a4b-it",
    "gemma-4-31b-it",
)
TRANSIENT_HTTP_CODES = {429, 500, 502, 503, 504}


class TranslationCache:
    def __init__(self, db_path: Path = CACHE_DB_PATH) -> None:
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS translations (
                    source_text TEXT NOT NULL,
                    target_lang TEXT NOT NULL,
                    translated_text TEXT NOT NULL,
                    PRIMARY KEY (source_text, target_lang)
                )
                """
            )
            self._conn.commit()

    def get_many(self, texts: list[str], target_lang: str) -> dict[str, str]:
        if not texts:
            return {}
        unique = list(dict.fromkeys(texts))
        placeholders = ",".join("?" for _ in unique)
        query = (
            f"SELECT source_text, translated_text FROM translations "
            f"WHERE target_lang = ? AND source_text IN ({placeholders})"
        )
        with self._lock:
            rows = self._conn.execute(query, [target_lang, *unique]).fetchall()
        return {row[0]: row[1] for row in rows}

    def put_many(self, mapping: dict[str, str], target_lang: str) -> None:
        if not mapping:
            return
        rows = [(src, target_lang, dst) for src, dst in mapping.items() if dst.strip()]
        if not rows:
            return
        with self._lock:
            self._conn.executemany(
                """
                INSERT INTO translations (source_text, target_lang, translated_text)
                VALUES (?, ?, ?)
                ON CONFLICT(source_text, target_lang) DO UPDATE SET
                    translated_text = excluded.translated_text
                """,
                rows,
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()


class ApiTranslator:
    def __init__(self, config: AppConfig, glossary: dict[str, str]) -> None:
        self.config = config
        self.glossary = glossary
        self.cache = TranslationCache()
        self._client = httpx.Client(timeout=config.request_timeout_sec)
        self._no_thinking_unsupported: set[str] = set()
        self._model_cooldown_until: dict[str, float] = {}

    def update_settings(self, config: AppConfig, glossary: dict[str, str]) -> None:
        self.config = config
        self.glossary = glossary
        self._client.timeout = httpx.Timeout(config.request_timeout_sec)

    def get_cached(self, texts: list[str]) -> dict[str, str]:
        return self.cache.get_many(texts, self.config.target_lang)

    def translate_batch(
        self, texts: list[str], pre_cached: dict[str, str] | None = None
    ) -> tuple[dict[str, str], str | None]:
        """Translate a list of unique Chinese strings, using SQLite cache + single batch API call."""
        if not texts:
            return {}, None

        target_lang = self.config.target_lang
        cached = pre_cached if pre_cached is not None else self.cache.get_many(texts, target_lang)
        missing = [t for t in dict.fromkeys(texts) if t not in cached]
        if not missing:
            return cached, None

        if not self.config.api_key.strip():
            fallback = {t: t for t in missing}
            return {**cached, **fallback}, "Chưa nhập API key (vào Settings để cấu hình)"

        try:
            translated_list, protocol, target_url = self._dispatch_request(missing, target_lang, self.config)
            new_map = {}
            for src, dst in zip(missing, translated_list):
                cleaned = dst.strip()
                if cleaned:
                    new_map[src] = cleaned

            self.cache.put_many(new_map, target_lang)
            logger.info(
                "[API OK] protocol=%s model=%s translated=%d/%d (cached=%d)",
                protocol,
                self.config.model,
                len(new_map),
                len(missing),
                len(cached),
            )
            return {**cached, **new_map}, None
        except Exception as exc:
            err_summary, _ = self._format_and_log_error(exc, self.config)
            return cached, err_summary

    def test_connection(self, cfg: AppConfig | None = None) -> tuple[bool, str]:
        """Run a live 1-word API test without reading/writing cache and return diagnostic text."""
        test_cfg = cfg or self.config
        if not test_cfg.api_key.strip():
            return False, "API Key đang trống."
        try:
            res, protocol, url = self._dispatch_request(["你好"], test_cfg.target_lang, test_cfg)
            sample = res[0] if res else ""
            msg = (
                f"THÀNH CÔNG!\n"
                f"Protocol: {protocol}\n"
                f"URL: {url}\n"
                f"Model: {test_cfg.model}\n"
                f"Dịch thử '你好' -> '{sample}'"
            )
            logger.info("[TEST API OK] protocol=%s model=%s -> %s", protocol, test_cfg.model, sample)
            return True, msg
        except Exception as exc:
            _, detail = self._format_and_log_error(exc, test_cfg)
            return False, detail

    def _resolve_protocol(self, cfg: AppConfig) -> str:
        preset = PROVIDER_PRESETS.get(cfg.provider)
        protocol = preset["protocol"] if preset else cfg.provider
        base_l = cfg.api_base_url.lower()
        if "generativelanguage.googleapis.com" in base_l and "/openai" not in base_l:
            protocol = "gemini"
        elif "api.anthropic.com" in base_l:
            protocol = "anthropic"
        return protocol

    def _dispatch_request(
        self, items: list[str], target_lang: str, cfg: AppConfig
    ) -> tuple[list[str], str, str]:
        protocol = self._resolve_protocol(cfg)
        logger.info(
            "[API REQ] provider=%s protocol=%s model=%s base_url=%s key=%s items=%d",
            cfg.provider,
            protocol,
            cfg.model,
            cfg.api_base_url.strip(),
            mask_secret(cfg.api_key),
            len(items),
        )
        if protocol == "gemini":
            primary = (cfg.model.strip() or "gemini-flash-lite-latest").removeprefix("models/")
            all_candidates = [primary] + [m for m in GEMINI_FALLBACK_MODELS if m != primary]
            now = time.monotonic()
            ready = [m for m in all_candidates if now >= self._model_cooldown_until.get(m, 0.0)]
            cooling = sorted(
                (m for m in all_candidates if now < self._model_cooldown_until.get(m, 0.0)),
                key=lambda m: self._model_cooldown_until.get(m, 0.0),
            )
            ordered = ready if ready else cooling[:2]

            last_exc: Exception | None = None
            primary_deprecated = False
            for idx, candidate in enumerate(ordered):
                cfg.model = candidate
                try:
                    res, url = self._call_gemini(items, target_lang, cfg)
                    if candidate != primary:
                        if primary_deprecated:
                            logger.info(
                                "[AUTO-SWITCH] Model '%s' khong kha dung -> tu dong chuyen sang '%s'",
                                primary,
                                candidate,
                            )
                            if cfg is self.config:
                                cfg.save()
                        else:
                            logger.info(
                                "[FAILOVER OK] Dich thanh cong bang model du phong '%s' (model chinh: '%s')",
                                candidate,
                                primary,
                            )
                            cfg.model = primary
                    return res, protocol, url
                except httpx.HTTPStatusError as exc:
                    last_exc = exc
                    status = exc.response.status_code
                    body_l = exc.response.text.lower()
                    if status == 404 and "no longer available to new users" in body_l:
                        if candidate == primary:
                            primary_deprecated = True
                        self._model_cooldown_until[candidate] = time.monotonic() + 3600.0
                        continue
                    if status in TRANSIENT_HTTP_CODES:
                        cooldown_s = 45.0 if status == 429 else 20.0
                        self._model_cooldown_until[candidate] = time.monotonic() + cooldown_s
                        if idx + 1 < len(ordered):
                            logger.warning(
                                "[FAILOVER] Model '%s' bao HTTP %d -> tam nghi %.0fs va chuyen sang '%s'",
                                candidate,
                                status,
                                cooldown_s,
                                ordered[idx + 1],
                            )
                            continue
                    cfg.model = primary
                    raise
                except httpx.TimeoutException as exc:
                    last_exc = exc
                    self._model_cooldown_until[candidate] = time.monotonic() + 20.0
                    if idx + 1 < len(ordered):
                        logger.warning(
                            "[FAILOVER] Model '%s' bi timeout -> chuyen tam sang '%s'",
                            candidate,
                            ordered[idx + 1],
                        )
                        continue
                    cfg.model = primary
                    raise
            cfg.model = primary
            if last_exc is not None:
                raise last_exc
            raise RuntimeError("No Gemini candidate succeeded")
        elif protocol == "anthropic":
            try:
                res, url = self._call_anthropic(items, target_lang, cfg)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in TRANSIENT_HTTP_CODES:
                    time.sleep(0.4)
                    res, url = self._call_anthropic(items, target_lang, cfg)
                else:
                    raise
        else:
            try:
                res, url = self._call_openai_compatible(items, target_lang, cfg)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in TRANSIENT_HTTP_CODES:
                    time.sleep(0.4)
                    res, url = self._call_openai_compatible(items, target_lang, cfg)
                else:
                    raise
        return res, protocol, url

    def _probe_gemini_models(self, base: str, api_key: str) -> str:
        try:
            r = self._client.get(f"{base}/models", params={"key": api_key})
            if r.status_code != 200:
                return f"(ListModels HTTP {r.status_code}: {r.text[:250]})"
            models = [
                m.get("name", "").removeprefix("models/")
                for m in r.json().get("models", [])
                if "generateContent" in m.get("supportedGenerationMethods", [])
                and not any(
                    bad in m.get("name", "").lower()
                    for bad in ("-tts", "embedding", "imagen", "veo", "aqa", "robotics")
                )
            ]
            if not models:
                return "(Key này không trả về model generateContent nào)"
            return "Models khả dụng cho key này: " + ", ".join(models[:10])
        except Exception as e:
            return f"(Không liệt kê được models: {e})"

    def _format_and_log_error(self, exc: Exception, cfg: AppConfig) -> tuple[str, str]:
        protocol = self._resolve_protocol(cfg)
        key_clean = cfg.api_key.strip()
        hints: list[str] = []
        if key_clean.startswith("sk-") and protocol == "gemini":
            hints.append(
                "CHÚ Ý: API Key bắt đầu bằng 'sk-...' thường là key OpenAI / DeepSeek / Proxy (không phải key Google Gemini 'AIza...'). "
                "Hãy chọn đúng Provider (OpenAI / DeepSeek / Custom Proxy) và dán Base URL của dự án cũ!"
            )

        if isinstance(exc, httpx.HTTPStatusError):
            status = exc.response.status_code
            req_url = str(exc.request.url)
            if "key=" in req_url:
                req_url = re.sub(r"key=[^&]+", "key=***", req_url)
            body = exc.response.text.strip()
            if protocol == "gemini" and status == 404 and not hints:
                base = self._normalize_gemini_base(cfg.api_base_url)
                hints.append(self._probe_gemini_models(base, key_clean))

            hint_text = ("\n" + "\n".join(hints)) if hints else ""
            detail = (
                f"HTTP {status} tại {req_url}\n"
                f"Model: {cfg.model}\n"
                f"Phản hồi server: {body[:600]}{hint_text}"
            )
            logger.error("[API ERROR] %s", detail.replace("\n", " | "))
            return f"HTTP {status} (bấm Log xem chi tiết)", detail

        hint_text = ("\n" + "\n".join(hints)) if hints else ""
        detail = f"Lỗi kết nối / xử lý: {exc}{hint_text}"
        logger.error("[API ERROR] %s", detail.replace("\n", " | "))
        return f"Lỗi API: {exc}", detail

    def _build_prompts(self, items: list[str], target_lang: str) -> tuple[str, str]:
        lang_name = "Vietnamese (natural Sino-Vietnamese/Wuxia game UI style when appropriate)" if target_lang == "vi" else "English"
        glossary_hint = ""
        relevant_terms = {k: v for k, v in self.glossary.items() if any(k in item for item in items)}
        if relevant_terms and target_lang == "vi":
            glossary_hint = f"\nMandatory glossary terms: {json.dumps(relevant_terms, ensure_ascii=False)}"

        system_prompt = (
            f"You are a fast, accurate game/app UI translator from Chinese to {lang_name}. "
            "Translate concisely so text fits compact UI buttons and descriptions. "
            "Return ONLY a JSON array of translated strings in the exact same order and length as the input JSON array. "
            "Do not add explanations or markdown fences."
            f"{glossary_hint}"
        )
        user_prompt = json.dumps(items, ensure_ascii=False)
        return system_prompt, user_prompt

    def _parse_json_array(self, raw: str, expected_len: int) -> list[str]:
        text = raw.strip()
        # Strip markdown code fences if model returns them
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
        start = text.find("[")
        end = text.rfind("]")
        if start != -1 and end != -1 and end > start:
            text = text[start : end + 1]
        data = json.loads(text)
        if not isinstance(data, list):
            raise ValueError("API response is not a JSON list")
        result = [str(x) for x in data]
        if len(result) < expected_len:
            result.extend([""] * (expected_len - len(result)))
        return result[:expected_len]

    def _normalize_gemini_base(self, raw_base: str) -> str:
        base = raw_base.strip().rstrip("/")
        if not base or "openai.com" in base:
            return "https://generativelanguage.googleapis.com/v1beta"
        if base.endswith("/openai"):
            base = base[:-7]
        if base == "https://generativelanguage.googleapis.com":
            base = "https://generativelanguage.googleapis.com/v1beta"
        return base

    def _call_openai_compatible(
        self, items: list[str], target_lang: str, cfg: AppConfig
    ) -> tuple[list[str], str]:
        sys_prompt, user_prompt = self._build_prompts(items, target_lang)
        base = cfg.api_base_url.strip().rstrip("/")
        url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
        headers = {
            "Authorization": f"Bearer {cfg.api_key.strip()}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": cfg.model.strip(),
            "temperature": 0.1,
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        resp = self._client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
        content = data["choices"][0]["message"]["content"]
        return self._parse_json_array(content, len(items)), url

    def _call_gemini(
        self, items: list[str], target_lang: str, cfg: AppConfig
    ) -> tuple[list[str], str]:
        sys_prompt, user_prompt = self._build_prompts(items, target_lang)
        base = self._normalize_gemini_base(cfg.api_base_url)
        model = (cfg.model.strip() or "gemini-flash-lite-latest").removeprefix("models/")
        url = f"{base}/models/{model}:generateContent"
        params = {"key": cfg.api_key.strip()}
        is_gemma = model.lower().startswith("gemma-")
        gen_cfg: dict = {"temperature": 0.1}
        if not is_gemma:
            gen_cfg["responseMimeType"] = "application/json"

        use_no_think = (
            "gemini-" in model.lower()
            and "2.0" not in model.lower()
            and "3." not in model.lower()
            and model not in self._no_thinking_unsupported
        )
        if use_no_think:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}

        if is_gemma:
            payload = {
                "contents": [{"parts": [{"text": f"{sys_prompt}\n\nInput JSON:\n{user_prompt}"}]}],
                "generationConfig": gen_cfg,
            }
        else:
            payload = {
                "system_instruction": {"parts": [{"text": sys_prompt}]},
                "contents": [{"parts": [{"text": user_prompt}]}],
                "generationConfig": gen_cfg,
            }
        try:
            resp = self._client.post(url, params=params, json=payload)
            resp.raise_for_status()
        except httpx.HTTPStatusError as exc:
            if use_no_think and exc.response.status_code == 400:
                self._no_thinking_unsupported.add(model)
                gen_cfg.pop("thinkingConfig", None)
                logger.info("[API] Model '%s' khong ho tro thinkingBudget=0 -> tu dong bo tham so nay", model)
                resp = self._client.post(url, params=params, json=payload)
                resp.raise_for_status()
            else:
                raise

        data = resp.json()
        content = data["candidates"][0]["content"]["parts"][0]["text"]
        return self._parse_json_array(content, len(items)), url

    def _call_anthropic(
        self, items: list[str], target_lang: str, cfg: AppConfig
    ) -> tuple[list[str], str]:
        sys_prompt, user_prompt = self._build_prompts(items, target_lang)
        base = (cfg.api_base_url.strip() or "https://api.anthropic.com/v1").rstrip("/")
        url = f"{base}/messages" if base.endswith("/v1") else f"{base}/v1/messages"
        headers = {
            "x-api-key": cfg.api_key.strip(),
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        payload = {
            "model": cfg.model.strip() or "claude-3-5-haiku-latest",
            "max_tokens": 2048,
            "temperature": 0.1,
            "system": sys_prompt,
            "messages": [{"role": "user", "content": user_prompt}],
        }
        resp = self._client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
        content = data["content"][0]["text"]
        return self._parse_json_array(content, len(items)), url

    def close(self) -> None:
        self._client.close()
        self.cache.close()
