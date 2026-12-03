"""Gemini 文字生成與向量化的薄封裝。

沒有設定 GEMINI_API_KEY 時 is_available() 為 False，呼叫端應該自行走離線流程。
"""
import logging
import threading
import time
from typing import List, Optional

from backend import config


class LLMUnavailable(RuntimeError):
    """沒有 API Key、或 SDK 未安裝。"""


_client = None
_client_lock = threading.Lock()
logger = logging.getLogger(__name__)

# 實際連線狀況：有金鑰不代表能用（金鑰錯誤、額度用完、網路中斷）
_probe_at = float("-inf")
_probe_ok = True
_call_failed_at = float("-inf")


def is_available() -> bool:
    return config.has_gemini()


def _note_call(ok: bool) -> None:
    global _call_failed_at, _probe_ok
    if ok:
        _call_failed_at, _probe_ok = float("-inf"), True
    else:
        _call_failed_at = time.monotonic()


def status() -> str:
    """回傳 "ok" | "no_key" | "unreachable" | "call_failed"。

    連線檢查只查詢模型資訊（不產生內容），最多每 LLM_PROBE_INTERVAL 秒一次。
    """
    global _probe_at, _probe_ok
    if not is_available():
        return "no_key"
    now = time.monotonic()
    if now - _call_failed_at < config.LLM_FAILURE_COOLDOWN:
        return "call_failed"
    if now - _probe_at >= config.LLM_PROBE_INTERVAL:
        _probe_at = now
        try:
            get_client().models.get(model=config.GEMINI_MODEL, config={"http_options": {"timeout": 5000}})
            _probe_ok = True
        except Exception:
            logger.warning("Gemini 連線檢查失敗", exc_info=True)
            _probe_ok = False
    return "ok" if _probe_ok else "unreachable"


def _generate_content(**kwargs) -> str:
    """呼叫模型並記下成功或失敗。"""
    try:
        text = (get_client().models.generate_content(**kwargs).text or "").strip()
    except Exception:
        _note_call(False)
        raise
    _note_call(True)
    return text


def get_client():
    global _client
    if not is_available():
        raise LLMUnavailable("尚未設定 GEMINI_API_KEY")
    with _client_lock:
        if _client is None:
            try:
                from google import genai
            except ImportError as exc:  # pragma: no cover
                raise LLMUnavailable("未安裝 google-genai 套件") from exc
            _client = genai.Client(api_key=config.GEMINI_API_KEY)
    return _client


def generate(system: str, messages: List[dict], temperature: float = 0.3) -> str:
    """messages 格式：[{"role": "user" | "assistant", "content": "..."}]，最後一則必須是 user。"""
    from google.genai import types

    contents = [
        types.Content(
            role="user" if m["role"] == "user" else "model",
            parts=[types.Part.from_text(text=m["content"])],
        )
        for m in messages
    ]
    text = _generate_content(
        model=config.GEMINI_MODEL,
        contents=contents,
        config=types.GenerateContentConfig(system_instruction=system, temperature=temperature),
    )
    if not text:
        raise RuntimeError("模型沒有回傳內容")
    return text


def generate_with_parts(prompt: str, parts: list, json_output: bool = False) -> str:
    """多模態呼叫（圖片、音訊）。parts 是 google.genai.types.Part 的清單。"""
    from google.genai import types

    cfg = types.GenerateContentConfig(
        temperature=0.0,
        response_mime_type="application/json" if json_output else None,
    )
    return _generate_content(
        model=config.GEMINI_MODEL,
        contents=list(parts) + [prompt],
        config=cfg,
    )


def embed(texts: List[str], task_type: Optional[str] = None) -> List[List[float]]:
    from google.genai import types

    client = get_client()
    cfg = types.EmbedContentConfig(task_type=task_type) if task_type else None
    response = client.models.embed_content(
        model=config.GEMINI_EMBEDDING_MODEL,
        contents=texts,
        config=cfg,
    )
    return [list(e.values) for e in response.embeddings]
