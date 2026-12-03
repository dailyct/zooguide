"""使用紀錄：只在使用者按下同意後，把操作資料寫進資料夾。

資料夾結構（名稱以台北時間開頭，依名稱排序就是依使用時間排序）：

    user_records/
      2026-12-04_093015_1a2b3c4d/     一次網頁使用
        紀錄表.csv                     依時間排列，可用 Excel 開啟
        events.jsonl                   同樣內容的完整版（一行一筆 JSON）
        images/093102_512_onnx.jpg     使用者拍攝的影像

寫入失敗只記 log，不影響導覽功能。
"""
import contextvars
import csv
import io
import json
import logging
import os
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from PIL import Image, ImageOps

from backend import config

logger = logging.getLogger(__name__)

TAIPEI = timezone(timedelta(hours=8))
SESSION_RE = re.compile(r"\d{4}-\d{2}-\d{2}_\d{6}_[0-9a-f]{8}")
CSV_HEADER = ["時間", "類型", "影像檔", "辨識結果", "信心度", "問題或操作", "AI 回覆或路線"]

# 目前這個請求所屬的紀錄資料夾；None 代表使用者沒有同意，什麼都不寫
current_session: contextvars.ContextVar = contextvars.ContextVar("record_session", default=None)

_lock = threading.Lock()
_last_live: dict = {}  # session -> (物種, 時間)，避免即時鏡頭每 0.5 秒存一張


def _now() -> datetime:
    return datetime.now(TAIPEI)


def create_session() -> str:
    session = f"{_now():%Y-%m-%d_%H%M%S}_{secrets.token_hex(4)}"
    os.makedirs(os.path.join(config.RECORDS_DIR, session), exist_ok=True)
    return session


def valid_session(session: Optional[str]) -> Optional[str]:
    """只接受格式正確且已存在的資料夾名稱（避免路徑穿越）。"""
    if session and SESSION_RE.fullmatch(session) and os.path.isdir(os.path.join(config.RECORDS_DIR, session)):
        return session
    return None


def _safe_cell(value: object) -> str:
    """避免 Excel 把使用者輸入當成公式執行。"""
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


def _write(session: str, event: dict, row: list) -> None:
    folder = os.path.join(config.RECORDS_DIR, session)
    csv_path = os.path.join(folder, "紀錄表.csv")
    with _lock:
        now = _now()
        event = {"time": now.isoformat(timespec="milliseconds"), **event}
        with open(os.path.join(folder, "events.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")
        is_new = not os.path.exists(csv_path)
        # utf-8-sig 只在新檔寫 BOM，讓 Excel 正確顯示中文
        with open(csv_path, "a", encoding="utf-8-sig" if is_new else "utf-8", newline="") as f:
            writer = csv.writer(f)
            if is_new:
                writer.writerow(CSV_HEADER)
            writer.writerow([_safe_cell(v) for v in [f"{now:%Y-%m-%d %H:%M:%S}"] + row])


def _save_image(session: str, data: bytes, source: str) -> str:
    """重新編碼成 JPEG 再存檔，順便去掉照片內的 EXIF（可能含拍攝座標）。"""
    folder = os.path.join(config.RECORDS_DIR, session, "images")
    os.makedirs(folder, exist_ok=True)
    now = _now()
    name = f"{now:%H%M%S}_{now.microsecond // 1000:03d}_{source}_{secrets.token_hex(2)}.jpg"
    image = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    image.thumbnail((config.MAX_IMAGE_SIDE, config.MAX_IMAGE_SIDE))
    image.save(os.path.join(folder, name), format="JPEG", quality=85)
    return f"images/{name}"


def log_vision(source: str, data: bytes, result: dict, live: bool = False) -> None:
    """source: "onnx" | "gemini"。live=True 是即時鏡頭畫格，只在認出新動物時存。"""
    session = current_session.get()
    if not session:
        return
    try:
        if live:
            if not result.get("recognized"):
                return
            animal, now = result.get("animal"), time.monotonic()
            last = _last_live.get(session)
            if last and last[0] == animal and now - last[1] < config.LIVE_RECORD_INTERVAL:
                return
            _last_live[session] = (animal, now)
        image = _save_image(session, data, source)
        confidence = result.get("confidence")
        name = result.get("name") if result.get("animal") else None
        # ONNX 低於門檻時，name 只是最接近的猜測，要標示清楚
        if name and result.get("recognized") is False:
            name = f"{name}（未達門檻）"
        _write(
            session,
            {
                "type": "vision", "source": source, "live": live, "image": image,
                "animal": result.get("animal"), "name": result.get("name"), "confidence": confidence,
                "recognized": result.get("recognized", bool(result.get("animal"))),
                "top_k": [{"name": t["name_zh"], "confidence": t["confidence"]} for t in result.get("top_k", [])],
            },
            [f"影像辨識（{source}）", image, name or "無法辨識", confidence, "", ""],
        )
    except Exception:
        logger.exception("寫入影像紀錄失敗")


def log_chat(question: str, reply: str, mode: str) -> None:
    session = current_session.get()
    if not session:
        return
    try:
        _write(session, {"type": "chat", "question": question, "reply": reply, "mode": mode},
               [f"對話（{mode}）", "", "", "", question, reply])
    except Exception:
        logger.exception("寫入對話紀錄失敗")


def log_route(kind: str, result: dict) -> None:
    """kind: "recommend"（下一站推薦）| "route"（完整路線）。"""
    session = current_session.get()
    if not session:
        return
    try:
        if kind == "route":
            label = "規劃完整路線"
            summary = " → ".join(s["name"] for s in result.get("stops", [])) or "沒有可安排的展區"
        else:
            label = "推薦下一站"
            summary = result.get("name") if result.get("recommendation") else result.get("message")
        _write(session, {"type": kind, "result": result}, [label, "", "", "", label, summary])
    except Exception:
        logger.exception("寫入路線紀錄失敗")
