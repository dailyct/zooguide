from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from backend.services import records

router = APIRouter()


class ConsentRequest(BaseModel):
    consent: bool


@router.post("/session", summary="使用者同意資料收集後，建立本次使用的紀錄資料夾")
def create_session(req: ConsentRequest):
    # 刻意不提供查詢或下載紀錄的 API：紀錄只能由主機管理者直接看資料夾
    if not req.consent:
        raise HTTPException(status_code=400, detail="未取得使用者同意")
    try:
        return {"session": records.create_session()}
    except OSError as exc:
        raise HTTPException(status_code=503, detail="伺服器目前無法儲存紀錄") from exc
