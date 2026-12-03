import logging
from typing import List, Optional

from fastapi import APIRouter
from pydantic import BaseModel, Field

from backend import config
from backend.agent.agent import get_agent
from backend.agent.tools import find_animal_in_text
from backend.database import database
from backend.rag import retriever
from backend.services import llm, records, vision

router = APIRouter()
logger = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "你是一位親切的動物園導覽員，使用繁體中文回答遊客的問題。\n"
    "請只根據「參考資料」回答；參考資料沒有提到的內容，請誠實說明目前沒有相關資料，不要編造。\n"
    "回答請簡短（約 3 到 5 句話），語氣活潑但不誇張，適合直接朗讀。不要使用 Markdown 符號。"
)


class ChatRequest(BaseModel):
    user_id: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=500)
    current_animal: Optional[str] = None  # 方案 B／地圖上的動物 id（可選）
    species_key: Optional[str] = None     # 方案 A（zoo_ai）辨識出的 261 種動物 key（可選）


def _rank_species_chunks(message: str, species: dict) -> List[dict]:
    """針對方案 A 的 261 種臺北市立動物園物種，挑選與問題最相關的園區解說段落。"""
    raw_chunks: List[str] = species.get("chunks", [])
    if not raw_chunks:
        return []
    scored = []
    for idx, text in enumerate(raw_chunks):
        score = 1 if idx == 0 else 0  # 第一段（館區、學名、保育等級總覽）預設保底
        for ch in set(message):
            if ch.strip() and ch in text:
                score += 1
        scored.append((score, -idx, text))
    scored.sort(reverse=True)
    return [
        {"id": f"species-{species['key']}-{i}", "text": item[2], "metadata": {"animal_id": species["key"]}}
        for i, item in enumerate(scored[: config.RAG_TOP_K + 1])
    ]


def _offline_reply(chunks: List[dict]) -> str:
    if not chunks:
        return "（離線模式）目前的導覽資料裡找不到相關內容，可以換個方式問問看。"
    body = "\n".join(c["text"] for c in chunks[:2])
    return f"（離線模式）以下是相關的導覽資料：\n{body}"


@router.post("")
def chat(req: ChatRequest):
    agent = get_agent()
    database.ensure_user(req.user_id)

    # 1. 先檢查園區導覽地圖動物（問題中提到的動物優先；沒提到就用目前正在看的那隻）
    mentioned_map_animal = find_animal_in_text(req.message, agent.animals)
    mentioned_species_key = None if mentioned_map_animal else vision.find_species_in_text(req.message)

    animal_id = mentioned_map_animal or (
        req.current_animal if (not mentioned_species_key and req.current_animal in agent.animals) else None
    )

    # 2. 若不屬於 6 種導覽地圖動物，則檢查方案 A（zoo_ai 261 種臺北市立動物園物種）
    species_info = None
    if animal_id is None:
        resolved_species_key = mentioned_species_key or req.species_key
        species_info = vision.get_species_profile(resolved_species_key)

    if species_info is not None:
        chunks = _rank_species_chunks(req.message, species_info)
    else:
        chunks = retriever.retrieve(req.message, k=config.RAG_TOP_K, animal_id=animal_id)
        if not chunks and animal_id:
            chunks = retriever.retrieve(req.message, k=config.RAG_TOP_K)

    history = database.get_chat_history(req.user_id)
    mode = "offline"
    reply = None

    if llm.is_available():
        context = "\n".join(f"- {c['text']}" for c in chunks) or "（沒有找到相關資料）"
        user_turn = f"參考資料：\n{context}\n\n遊客的問題：{req.message}"
        messages = [{"role": m.role, "content": m.content} for m in history]
        while messages and messages[0]["role"] != "user":
            messages.pop(0)  # Gemini 要求對話必須以 user 開頭；歷史被截斷時可能從 assistant 開始
        messages.append({"role": "user", "content": user_turn})
        try:
            reply = llm.generate(SYSTEM_PROMPT, messages)
            mode = "gemini"
        except Exception:  # 網路、額度或模型錯誤時降級，不讓遊客看到 500
            logger.exception("LLM 呼叫失敗，改用離線回答")

    if reply is None:
        reply = _offline_reply(chunks)

    records.log_chat(req.message, reply, mode)
    log_target = animal_id or (species_info["key"] if species_info else None)
    database.add_chat_message(req.user_id, "user", req.message)
    database.add_chat_message(req.user_id, "assistant", reply)
    database.log_interaction(req.user_id, "chat", log_target, req.message[:200])

    response = {
        "reply": reply,
        "animal": animal_id,
        "mode": mode,
        "sources": [{"animal_id": c["metadata"].get("animal_id"), "text": c["text"]} for c in chunks],
    }
    if species_info is not None:
        response["species"] = {
            "key": species_info["key"],
            "name_zh": species_info["name_zh"],
            "locations": species_info["locations"],
        }
    return response
