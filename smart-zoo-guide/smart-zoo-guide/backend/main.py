from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles

from backend import config
from backend.api import chat, profile, recommendation, records as records_api, route, vision, voice
from backend.database import database
from backend.services import records


@asynccontextmanager
async def lifespan(app: FastAPI):
    database.init_db()  # 啟動時建立資料表
    yield


app = FastAPI(title="Smart Zoo Guide API - Pro Version", lifespan=lifespan)


@app.middleware("http")
async def apply_consent(request: Request, call_next):
    """依前端帶來的同意狀態，決定這個請求能不能寫紀錄。"""
    session_token = records.current_session.set(records.valid_session(request.headers.get("x-record-session")))
    collect_token = database.collection_allowed.set(request.headers.get("x-data-consent") != "0")
    try:
        return await call_next(request)
    finally:
        records.current_session.reset(session_token)
        database.collection_allowed.reset(collect_token)


@app.get("/api/health")
def health():
    from backend.services import llm

    state = llm.status()
    result = {"status": "ok", "llm": "gemini" if state == "ok" else "offline"}
    if state not in ("ok", "no_key"):
        result["reason"] = state  # 有金鑰但目前用不了
    return result


# 註冊 API 路由，並設定統一路徑前綴
app.include_router(chat.router, prefix="/api/chat", tags=["Chat"])
app.include_router(vision.router, prefix="/api/vision", tags=["Vision"])
app.include_router(voice.router, prefix="/api/voice", tags=["Voice"])
app.include_router(recommendation.router, prefix="/api/recommend", tags=["Recommendation"])
app.include_router(route.router, prefix="/api/route", tags=["Route"])
app.include_router(profile.router, prefix="/api/profile", tags=["Profile"])
app.include_router(records_api.router, prefix="/api/records", tags=["Records"])

# 掛載前端靜態檔案（必須放在最後，否則會蓋掉上面的 /api 路由）
app.mount("/", StaticFiles(directory=config.FRONTEND_DIR, html=True), name="frontend")
