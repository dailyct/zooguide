from typing import Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from backend.agent.agent import get_agent
from backend.api.common import read_upload
from backend.database import database
from backend.services import records, vision

router = APIRouter()


def _run_onnx(upload: UploadFile, user_id: str = "anonymous", log_visit: bool = False) -> dict:
    data = read_upload(upload)
    try:
        clf = vision.get_classifier()
    except (FileNotFoundError, ImportError) as exc:
        raise HTTPException(status_code=503, detail=f"本地 ONNX 模型尚未就緒：{exc}") from exc

    try:
        result = clf.predict(data)
    except vision.InvalidImage as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"無法辨識影像：{exc}") from exc

    agent = get_agent()
    mapped_id = result.get("mapped_animal_id")
    result["animal_info"] = agent.get_animal(mapped_id) if mapped_id else None
    records.log_vision("onnx", data, result, live=not log_visit)  # 單張照片 log_visit=True

    if log_visit and user_id:
        database.log_interaction(
            user_id,
            "vision_onnx",
            result["animal"] if result["recognized"] else None,
            f"confidence={result['confidence']}",
        )
    return result


def _run_gemini(upload: UploadFile, user_id: str = "anonymous") -> dict:
    agent = get_agent()
    data = read_upload(upload)
    try:
        result = vision.recognize(data, upload.filename, agent.animals)
    except vision.InvalidImage as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"影像辨識服務暫時無法使用：{exc}") from exc

    records.log_vision("gemini", data, result)
    database.log_interaction(user_id, "vision", result["animal"], f"confidence={result['confidence']}")
    result["animal_info"] = agent.get_animal(result["animal"]) if result["animal"] else None
    return result


@router.post("/onnx", summary="方案 A：zoo_ai 261 種動物本地 ONNX 辨識")
def recognize_onnx(
    image: Optional[UploadFile] = File(None, description="相機畫格或照片（JPEG/PNG）"),
    file: Optional[UploadFile] = File(None, description="相容欄位名稱 file"),
    user_id: str = Form("anonymous"),
    log_visit: bool = Form(False),
):
    target = image or file
    if target is None:
        raise HTTPException(status_code=400, detail="未收到影像檔案")
    return _run_onnx(target, user_id=user_id, log_visit=log_visit)


@router.post("/gemini", summary="方案 B：Gemini 多模態單張拍照導覽辨識")
def recognize_gemini(
    file: UploadFile = File(..., description="拍攝或選擇的動物照片"),
    user_id: str = Form("anonymous"),
):
    return _run_gemini(file, user_id=user_id)


@router.get("/status", summary="查詢方案 A（ONNX 模型）與方案 B（Gemini）狀態")
def status():
    ok = vision.model_available()
    info: dict = {"model_loaded": False, "gemini_available": vision.llm.is_available()}
    if ok:
        try:
            clf = vision.get_classifier()
            info.update({
                "model_loaded": True,
                "num_classes": len(clf.labels),
                "input_size": clf.size,
                "providers": clf.session.get_providers(),
            })
        except Exception as exc:
            info["error"] = str(exc)
    return info


@router.get("/labels", summary="方案 A 模型支援的 261 種臺北市立動物園物種清單")
def labels():
    try:
        clf = vision.get_classifier()
    except (FileNotFoundError, ImportError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return [
        {
            "key": l["key"],
            "name_zh": l["name_zh"],
            "name_en": l.get("name_en", ""),
            "scientific_name": l["scientific_name"],
            "locations": l.get("locations", []),
            "conservation": l.get("conservation", ""),
        }
        for l in clf.labels
    ]


@router.post("", summary="相容端點：依欄位自動分流方案 A（image）或方案 B（file）")
@router.post("/", include_in_schema=False)
def recognize_compat(
    file: Optional[UploadFile] = File(None),
    image: Optional[UploadFile] = File(None),
    user_id: str = Form("anonymous"),
    scheme: Optional[str] = Form(None),
):
    if scheme == "onnx" or (image is not None and file is None):
        target = image or file
        if target is None:
            raise HTTPException(status_code=400, detail="未收到影像檔案")
        return _run_onnx(target, user_id=user_id)
    if file is not None:
        return _run_gemini(file, user_id=user_id)
    raise HTTPException(status_code=400, detail="未收到影像檔案")
